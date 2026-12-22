"""El GptHandler de la app con un modelo falso dentro. Pasa con las versiones del agente y con las de la app."""
import ast
import inspect
import logging
import time

import pytest
from src.services import gptHandler

from tests.falsos import numeradas

TEXTO = "Credit risk models must be explainable."

# Tokens de entrada más respuesta que admite cada modelo, según OpenAI (en gpt-6-luna, solo la entrada)
VENTANAS = {
    "gpt-3.5-turbo": 16385,
    "gpt-4": 8192,
    "gpt-4-turbo": 128000,
    "gpt-4o": 128000,
    "gpt-4o-mini": 128000,
    "gpt-6-luna": 922000,
}


def fragmentos(gpt):
    """Lo enviado como mensaje de usuario, sin la petición final que combina las respuestas."""
    return [mensajes[1].content for mensajes in gpt.llm.recibido[:-1]]


def sistema_que_deja(gpt, libres):
    """Un prompt de sistema que en gpt-4 deja `libres` tokens para el contenido."""
    return "s" * (8192 - gpt.max_tokens - gptHandler.TOKENS_DE_FORMATO - libres)


def test_no_depende_del_paquete_langchain():
    """La app tiene `langchain` instalado y el agente no: solo valen los paquetes comunes a los dos."""
    nodos = list(ast.walk(ast.parse(inspect.getsource(gptHandler))))
    modulos = [n.module for n in nodos if isinstance(n, ast.ImportFrom)]
    modulos += [alias.name for n in nodos if isinstance(n, ast.Import) for alias in n.names]
    assert not [m for m in modulos if m.split(".")[0] == "langchain"]


@pytest.mark.parametrize("modelo", [*VENTANAS, "modelo-sin-ficha"])
def test_responde_con_cada_modelo(crear_gpt, modelo):
    assert crear_gpt(modelo).gpt_request("Resume la sección.", TEXTO) == "Resumen."


@pytest.mark.parametrize("prompt", [r"The {\it best} {LLM}", 'Revisión previa: {"comment": "x"}', "Revisión: {}"])
def test_las_llaves_del_prompt_llegan_intactas_al_modelo(crear_gpt, prompt):
    gpt = crear_gpt()
    assert gpt.gpt_request(prompt, TEXTO) == "Resumen."
    assert gpt.llm.recibido[0][0].content == prompt


@pytest.mark.parametrize("sistema, texto", [
    ("Resume.", "El token <|endoftext|> marca el final."),
    ("Resume la sección sobre <|fim_prefix|>.", TEXTO),
], ids=["manuscrito", "prompt-de-sistema"])
def test_un_token_especial_se_cuenta_como_texto(crear_gpt, sistema, texto):
    gpt = crear_gpt()
    assert gpt.gpt_request(sistema, texto) == "Resumen."
    assert [mensaje.content for mensaje in gpt.llm.recibido[0]] == [sistema, texto]


@pytest.mark.parametrize("modelo, ventana", VENTANAS.items())
def test_el_limite_sale_de_la_ventana_de_cada_modelo(crear_gpt, modelo, ventana):
    gpt = crear_gpt(modelo)
    hueco = ventana - gpt.max_tokens - len("Resume.")
    assert gpt.max_tokens <= ventana / 2  # la respuesta no se come la ventana

    gpt.gpt_request("Resume.", "a" * (hueco - 100))
    assert len(gpt.llm.recibido) == 1

    gpt.llm.recibido.clear()
    mitad = "a" * (hueco // 2 + 1)
    gpt.gpt_request("Resume.", f"{mitad}\n\n{mitad}")
    assert len(gpt.llm.recibido) == 3  # dos fragmentos y la combinación


@pytest.mark.parametrize("texto", [
    "x" * 30000,
    "palabra " * 4000,
    "Una frase cualquiera. " * 1500,
    "Corta. " + "y" * 30000 + ". Otra.",
], ids=["sin-espacios", "sin-puntos", "frases", "tramo-largo-entre-frases"])
def test_ningun_fragmento_supera_el_limite_ni_va_vacio(crear_gpt, texto):
    sistema = "s" * 1000
    gpt = crear_gpt("gpt-4")

    assert gpt.gpt_request(sistema, texto) == "Resumen."

    assert len(fragmentos(gpt)) > 1
    assert all(fragmento.strip() for fragmento in fragmentos(gpt))
    assert all(len(sistema) + len(fragmento) + gpt.max_tokens <= 8192 for fragmento in fragmentos(gpt))


@pytest.mark.parametrize("separador", [" ", ""], ids=["palabras", "sin-espacios"])
def test_todo_el_texto_y_todas_las_respuestas_llegan_al_modelo(crear_gpt, separador):
    marcas = [f"p{n:05}" for n in range(2000)]
    gpt = crear_gpt("gpt-4")
    gpt.llm = numeradas()

    respuesta = gpt.gpt_request("Resume.", separador.join(marcas))

    partes = fragmentos(gpt)
    assert len(partes) > 1
    assert [m for m in marcas if not any(m in parte for parte in partes)] == []
    combinacion = " ".join(f"Respuesta {n}." for n in range(1, len(partes) + 1))
    assert gpt.llm.recibido[-1][1].content == combinacion
    assert respuesta == f"Respuesta {len(partes) + 1}."


def test_los_mensajes_dejan_sitio_al_formato_de_la_api(crear_gpt):
    """La API cuenta unos pocos tokens más por mensaje: un texto que llena la ventana justa se trocea."""
    gpt = crear_gpt("gpt-4")
    gpt.gpt_request("Resume.", "a " * ((8192 - gpt.max_tokens - len("Resume.")) // 2))
    assert len(gpt.llm.recibido) > 1


def test_una_tirada_larga_sin_espacios_no_dispara_el_tiempo(crear_gpt):
    gpt = crear_gpt("gpt-4")
    inicio = time.perf_counter()
    assert gpt.gpt_request("Resume.", "x" * 80000) == "Resumen."
    assert time.perf_counter() - inicio < 8  # con un coste cuadrático pasa de 20 s


@pytest.mark.parametrize("de_mas", [0, 100])
def test_si_el_prompt_de_sistema_no_deja_sitio_no_se_llama_al_modelo(crear_gpt, de_mas):
    """Con el límite justo en cero, el troceador de la versión de la app haría una llamada por carácter."""
    gpt = crear_gpt("gpt-4")
    sistema = "s" * (8192 - gpt.max_tokens - gptHandler.TOKENS_DE_FORMATO + de_mas)
    assert gpt.gpt_request(sistema, TEXTO) == gptHandler.ERROR_SOLICITUD
    assert gpt.llm.recibido == []


@pytest.mark.parametrize("libres", [1, 20, 499])
def test_sin_sitio_para_un_fragmento_razonable_no_se_trocea(crear_gpt, libres):
    """Con un hueco pequeño, trocear serían cientos de llamadas de pago."""
    gpt = crear_gpt("gpt-4")
    assert gpt.gpt_request(sistema_que_deja(gpt, libres), "a " * 1000) == gptHandler.ERROR_SOLICITUD
    assert gpt.llm.recibido == []


@pytest.mark.parametrize("libres", [1, 20, 499])
def test_si_el_contenido_cabe_se_pide_aunque_el_hueco_sea_pequeno(crear_gpt, libres):
    gpt = crear_gpt("gpt-4")
    assert gpt.gpt_request(sistema_que_deja(gpt, libres), "a" * libres) == "Resumen."
    assert len(gpt.llm.recibido) == 1


def test_con_500_tokens_libres_si_se_trocea(crear_gpt):
    gpt = crear_gpt("gpt-4")
    assert gpt.gpt_request(sistema_que_deja(gpt, 500), "a " * 1000) == "Resumen."
    assert 1 < len(fragmentos(gpt)) < 10


def test_si_falla_un_fragmento_no_se_resume_el_mensaje_de_error(crear_gpt):
    gpt = crear_gpt("gpt-4", fallar_en=2)
    assert gpt.gpt_request("Resume.", "Una frase cualquiera. " * 1500) == "Error al procesar el fragmento."
    assert len(gpt.llm.recibido) == 2


def test_los_textos_de_error_no_cambian(crear_gpt):
    gpt = crear_gpt()
    assert gpt.gpt_request("Resume.", "  ") == "Por favor, proporciona un prompt válido."
    assert gpt.gpt_request("  ", TEXTO) == "Por favor, proporciona un prompt de sistema válido."
    assert gptHandler.MENSAJES_DE_ERROR == {
        "Por favor, proporciona un prompt válido.",
        "Por favor, proporciona un prompt de sistema válido.",
        "Ocurrió un error al procesar tu solicitud.",
        "Error al procesar el fragmento.",
    }


@pytest.mark.parametrize("veces", [1, 500], ids=["directo", "troceado"])
def test_ni_el_manuscrito_ni_el_prompt_de_sistema_salen_en_los_logs_info(crear_gpt, caplog, veces):
    # El prompt de sistema lleva el título y los comentarios del revisor
    sistema = "Evalúa «Scoring opaco». Comentario del revisor: citar fuentes."
    with caplog.at_level(logging.INFO):
        crear_gpt("gpt-4").gpt_request(sistema, TEXTO * veces)
    assert not [dato for dato in ("Credit risk", "Scoring opaco", "citar fuentes") if dato in caplog.text]


@pytest.mark.parametrize("modelo, razonamiento", [("gpt-6-luna", "none"), ("gpt-4o-mini", None)])
def test_el_cuerpo_de_la_peticion_y_solo_gpt_6_sin_razonamiento(monkeypatch, modelo, razonamiento):
    monkeypatch.setattr(gptHandler, "get_encoding", lambda nombre: None)
    gpt = gptHandler.GptHandler(openai_api_key="sk-simulada", system_prompt_base="", temperature=0.2, model=modelo)
    # En el cuerpo de la petición: la versión de langchain-openai de la app no tiene ese atributo.
    cuerpo = gpt.llm._get_request_payload([("human", "hola")])
    assert cuerpo.get("reasoning_effort") == razonamiento
    assert (cuerpo["model"], cuerpo["temperature"], cuerpo["max_completion_tokens"]) == (modelo, 0.2, 16384)
