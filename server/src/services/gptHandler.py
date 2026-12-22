import re
from langchain_openai import ChatOpenAI
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.output_parsers import StrOutputParser

from tiktoken import get_encoding  # Para manejar conteo de tokens directamente
from langchain_text_splitters import RecursiveCharacterTextSplitter

import logging

# Configuración del logging para el módulo de generación de evaluaciones
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

# gpt_request no lanza excepciones: si algo falla, devuelve uno de estos textos
PROMPT_INVALIDO = "Por favor, proporciona un prompt válido."
PROMPT_SISTEMA_INVALIDO = "Por favor, proporciona un prompt de sistema válido."
ERROR_SOLICITUD = "Ocurrió un error al procesar tu solicitud."
ERROR_FRAGMENTO = "Error al procesar el fragmento."
MENSAJES_DE_ERROR = frozenset({PROMPT_INVALIDO, PROMPT_SISTEMA_INVALIDO, ERROR_SOLICITUD, ERROR_FRAGMENTO})

# Tokens que la API añade a los dos mensajes por su formato
TOKENS_DE_FORMATO = 16

# Con menos sitio que este para cada fragmento, trocear serían cientos de llamadas de pago
MIN_TOKENS_POR_FRAGMENTO = 500

# Diccionario con las propiedades de los modelos.
# context_window: tokens de entrada y respuesta juntos; max_tokens: los de la respuesta
MODEL_PROPERTIES = {
    "gpt-3.5-turbo": {
        "max_tokens": 4096,
        "context_window": 16385
    },
    "gpt-4o": {
        "max_tokens": 4096,
        "context_window": 128000
    },
    "gpt-4o-mini": {
        "max_tokens": 16384,
        "context_window": 128000
    },
    "gpt-4-turbo": {
        "max_tokens": 4096,
        "context_window": 128000
    },
    "gpt-4" : {
        "max_tokens": 4096,
        "context_window": 8192
    },
    # 922.000 es su máximo de entrada. Solo admite temperature con el razonamiento apagado
    "gpt-6-luna": {
        "max_tokens": 16384,
        "context_window": 922000,
        "reasoning_effort": "none"
    }
}

class GptHandler:
    def __init__(self, openai_api_key, system_prompt_base, temperature=0.8, model="gpt-3.5-turbo"):
        self.temperature = temperature
        self.system_prompt_base = system_prompt_base
        self.model = model


        logging.info(f"Generación: {self.model} - {self.temperature}")
        # Ajustar los límites según el modelo; uno desconocido usa los de gpt-3.5-turbo
        propiedades = MODEL_PROPERTIES.get(model, MODEL_PROPERTIES["gpt-3.5-turbo"])
        self.max_tokens = propiedades["max_tokens"]
        self.context_window = propiedades["context_window"]
        opciones = {k: v for k, v in propiedades.items() if k == "reasoning_effort"}

        # Inicializa el modelo de OpenAI
        self.llm = ChatOpenAI(
            openai_api_key=openai_api_key,
            model=self.model,
            temperature=self.temperature,
            max_tokens=self.max_tokens,
            **opciones,
        )

        # Inicializa el tokenizador
        self.tokenizer = get_encoding("cl100k_base")  # Utiliza el tokenizador adecuado para GPT-3.5/GPT-4

        self.conversation_history = []

    def _count_tokens(self, content):
        """
        Calcula el número de tokens en el contenido utilizando el tokenizador.
        """
        # disallowed_special=(): un «<|endoftext|>» escrito por el autor es texto, no un error
        return len(self.tokenizer.encode(content, disallowed_special=()))


    def _chunk_content_smart_with_langchain(self, content, max_tokens):
        """
        Usa LangChain para dividir el contenido en fragmentos inteligentes,
        manejando específicamente las fórmulas matemáticas.
        """
        # Detectar secciones con fórmulas matemáticas
        math_pattern = r'[A-Za-z0-9_][\^_{}⟶⇝·∈]'  # Patrón para identificar fórmulas
        # Sin «+»: con él, una tirada larga sin espacios tarda un tiempo cuadrático
        if re.search(math_pattern, content):
            logging.info("Se detectaron fórmulas matemáticas. Procesando con cuidado...")

        # Proseguir con el chunking inteligente. chunk_size va en tokens, como length_function,
        # y el separador "" corta también un texto sin puntos ni espacios
        text_splitter = RecursiveCharacterTextSplitter(
            separators=["\n\n", "\n", ". ", " ", ""],
            chunk_size=max_tokens,
            chunk_overlap=min(200, max_tokens // 10),
            length_function=self._count_tokens,
        )

        return text_splitter.split_text(content)

    def gpt_request(self, system_prompt, user_prompt, max_context_length=None):
        try:
            # Validar entradas
            if not isinstance(user_prompt, str) or not user_prompt.strip():
                logging.error("El prompt del usuario no es válido.")
                return PROMPT_INVALIDO

            if not isinstance(system_prompt, str) or not system_prompt.strip():
                logging.error("El prompt del sistema no es válido.")
                return PROMPT_SISTEMA_INVALIDO

            # En la ventana tienen que caber también la respuesta y el prompt de sistema
            max_safe_tokens = ((max_context_length or self.context_window) - self.max_tokens
                               - self._count_tokens(system_prompt) - TOKENS_DE_FORMATO)
            logging.info(f"Tokens calculados: {self._count_tokens(user_prompt)}, Límite seguro: {max_safe_tokens}")

            # Si el contenido excede el límite, dividirlo
            if self._count_tokens(user_prompt) > max_safe_tokens:
                if max_safe_tokens < MIN_TOKENS_POR_FRAGMENTO:  # también si es cero o negativo
                    logging.error("El prompt del sistema no deja sitio para trocear el contenido.")
                    return ERROR_SOLICITUD

                logging.info("Fragmentación necesaria. Dividiendo contenido...")
                chunks = self._chunk_content_smart_with_langchain(user_prompt, max_safe_tokens)

                # Procesar fragmentos y combinar respuestas
                results = []
                for i, chunk in enumerate(chunks):
                    logging.info(f"Procesando fragmento {i + 1}/{len(chunks)}")
                    response = self._process_single_request(system_prompt, chunk)
                    if response in MENSAJES_DE_ERROR:
                        return response  # que el error no acabe dentro del resumen
                    results.append(response)

                # Generar un resumen final
                combined_summary = " ".join(results)
                logging.info("Generando resumen combinado de los fragmentos.")
                final_response = self._process_single_request(system_prompt, combined_summary)
                return final_response

            # Si no se excede el límite, procesar directamente
            else:
                return self._process_single_request(system_prompt, user_prompt)

        except Exception as e:
            logging.error(f"Error al realizar la solicitud a GPT-4: {e}")
            return ERROR_SOLICITUD

    def _process_single_request(self, system_prompt, content):
        """
        Procesa una única solicitud a OpenAI, garantizando que el contenido sea válido.
        """
        try:
            # Asegurarse de que el contenido es una cadena de texto
            content = str(content)

            # Sin contenido en alguno de los dos no hay petición
            if not system_prompt.strip() or not content.strip():
                logging.error("El prompt del sistema o del usuario está vacío.")
                return PROMPT_INVALIDO

            # Mensajes y no plantillas: el prompt ya viene montado y puede llevar llaves (LaTeX, JSON).
            # No se registran: llevan el texto del manuscrito
            mensajes = [SystemMessage(content=system_prompt), HumanMessage(content=content)]
            chain = self.llm | StrOutputParser()
            return chain.invoke(mensajes)

        except Exception as e:
            logging.error(f"Error en la solicitud individual a GPT: {e}")
            return ERROR_FRAGMENTO