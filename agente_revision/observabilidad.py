"""Trazas, métricas y logs del agente con OpenTelemetry.

Se llama una vez por proceso, antes de construir el grafo y después de configurar el logging de la
aplicación, si tiene alguno propio:

    obs = configurar_observabilidad("otlp")   # o "consola"
    ...
    obs.cerrar()                              # envía lo que quede pendiente

Con "otlp" el destino es OTEL_EXPORTER_OTLP_ENDPOINT (por defecto, http://localhost:4318).
"""
from __future__ import annotations

import logging
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from opentelemetry import metrics, trace
from opentelemetry.exporter.otlp.proto.http.log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.langchain import LangchainInstrumentor
from opentelemetry.instrumentation.logging import LoggingInstrumentor
from opentelemetry.instrumentation.logging.handler import LoggingHandler
from opentelemetry.logs import set_logger_provider
from opentelemetry.sdk.logs import LoggerProvider
from opentelemetry.sdk.logs.export import BatchLogRecordProcessor, ConsoleLogRecordExporter, LogRecordExporter
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import ConsoleMetricExporter, MetricReader, PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter, SpanExporter


@dataclass
class Observabilidad:
    proveedores: tuple[TracerProvider, MeterProvider, LoggerProvider]

    def cerrar(self) -> None:
        # A la vez: sin receptor cada uno agota su plazo de envío, y uno detrás de otro se suman
        with ThreadPoolExecutor() as hilos:
            list(hilos.map(lambda proveedor: proveedor.shutdown(), self.proveedores))


def configurar_observabilidad(destino: str = "otlp", *,
                              exportador_trazas: SpanExporter | None = None,
                              lector_metricas: MetricReader | None = None,
                              exportador_logs: LogRecordExporter | None = None) -> Observabilidad:
    """destino: "otlp" o "consola". Los otros tres argumentos sustituyen al destino, para los tests."""
    if destino not in ("otlp", "consola"):
        raise ValueError(f'El destino es "otlp" o "consola", no {destino!r}')
    # La instrumentación guarda prompts y respuestas si no se le dice otra cosa, y un manuscrito sin
    # publicar es confidencial. Quien quiera verlos tiene que pedirlo con esta misma variable.
    os.environ["TRACELOOP_TRACE_CONTENT"] = os.getenv("TRACELOOP_TRACE_CONTENT") or "false"
    # Segundos por envío. Con los 10 de serie y nadie escuchando, cerrar tarda más de 10 s en Windows.
    os.environ.setdefault("OTEL_EXPORTER_OTLP_TIMEOUT", "1")

    otlp = destino == "otlp"
    exportador_trazas = exportador_trazas or (OTLPSpanExporter() if otlp else ConsoleSpanExporter())
    lector_metricas = lector_metricas or PeriodicExportingMetricReader(
        OTLPMetricExporter() if otlp else ConsoleMetricExporter())
    exportador_logs = exportador_logs or (OTLPLogExporter() if otlp else ConsoleLogRecordExporter())
    recurso = Resource.create({"service.name": "tfg-agente-revision"})

    trazas = TracerProvider(resource=recurso)
    trazas.add_span_processor(BatchSpanProcessor(exportador_trazas))
    trace.set_tracer_provider(trazas)

    medidas = MeterProvider(resource=recurso, metric_readers=[lector_metricas])
    metrics.set_meter_provider(medidas)

    # El logging de siempre, con el trace_id y el span_id del momento
    registros = LoggerProvider(resource=recurso)
    registros.add_log_record_processor(BatchLogRecordProcessor(exportador_logs))
    set_logger_provider(registros)
    # Sin ningún handler, logging escribe los avisos con su salida de último recurso, y deja de usarla
    # en cuanto haya uno, como el de OpenTelemetry: se pone a mano para que se sigan viendo por pantalla.
    raiz = logging.getLogger()
    if not raiz.handlers:
        raiz.addHandler(logging.lastResort)
    LoggingInstrumentor().instrument(log_handler_level=logging.INFO)
    for manejador in raiz.handlers:
        if isinstance(manejador, LoggingHandler):
            # Los avisos de la propia librería (que un envío ha fallado) no van por OTLP: al cerrar
            # serían otro envío que esperar
            manejador.addFilter(lambda registro: not registro.name.startswith("opentelemetry."))
    logging.getLogger(__package__).setLevel(logging.INFO)  # el nivel de la raíz puede ser WARNING

    # Un span por grafo, nodo, llamada al modelo y herramienta, y métricas de tokens y duración
    LangchainInstrumentor().instrument(tracer_provider=trazas, meter_provider=medidas)
    return Observabilidad((trazas, medidas, registros))
