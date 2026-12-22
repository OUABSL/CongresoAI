"""La telemetría, con exportadores en memoria, un receptor OTLP local y la demo en otro proceso."""
import os
import socket
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx2
import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langchain_openai import ChatOpenAI
from langgraph.types import Command
from opentelemetry import trace
from opentelemetry.instrumentation.langchain import LangchainInstrumentor
from opentelemetry.instrumentation.logging import LoggingInstrumentor
from opentelemetry.logs import get_logger_provider
from opentelemetry.sdk.logs.export import InMemoryLogRecordExporter
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import ValidationError

from agente_revision.asistente import construir_asistente
from agente_revision.ejemplos import MANUSCRITO_CON_PROBLEMAS, MANUSCRITO_CORRECTO
from agente_revision.evaluadores import EvaluadorLLM, EvaluadorReglas
from agente_revision.grafo_revision import construir_grafo
from agente_revision.observabilidad import configurar_observabilidad
from agente_revision.resumidores import ErrorResumen, ResumidorTFG
from tests.falsos import con_guion, pide, siempre

RAIZ = Path(__file__).parents[1]
EXPORTADOR, LECTOR, REGISTROS = InMemorySpanExporter(), InMemoryMetricReader(), InMemoryLogRecordExporter()

# Lo que no puede salir del proceso: título, texto, comentario del revisor, resumen y chat
PRIVADO = ["Explainable Credit Scoring", "Credit risk models", "We train a model", "COMENTARIO-PRIVADO",
           "RESUMEN-PRIVADO", "PREGUNTA-PRIVADA", "RESPUESTA-PRIVADA"]


@pytest.fixture(scope="module")
def obs():
    # Los proveedores globales de OpenTelemetry solo se pueden fijar una vez por proceso.
    with pytest.MonkeyPatch.context() as entorno:
        entorno.delenv("TRACELOOP_TRACE_CONTENT", raising=False)  # tiene que apagarla la configuración
        entorno.delenv("OTEL_EXPORTER_OTLP_TIMEOUT", raising=False)
        obs = configurar_observabilidad(exportador_trazas=EXPORTADOR, lector_metricas=LECTOR,
                                        exportador_logs=REGISTROS)
        yield obs
        obs.cerrar()
        LangchainInstrumentor().uninstrument()
        LoggingInstrumentor().uninstrument()


@pytest.fixture
def spans(obs):
    trace.get_tracer_provider().force_flush()
    EXPORTADOR.clear()

    def leer():
        trace.get_tracer_provider().force_flush()
        return EXPORTADOR.get_finished_spans()
    return leer


@pytest.fixture
def logs(obs):
    get_logger_provider().force_flush()
    REGISTROS.clear()

    def leer():
        get_logger_provider().force_flush()
        return [r.log_record for r in REGISTROS.get_finished_logs()]
    return leer


def ejecutar(hilo, resumidor=None, aprobado=True, manuscrito=MANUSCRITO_CON_PROBLEMAS):
    grafo, config = construir_grafo(EvaluadorReglas(), resumidor), {"configurable": {"thread_id": hilo}}
    if "__interrupt__" in grafo.invoke(manuscrito, config):
        grafo.invoke(Command(resume={"aprobado": aprobado, "comentario": "COMENTARIO-PRIVADO"}), config)


class FallaEnResults:
    def resumir(self, titulo, seccion, texto):
        if seccion == "Results":
            raise ErrorResumen("sin resumen")
        return "Resumen."


def puntos(metrica=None):
    datos = LECTOR.get_metrics_data()
    return [p for rm in (datos.resource_metrics if datos else []) for sm in rm.scope_metrics for m in sm.metrics
            if metrica in (None, m.name) for p in m.data.data_points]


def total(metrica, resultado=None):
    return sum(p.value for p in puntos(metrica) if resultado in (None, p.attributes.get("tfg.resultado")))


@pytest.mark.parametrize("manuscrito, ejecuciones", [(MANUSCRITO_CORRECTO, 1), (MANUSCRITO_CON_PROBLEMAS, 2)],
                         ids=["sin-pausa", "con-pausa"])
def test_una_traza_por_ejecucion_unidas_por_el_hilo(spans, crear_gpt, manuscrito, ejecuciones):
    hilo = f"hilo-trazas-{ejecuciones}"
    ejecutar(hilo, ResumidorTFG(crear_gpt()), manuscrito=manuscrito)  # con llamadas al modelo en las ramas
    trazas = spans()
    raices = [s for s in trazas if s.parent is None]
    assert [s.name for s in raices] == ["invoke_agent pre_revision"] * ejecuciones
    assert len({s.context.trace_id for s in trazas}) == ejecuciones  # nada queda suelto en otra traza
    assert {s.attributes["gen_ai.conversation.id"] for s in raices} == {hilo}


def test_consolidar_lleva_cuantas_secciones_hay_y_cuantas_revisar(spans):
    ejecutar("hilo-consolidar")
    [nodo] = [s for s in spans() if s.name == "execute_task consolidar"]
    assert (nodo.attributes["tfg.secciones.total"], nodo.attributes["tfg.secciones.a_revisar"]) == (3, 2)


def test_un_resumen_fallido_se_ve_en_rojo_y_suma_en_la_metrica(spans):
    antes = total("tfg.resumenes.fallidos")
    ejecutar("hilo-fallo", FallaEnResults())
    estados = [s.status.status_code.name for s in spans() if s.name == "execute_task resumir_seccion"]
    assert sorted(estados) == ["ERROR", "UNSET", "UNSET"]
    assert total("tfg.resumenes.fallidos") - antes == 1


@pytest.mark.parametrize("resultado, manuscrito, aprobado", [
    ("sin_revision", MANUSCRITO_CORRECTO, True),
    ("aprobado", MANUSCRITO_CON_PROBLEMAS, True),
    ("retenido", MANUSCRITO_CON_PROBLEMAS, False),
])
def test_las_revisiones_se_cuentan_por_resultado(obs, resultado, manuscrito, aprobado):
    antes, antes_todas = total("tfg.revisiones", resultado), total("tfg.revisiones")
    ejecutar(f"hilo-{resultado}", aprobado=aprobado, manuscrito=manuscrito)
    assert total("tfg.revisiones", resultado) - antes == 1
    assert total("tfg.revisiones") - antes_todas == 1


def test_cada_ejecucion_deja_un_log_unido_a_su_traza(spans, logs):
    ejecutar("hilo-log", aprobado=False)
    [informe] = [s for s in spans() if s.name == "execute_task informe"]
    [registro] = [r for r in logs() if r.body == "Pre-revisión terminada: retenido, 3 secciones"]
    assert registro.trace_id == informe.context.trace_id


def test_si_no_se_dice_otra_cosa_cada_envio_espera_un_segundo(obs):
    assert os.environ["OTEL_EXPORTER_OTLP_TIMEOUT"] == "1"  # con los 10 de serie, cerrar sin receptor se alarga


@pytest.mark.parametrize("argumentos", [{"seccion": "CITA-PRIVADA"}, {"nombre": ["CITA-PRIVADA"]}],
                         ids=["otro-argumento", "otro-tipo"])
@pytest.mark.parametrize("herramienta", ["leer_seccion", "ver_evaluacion"])
def test_una_llamada_mal_hecha_no_deja_en_la_traza_lo_que_escribio_el_modelo(spans, logs, herramienta, argumentos):
    llm = con_guion(pide(herramienta, **argumentos), AIMessage("Vale."))
    asistente = construir_asistente(llm, MANUSCRITO_CON_PROBLEMAS["secciones"], [])
    asistente.invoke({"messages": [HumanMessage("?")]}, {"configurable": {"thread_id": "hilo-mal"}})
    trazas = spans()
    [llamada] = [s for s in trazas if s.name == f"execute_tool {herramienta}"]
    assert llamada.status.status_code.name == "ERROR"  # el fallo se ve, sin lo que lo provocó
    assert not any("CITA-PRIVADA" in s.to_json(indent=None) for s in trazas)
    assert not any("CITA-PRIVADA" in f"{r.body} {r.attributes}" for r in logs())


def test_un_destino_desconocido_es_un_error():
    with pytest.raises(ValueError, match="grafana"):
        configurar_observabilidad("grafana")


def preguntar_al_asistente():
    llm = con_guion(pide("leer_seccion", nombre="Methodology"), AIMessage("RESPUESTA-PRIVADA"))
    asistente = construir_asistente(llm, MANUSCRITO_CON_PROBLEMAS["secciones"], [])
    asistente.invoke({"messages": [HumanMessage("PREGUNTA-PRIVADA")]}, {"configurable": {"thread_id": "hilo-chat"}})


def test_las_etiquetas_de_las_metricas_no_llevan_texto_del_autor(obs):
    ejecutar("hilo-etiquetas", FallaEnResults())
    preguntar_al_asistente()  # también las métricas de la instrumentación
    assert {k for p in puntos("tfg.revisiones") for k in p.attributes} == {"tfg.resultado"}
    assert {k for p in puntos("tfg.resumenes.fallidos") for k in p.attributes} == set()
    etiquetas = " ".join(str(dict(p.attributes)) for p in puntos())
    autor = [*PRIVADO, *MANUSCRITO_CON_PROBLEMAS["secciones"]]  # tampoco los nombres de las secciones
    assert [texto for texto in autor if texto in etiquetas] == []


def texto_privado_en_la_telemetria(spans, logs, crear_gpt, hilo):
    gpt = crear_gpt()
    gpt.llm = siempre("RESUMEN-PRIVADO")
    grafo, config = construir_grafo(EvaluadorReglas(), ResumidorTFG(gpt)), {"configurable": {"thread_id": hilo}}
    grafo.invoke(MANUSCRITO_CON_PROBLEMAS, config)
    with pytest.raises(ValidationError):  # una respuesta inválida deja su error en la traza
        grafo.invoke(Command(resume={"aprobado": "quizá", "comentario": "COMENTARIO-PRIVADO"}), config)
    grafo.invoke(Command(resume={"aprobado": True, "comentario": "COMENTARIO-PRIVADO"}), config)
    preguntar_al_asistente()

    trazas, registros = spans(), logs()
    assert any(s.name == "ModeloFalso.chat" for s in trazas) and registros  # hay algo que mirar
    en_trazas = " ".join(s.to_json(indent=None) for s in trazas)
    en_logs = " ".join(f"{r.body} {r.attributes}" for r in registros)
    return ([t for t in PRIVADO if t in en_trazas], [t for t in PRIVADO if t in en_logs])


def test_ni_manuscrito_ni_comentarios_ni_chat_en_las_trazas_ni_en_los_logs(spans, logs, crear_gpt):
    assert texto_privado_en_la_telemetria(spans, logs, crear_gpt, "hilo-privado") == ([], [])


def test_con_la_captura_encendida_saldria_todo(spans, logs, crear_gpt, monkeypatch):
    monkeypatch.setenv("TRACELOOP_TRACE_CONTENT", "true")  # el valor por defecto de la instrumentación
    en_trazas, _ = texto_privado_en_la_telemetria(spans, logs, crear_gpt, "hilo-capturado")
    assert en_trazas == PRIVADO


def test_una_respuesta_invalida_del_modelo_no_deja_su_contenido_en_la_traza(spans, logs, monkeypatch):
    def responder(cliente, request, **kwargs):
        mensaje = {"role": "assistant", "content": '{"seccion": "FRASE-DEL-MANUSCRITO"}'}
        datos = {"id": "chat_1", "object": "chat.completion", "created": 0, "model": "gpt-6-luna",
                 "choices": [{"index": 0, "finish_reason": "stop", "message": mensaje}]}
        return httpx2.Response(200, json=datos, request=request)

    monkeypatch.setattr(httpx2.Client, "send", responder)
    llm = ChatOpenAI(model="gpt-6-luna", api_key="sk-simulada", max_retries=0)
    with pytest.raises(ValidationError):
        construir_grafo(EvaluadorLLM(llm)).invoke(MANUSCRITO_CORRECTO, {"configurable": {"thread_id": "hilo-malo"}})
    trazas = spans()
    assert any(s.status.status_code.name == "ERROR" for s in trazas)
    assert not any("FRASE-DEL" in s.to_json(indent=None) for s in trazas)
    assert not any("FRASE-DEL" in f"{r.body} {r.attributes}" for r in logs())


def entorno_limpio(**variables):
    """Sin lo que hayan dejado aquí la configuración de los otros tests o la máquina."""
    base = {k: v for k, v in os.environ.items() if not k.startswith(("OTEL_", "TRACELOOP_"))}
    return {**base, "PYTHONIOENCODING": "utf-8", **variables}


SIN_CONFIGURAR = """
from langgraph.types import Command
from opentelemetry import metrics, trace
from agente_revision.ejemplos import MANUSCRITO_CON_PROBLEMAS
from agente_revision.evaluadores import EvaluadorReglas
from agente_revision.grafo_revision import construir_grafo
from agente_revision.resumidores import ErrorResumen

class Falla:
    def resumir(self, titulo, seccion, texto):
        raise ErrorResumen("sin resumen")

grafo, config = construir_grafo(EvaluadorReglas(), Falla()), {"configurable": {"thread_id": "1"}}
grafo.invoke(MANUSCRITO_CON_PROBLEMAS, config)
print(grafo.invoke(Command(resume={"aprobado": False}), config)["informe"])
print(type(trace.get_tracer_provider()).__name__, type(metrics.get_meter_provider()).__name__)
"""

# Cuenta desde que la demo está cargada: lo que tarda en cargarse depende del disco, no del cierre
DEMO_CRONOMETRADA = """
import sys, time, demo
sys.argv = ["demo.py", "--otel"]
inicio = time.monotonic()
demo.main()
print(time.monotonic() - inicio)
"""

# En los dos siguientes, os._exit se salta los atexit de OpenTelemetry: solo llega lo que envíe cerrar()
DEMO_SIN_ATEXIT = """
import os, runpy, sys
sys.argv = ["demo.py", "--otel"]
runpy.run_path("demo.py", run_name="__main__")
os._exit(0)
"""

# Más de un lote de spans y de logs, y dos avisos con el logging sin configurar
VARIOS_LOTES = """
import logging, os
from opentelemetry import trace
from agente_revision.observabilidad import configurar_observabilidad

obs = configurar_observabilidad()
trazador, registro = trace.get_tracer("prueba"), logging.getLogger("agente_revision")
for n in range(1000):
    trazador.start_span(f"span-{n:04}").end()
    registro.info("log-%04d", n)
logging.getLogger("opentelemetry.prueba").warning("AVISO-DE-LA-LIBRERIA")
logging.getLogger("otra.libreria").warning("AVISO-DE-OTRO")
trazador.start_span("ULTIMO-SPAN").end()
registro.info("ULTIMO-LOG")
obs.cerrar()
os._exit(0)
"""

CONFIGURADO_ANTES = """
import logging, os
from agente_revision.observabilidad import configurar_observabilidad

logging.basicConfig(format="YA %(message)s")
obs = configurar_observabilidad()
logging.getLogger("otra.libreria").warning("AVISO-DE-OTRO")
print(os.environ["OTEL_EXPORTER_OTLP_TIMEOUT"])
obs.cerrar()
"""


@pytest.fixture(scope="module")
def procesos():
    """Lanza a la vez los procesos, que no dependen entre sí: casi todo lo que tardan es arrancar y
    esperar. Da el futuro de cada uno y lo que ha llegado a un receptor OTLP de mentira en esta máquina."""
    recibido = []

    class Receptor(BaseHTTPRequestHandler):
        def do_POST(self):
            recibido.append((self.path, self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    with socket.socket() as libre:
        libre.bind(("127.0.0.1", 0))
        cerrado = libre.getsockname()[1]
    with ThreadingHTTPServer(("127.0.0.1", 0), Receptor) as servidor:
        threading.Thread(target=servidor.serve_forever, daemon=True).start()
        # «localhost», como el destino por defecto: en Windows son dos direcciones que probar, y el
        # receptor, como un Grafana local, solo escucha en IPv4
        escucha = f"http://localhost:{servidor.server_port}"
        ordenes = {
            "sin_configurar": (["-c", SIN_CONFIGURAR], {}),
            "sin_receptor": (["-c", DEMO_CRONOMETRADA],
                             {"OTEL_EXPORTER_OTLP_ENDPOINT": f"http://localhost:{cerrado}"}),
            "consola": (["demo.py", "--otel", "consola"], {}),
            "demo": (["-c", DEMO_SIN_ATEXIT], {"OTEL_EXPORTER_OTLP_ENDPOINT": f"{escucha}/demo"}),
            "lotes": (["-c", VARIOS_LOTES], {"OTEL_EXPORTER_OTLP_ENDPOINT": f"{escucha}/lotes"}),
            "captura_vacia": (["-c", DEMO_SIN_ATEXIT], {"OTEL_EXPORTER_OTLP_ENDPOINT": f"{escucha}/captura_vacia",
                                                        "TRACELOOP_TRACE_CONTENT": ""}),
            "captura_encendida": (["-c", DEMO_SIN_ATEXIT],
                                  {"OTEL_EXPORTER_OTLP_ENDPOINT": f"{escucha}/captura_encendida",
                                   "TRACELOOP_TRACE_CONTENT": "true"}),
            "ya_configurado": (["-c", CONFIGURADO_ANTES],
                               {"OTEL_EXPORTER_OTLP_ENDPOINT": f"{escucha}/ya_configurado",
                                "OTEL_EXPORTER_OTLP_TIMEOUT": "7"}),
        }
        with ThreadPoolExecutor() as hilos:
            # El entorno se copia aquí: otros tests lo cambian mientras los procesos corren
            yield {nombre: hilos.submit(subprocess.run, [sys.executable, *argumentos], cwd=RAIZ,
                                        env=entorno_limpio(**variables), capture_output=True, text=True,
                                        encoding="utf-8", timeout=60)
                   for nombre, (argumentos, variables) in ordenes.items()}, recibido
        servidor.shutdown()


def terminado(procesos, nombre):
    proceso = procesos[0][nombre].result()  # si se ha colgado, lanza aquí
    assert proceso.returncode == 0, proceso.stderr
    return proceso


def enviado_por(procesos, nombre):
    """Lo que ha llegado al receptor desde ese proceso, junto y por señal."""
    terminado(procesos, nombre)
    enviado = {}
    for ruta, cuerpo in procesos[1]:
        if ruta.startswith(f"/{nombre}/"):
            senal = ruta.removeprefix(f"/{nombre}")
            enviado[senal] = enviado.get(senal, b"") + cuerpo
    return enviado


def test_sin_configurar_nada_el_grafo_funciona_igual(procesos):
    # En otro proceso: en este, los proveedores globales ya pueden estar fijados
    salida = terminado(procesos, "sin_configurar").stdout
    assert salida.count("> (resumen no disponible)") == 3
    assert "Revisión humana: retenido." in salida
    assert salida.splitlines()[-1] == "ProxyTracerProvider _ProxyMeterProvider"


def test_sin_receptor_la_demo_termina_bien_y_pronto(procesos):
    proceso = terminado(procesos, "sin_receptor")
    assert "Revisión humana: aprobado" in proceso.stdout and "[tool]" in proceso.stdout
    assert float(proceso.stdout.splitlines()[-1]) < 15  # segundos, con la ejecución y el cierre
    for senal in ("spans", "metrics", "logs"):  # que no ha llegado se ve por pantalla
        assert f"Failed to export {senal} batch" in proceso.stderr


def test_con_un_receptor_llegan_trazas_metricas_y_logs_sin_el_manuscrito(procesos):
    enviado = enviado_por(procesos, "demo")
    assert set(enviado) == {"/v1/traces", "/v1/metrics", "/v1/logs"}
    assert b"invoke_agent pre_revision" in enviado["/v1/traces"]
    assert b"invoke_agent asistente_revisor" in enviado["/v1/traces"]  # el último en cerrarse
    assert b"tfg.revisiones" in enviado["/v1/metrics"]
    assert "Pre-revisión terminada".encode() in enviado["/v1/logs"]
    assert privado_en(enviado) == []


def privado_en(enviado):
    """Qué texto del manuscrito o del revisor hay en lo que la demo ha enviado."""
    return [texto for texto in ("Explainable Credit", "Credit risk models", "We train a model", "Pedir más detalle")
            if any(texto.encode() in cuerpo for cuerpo in enviado.values())]


def test_una_captura_vacia_cuenta_como_apagada(procesos):
    enviado = enviado_por(procesos, "captura_vacia")
    assert b"invoke_agent pre_revision" in enviado["/v1/traces"]
    assert privado_en(enviado) == []


def test_quien_enciende_la_captura_la_tiene(procesos):
    trazas = enviado_por(procesos, "captura_encendida")["/v1/traces"]
    assert b"Explainable Credit" in trazas and b"We train a model" in trazas


def test_sin_logging_configurado_los_avisos_siguen_saliendo_por_pantalla(procesos):
    lineas = terminado(procesos, "lotes").stderr.splitlines()
    # Una vez cada uno y sin formato, como antes de configurar; lo que no llega a WARNING, no
    assert lineas.count("AVISO-DE-LA-LIBRERIA") == 1 and lineas.count("AVISO-DE-OTRO") == 1
    assert not any("log-0000" in linea for linea in lineas)
    assert b"AVISO-DE-OTRO" in enviado_por(procesos, "lotes")["/v1/logs"]


def test_con_el_logging_ya_configurado_no_hay_lineas_duplicadas(procesos):
    lineas = terminado(procesos, "ya_configurado").stderr.splitlines()
    assert [linea for linea in lineas if "AVISO-DE-OTRO" in linea] == ["YA AVISO-DE-OTRO"]


def test_se_respeta_el_plazo_de_envio_que_ponga_el_usuario(procesos):
    assert terminado(procesos, "ya_configurado").stdout.strip() == "7"


def test_cerrar_envia_todo_lo_pendiente_hasta_el_ultimo_span_y_el_ultimo_log(procesos):
    enviado = enviado_por(procesos, "lotes")
    for senal, prefijo, ultimo in (("/v1/traces", "span", b"ULTIMO-SPAN"), ("/v1/logs", "log", b"ULTIMO-LOG")):
        faltan = [n for n in range(1000) if f"{prefijo}-{n:04}".encode() not in enviado[senal]]
        assert faltan == [] and ultimo in enviado[senal], senal


def test_los_avisos_de_la_libreria_salen_por_pantalla_y_no_por_otlp(procesos):
    assert b"AVISO-DE-LA-LIBRERIA" not in enviado_por(procesos, "lotes")["/v1/logs"]
    assert "AVISO-DE-LA-LIBRERIA" in terminado(procesos, "lotes").stderr


def test_con_consola_las_tres_senales_salen_por_pantalla(procesos):
    salida = terminado(procesos, "consola").stdout
    for senal in ('"name": "invoke_agent pre_revision"', '"name": "tfg.revisiones"', '"body": "Pre-revisi'):
        assert senal in salida, senal
