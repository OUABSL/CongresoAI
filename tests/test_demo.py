import json
import os
import runpy
import subprocess
import sys
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_openai import ChatOpenAI
from src.services import gptHandler

from tests.falsos import Tokenizador

DEMO = Path(__file__).parents[1] / "demo.py"


@pytest.fixture
def demo(monkeypatch, capsys):
    """Ejecuta demo.py con las opciones dadas, sin clave de OpenAI y sin la tabla de tiktoken."""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(gptHandler, "get_encoding", lambda nombre: Tokenizador())

    def ejecutar(*opciones):
        monkeypatch.setattr("sys.argv", ["demo.py", *opciones])
        runpy.run_path(str(DEMO), run_name="__main__")
        return capsys.readouterr().out
    return ejecutar


@pytest.mark.parametrize("opciones, resumen", [
    ([], "We train a model and evaluate it."),
    (["--tfg"], "Resumen simulado de la sección."),
], ids=["sin-opciones", "tfg"])
def test_la_demo_sin_clave_ensena_la_pausa_y_termina_en_el_informe(demo, opciones, resumen):
    pausa, informe = demo(*opciones).split("# Pre-revisión: ")
    assert "PAUSA para revisión humana" in pausa and "'Methodology', 'Results'" in pausa
    assert f"## Methodology\nResumen:\n> {resumen}\n\n- **motivation**" in informe
    assert informe.count("Resumen:\n> ") == 3 and "(resumen no disponible)" not in informe
    assert "Revisión humana: aprobado. Pedir más detalle en Methodology." in informe


def test_el_gpt_handler_se_importa_sin_ayuda_del_path_de_pytest():
    # En otro proceso: aquí pytest.ini ya pone server/ en el path
    entorno = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    codigo = "from agente_revision.resumidores import importar_gpt_handler; importar_gpt_handler()"
    proceso = subprocess.run([sys.executable, "-c", codigo], cwd=DEMO.parent, env=entorno,
                             capture_output=True, text=True)
    assert proceso.returncode == 0, proceso.stderr


def test_llm_sin_clave_termina_con_un_mensaje_claro(demo):
    with pytest.raises(SystemExit, match="Falta la variable de entorno OPENAI_API_KEY"):
        demo("--llm")


def test_tfg_y_llm_se_excluyen(demo, capsys):
    with pytest.raises(SystemExit):
        demo("--tfg", "--llm")
    assert "not allowed with" in capsys.readouterr().err


def test_llm_usa_el_modelo_real_para_evaluar_y_resumir(demo, monkeypatch):
    """La respuesta de OpenAI se sustituye: se mira lo que se habría enviado."""
    peticiones = []
    criterio = {"nivel": "YES", "justificacion": "-"}
    evaluacion = dict.fromkeys(("motivation", "novelty", "clarity", "grammar_style", "typos"), criterio)

    def sin_red(self, messages, stop=None, run_manager=None, **kwargs):
        peticiones.append(self._get_request_payload(messages, stop=stop, **kwargs))
        if "response_format" in kwargs:  # la salida estructurada del evaluador
            datos = {"seccion": "-", **evaluacion}
            mensaje = AIMessage(json.dumps(datos), additional_kwargs={"parsed": datos})
        else:
            mensaje = AIMessage("Resumen del modelo.")
        return ChatResult(generations=[ChatGeneration(message=mensaje)])

    monkeypatch.setattr(ChatOpenAI, "_generate", sin_red)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-simulada")

    salida = demo("--llm")

    # Sin nada que revisar, no hay pausa
    assert "PAUSA" not in salida and salida.count("Resumen:\n> Resumen del modelo.\n") == 3
    assert {(p["model"], p["reasoning_effort"]) for p in peticiones} == {("gpt-6-luna", "none")}
    assert sorted(p["temperature"] for p in peticiones) == [0, 0, 0, 0.2, 0.2, 0.2]
