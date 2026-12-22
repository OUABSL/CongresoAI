import pytest
from src.services import gptHandler

from tests.falsos import Tokenizador, siempre


@pytest.fixture(autouse=True)
def sin_red(monkeypatch):
    """Si un doble no intercepta una petición, que falle en vez de salir a la red."""
    def cortar(host, *args, **kwargs):
        raise OSError(f"Un test ha intentado conectar con {host}")
    monkeypatch.setattr("socket.getaddrinfo", cortar)


@pytest.fixture
def crear_gpt(monkeypatch):
    """El GptHandler real de la app con un modelo falso dentro."""
    monkeypatch.setattr(gptHandler, "get_encoding", lambda nombre: Tokenizador())

    def crear(modelo="gpt-4o-mini", fallar_en=0):
        gpt = gptHandler.GptHandler(openai_api_key="sk-simulada", system_prompt_base="", temperature=0.2, model=modelo)
        gpt.llm = siempre("Resumen.", fallar_en=fallar_en)
        return gpt
    return crear
