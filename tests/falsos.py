"""Dobles compartidos por los tests: ninguno llama a una API ni sale a la red."""
from itertools import count, cycle

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage


class ModeloFalso(GenericFakeChatModel):
    """Respuestas fijas. Guarda lo que recibe y puede fallar en la llamada número `fallar_en`."""

    recibido: list = []
    fallar_en: int = 0

    def bind_tools(self, tools, **kwargs):
        return self  # el guion ya decide qué herramienta se pide

    def _generate(self, messages, *args, **kwargs):
        self.recibido.append(messages)
        if len(self.recibido) == self.fallar_en:
            raise RuntimeError("429 simulado")
        return super()._generate(messages, *args, **kwargs)


def siempre(texto, **kwargs):
    return ModeloFalso(messages=cycle([AIMessage(texto)]), **kwargs)


def numeradas():
    """Una respuesta distinta en cada llamada."""
    return ModeloFalso(messages=(AIMessage(f"Respuesta {n}.") for n in count(1)))


def con_guion(*mensajes):
    return ModeloFalso(messages=iter(mensajes))


_ids = count(1)


def pide(herramienta, **args):
    """Un mensaje del modelo que pide una herramienta, con un id distinto cada vez, como en la API."""
    return AIMessage("", tool_calls=[{"name": herramienta, "args": args, "id": f"llamada-{next(_ids)}"}])


class Tokenizador:
    """Sustituye al de tiktoken, que descarga su tabla la primera vez que se usa.

    Un token por carácter: así también cuenta un texto sin espacios.
    Como el real, rechaza los tokens especiales salvo que se pida contarlos como texto.
    """

    ESPECIALES = ("<|endoftext|>", "<|fim_prefix|>", "<|fim_middle|>", "<|fim_suffix|>", "<|endofprompt|>")

    def encode(self, texto, *, disallowed_special="all"):
        if disallowed_special == "all" and any(especial in texto for especial in self.ESPECIALES):
            raise ValueError("el texto contiene un token especial")
        return list(texto)


class GptFalso:
    """Imita al GptHandler: cuando algo va mal no lanza una excepción, devuelve un texto."""

    def __init__(self, respuesta):
        self.respuesta = respuesta

    def gpt_request(self, system_prompt, user_prompt):
        return self.respuesta
