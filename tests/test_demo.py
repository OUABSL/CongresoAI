import io
import json
import os
import runpy
import subprocess
import sys
from pathlib import Path

import httpx2
import pytest
from langgraph.errors import GraphRecursionError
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
def test_la_demo_sin_clave_ensena_la_pausa_el_informe_y_la_conversacion(demo, opciones, resumen):
    pausa, resto = demo(*opciones).split("# Pre-revisión: ")
    informe, conversacion = resto.split("--- Pregunta al asistente ---")
    assert "PAUSA para revisión humana" in pausa and "'Methodology', 'Results'" in pausa
    assert f"## Methodology\nResumen:\n> {resumen}\n\n- **motivation**" in informe
    assert informe.count("Resumen:\n> ") == 3 and "(resumen no disponible)" not in informe
    assert "Revisión humana: aprobado. Pedir más detalle en Methodology." in informe
    assert "[human] ¿Qué habría que mejorar en Methodology?\n" in conversacion
    assert "[ai] ver_evaluacion({'nombre': 'Methodology'})\n" in conversacion
    assert '[tool] {"seccion":"Methodology"' in conversacion
    assert "[ai] Methodology tiene 'Must be improved' en clarity: es demasiado corta." in conversacion


def test_un_caracter_que_la_salida_no_admite_no_rompe_la_demo(demo, monkeypatch):
    # La salida redirigida en un Windows europeo: cp1252, donde no existe «≥»
    salida = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    monkeypatch.setattr("sys.stdout", salida)
    monkeypatch.setattr("agente_revision.resumidores.ResumidorSimple.resumir", lambda *a: "Precisión ≥ 0,9")
    demo()
    salida.flush()
    assert "> Precisión \\u2265 0,9".encode("cp1252") in salida.buffer.getvalue()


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


def pedir(herramienta, argumentos, n=1):
    """Una petición de herramienta tal como la devuelve la Responses API."""
    return {"type": "function_call", "id": f"fc_{n}", "call_id": f"call_{n}", "name": herramienta,
            "arguments": argumentos, "status": "completed"}


def openai_simulado(monkeypatch, asistente):
    """Sustituye el transporte HTTP del SDK de OpenAI (httpx2) y devuelve lo que habría salido: la ruta y el cuerpo de cada petición."""
    peticiones = []
    criterio = {"nivel": "YES", "justificacion": "-"}
    evaluacion = dict.fromkeys(("motivation", "novelty", "clarity", "grammar_style", "typos"), criterio)

    def sin_red(cliente, request, **kwargs):
        cuerpo = json.loads(request.content)
        peticiones.append((request.url.path, cuerpo))
        if request.url.path.endswith("/responses"):  # el asistente
            # Un id distinto cada vez, como la API: LangGraph sustituye los mensajes que lo repiten
            datos = {"id": f"resp_{len(peticiones)}", "object": "response", "created_at": 0, "model": cuerpo["model"],
                     "status": "completed", "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
                     "output": [asistente(cuerpo)]}
        else:  # el evaluador, con salida estructurada, y el resumen
            texto = (json.dumps({"seccion": "-", **evaluacion}) if "response_format" in cuerpo
                     else "Resumen del modelo.")
            datos = {"id": "chat_1", "object": "chat.completion", "created": 0, "model": cuerpo["model"],
                     "choices": [{"index": 0, "finish_reason": "stop",
                                  "message": {"role": "assistant", "content": texto}}]}
        return httpx2.Response(200, json=datos, request=request)

    monkeypatch.setattr(httpx2.Client, "send", sin_red)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-simulada")
    return peticiones


def test_llm_usa_el_modelo_real_para_evaluar_resumir_y_preguntar(demo, monkeypatch):
    def pide_y_responde(cuerpo):
        if cuerpo["input"][-1]["type"] == "function_call_output":
            return {"type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
                    "content": [{"type": "output_text", "text": "Respuesta del modelo.", "annotations": []}]}
        return pedir("ver_evaluacion", '{"nombre": "Methodology"}')

    peticiones = openai_simulado(monkeypatch, pide_y_responde)

    salida = demo("--llm")
    assert "[ai] ver_evaluacion({'nombre': 'Methodology'})" in salida

    # Sin nada que revisar, no hay pausa
    assert "PAUSA" not in salida and salida.count("Resumen:\n> Resumen del modelo.\n") == 3
    assert "[ai] Respuesta del modelo." in salida

    chat = [p for ruta, p in peticiones if ruta.endswith("/chat/completions")]
    assert {(p["model"], p["reasoning_effort"]) for p in chat} == {("gpt-6-luna", "none")}
    assert sorted(p["temperature"] for p in chat) == [0, 0, 0, 0.2, 0.2, 0.2]
    evaluador = [p for p in chat if "response_format" in p]
    assert [(p["response_format"]["json_schema"]["name"], [m["role"] for m in p["messages"]])
            for p in evaluador] == [("EvaluacionSeccion", ["system", "user"])] * 3
    # Todas llevan texto del manuscrito: 3 evaluaciones, 3 resúmenes y 2 del asistente, todas con store=False
    assert [p.get("store") for _, p in peticiones] == [False] * 8

    # Con herramientas, LangChain manda GPT-6 a la Responses API: el razonamiento va en otra clave
    primera, segunda = [p for ruta, p in peticiones if ruta.endswith("/responses")]
    for p in (primera, segunda):
        assert (p["model"], p["reasoning"], p["temperature"]) == ("gpt-6-luna", {"effort": "none"}, 0)
        assert "previous_response_id" not in p
    assert [h["name"] for h in primera["tools"]] == ["listar_secciones", "leer_seccion", "ver_evaluacion"]
    # Sin guardar la respuesta no se puede continuar la anterior: la conversación va entera
    sistema, pregunta, llamada, resultado = segunda["input"]
    assert (sistema["role"], pregunta["role"]) == ("system", "user")
    assert pregunta["content"] == "¿Qué habría que mejorar en Methodology?"
    assert (llamada["type"], llamada["name"], llamada["arguments"]) == (
        "function_call", "ver_evaluacion", '{"nombre": "Methodology"}')
    assert (resultado["type"], resultado["call_id"]) == ("function_call_output", llamada["call_id"])
    assert resultado["output"].startswith('{"seccion":"Methodology"')


def test_un_modelo_que_no_para_de_pedir_herramientas_no_deja_la_demo_en_bucle(demo, monkeypatch):
    peticiones = openai_simulado(monkeypatch, lambda cuerpo: pedir("listar_secciones", "{}", len(cuerpo["input"])))
    with pytest.raises(GraphRecursionError):
        demo("--llm")
    assert len([ruta for ruta, _ in peticiones if ruta.endswith("/responses")]) == 5


@pytest.fixture
def telemetria(monkeypatch):
    """Sustituye la configuración de OpenTelemetry, que solo puede hacerse una vez por proceso."""
    llamadas = []

    class Falsa:
        def cerrar(self):
            llamadas.append("cerrar")

    def configurar(destino):
        llamadas.append(destino)
        return Falsa()

    monkeypatch.setattr("agente_revision.observabilidad.configurar_observabilidad", configurar)
    return llamadas


@pytest.mark.parametrize("opciones, llamadas", [
    ([], []),
    (["--otel"], ["otlp", "cerrar"]),
    (["--otel", "consola"], ["consola", "cerrar"]),
    (["--tfg", "--otel"], ["otlp", "cerrar"]),
])
def test_otel_configura_una_vez_y_cierra(demo, telemetria, opciones, llamadas):
    assert "Revisión humana: aprobado" in demo(*opciones)
    assert telemetria == llamadas


def test_otel_cierra_tambien_si_la_ejecucion_falla(demo, telemetria, monkeypatch):
    openai_simulado(monkeypatch, lambda cuerpo: pedir("listar_secciones", "{}", len(cuerpo["input"])))
    with pytest.raises(GraphRecursionError):
        demo("--llm", "--otel")
    assert telemetria == ["otlp", "cerrar"]
