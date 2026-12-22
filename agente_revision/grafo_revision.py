"""Pre-revisión como grafo: una rama por sección, ruta condicional y revisión humana."""
from __future__ import annotations

import logging
from typing import Literal

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph
from langgraph.types import Overwrite, Send, interrupt
from opentelemetry import metrics, trace

from .evaluadores import Evaluador
from .modelos import Criterio, DecisionHumana, EstadoRevision, EvaluacionSeccion, TareaSeccion
from .resumidores import ErrorResumen, Resumidor, ResumidorSimple

SIN_RESUMEN = "(resumen no disponible)"

logger = logging.getLogger(__name__)

# Si nadie configura OpenTelemetry, contar y anotar spans no hace nada. Las etiquetas no llevan texto
# del autor: sería confidencial y crearía series sin límite.
_medidor = metrics.get_meter(__package__)
_revisiones = _medidor.create_counter("tfg.revisiones", unit="{revision}",
                                      description="Pre-revisiones terminadas, por resultado")
_resumenes_fallidos = _medidor.create_counter("tfg.resumenes.fallidos", unit="{resumen}",
                                              description="Secciones que salen sin resumen")


def _checkpointer_en_memoria() -> InMemorySaver:
    """La pausa no sobrevive a un reinicio del proceso; para eso hace falta un checkpointer persistente."""
    # El estado guarda clases propias y hay que declararlas para poder deserializarlas.
    propias = (EvaluacionSeccion, Criterio, DecisionHumana)
    return InMemorySaver(serde=JsonPlusSerializer(allowed_msgpack_modules=propias))


def _en_una_linea(texto: str) -> str:
    """Para el informe: con saltos de línea, un texto ajeno podría imitar un título o la decisión humana."""
    return " ".join(texto.split())


def construir_grafo(evaluador: Evaluador, resumidor: Resumidor | None = None, checkpointer=None):
    resumidor = resumidor or ResumidorSimple()

    def preparar(estado: EstadoRevision) -> dict:
        if not estado.get("secciones"):
            raise ValueError("El manuscrito no tiene secciones")
        # Un hilo puede recibir otra versión del manuscrito: se limpian las evaluaciones, los resúmenes,
        # la decisión y el informe (Overwrite se salta el reducer, que solo añade). La entrada tiene que
        # venir completa, con titulo y secciones: una clave ausente conserva el valor anterior.
        return {"evaluaciones": Overwrite([]), "resumenes": Overwrite({}), "decision_humana": None, "informe": ""}

    def repartir(estado: EstadoRevision) -> list[Send]:
        return [Send(nodo, {"titulo": estado["titulo"], "seccion": nombre, "texto": texto})
                for nombre, texto in estado["secciones"].items()
                for nodo in ("evaluar_seccion", "resumir_seccion")]

    def evaluar_seccion(tarea: TareaSeccion) -> dict:
        return {"evaluaciones": [evaluador.evaluar(tarea["titulo"], tarea["seccion"], tarea["texto"])]}

    def resumir_seccion(tarea: TareaSeccion) -> dict:
        try:
            resumen = resumidor.resumir(tarea["titulo"], tarea["seccion"], tarea["texto"])
        except ErrorResumen:
            resumen = SIN_RESUMEN  # el informe sale igual
            trace.get_current_span().set_status(trace.StatusCode.ERROR, "resumen no disponible")
            _resumenes_fallidos.add(1)
        return {"resumenes": {tarea["seccion"]: resumen}}

    def consolidar(estado: EstadoRevision) -> dict:
        por_nombre = {e.seccion: e for e in estado["evaluaciones"]}
        a_revisar = [n for n in estado["secciones"] if por_nombre[n].necesita_revision()]
        trace.get_current_span().set_attributes(
            {"tfg.secciones.total": len(estado["secciones"]), "tfg.secciones.a_revisar": len(a_revisar)})
        return {"secciones_a_revisar": a_revisar}

    def ruta(estado: EstadoRevision) -> Literal["revision_humana", "informe"]:
        return "revision_humana" if estado["secciones_a_revisar"] else "informe"

    def revision_humana(estado: EstadoRevision) -> dict:
        # Al reanudar, este nodo se ejecuta otra vez desde el principio: antes de interrupt no puede
        # haber nada que no deba ocurrir dos veces. Una respuesta que no cumple el esquema no llega al
        # estado ni aprueba, y la siguiente la sustituye; hasta entonces, reanudar sin una nueva
        # repite el mismo error.
        decision = interrupt({
            "mensaje": "Hay secciones con 'Must be improved'. ¿Se envía el informe al autor?",
            "secciones": estado["secciones_a_revisar"],
        }, response_schema=DecisionHumana)
        return {"decision_humana": decision}

    def informe(estado: EstadoRevision) -> dict:
        por_nombre = {e.seccion: e for e in estado["evaluaciones"]}
        lineas = [f"# Pre-revisión: {_en_una_linea(estado['titulo'])}", ""]
        for nombre in estado["secciones"]:  # el orden del manuscrito
            # El resumen suele venir en Markdown: citado, sus encabezados no se confunden con los del informe.
            lineas += [f"## {_en_una_linea(nombre)}", "Resumen:"]
            lineas += [f"> {linea}" for linea in estado["resumenes"][nombre].splitlines()]
            lineas.append("")
            lineas += [f"- **{c}**: {v.nivel}. {_en_una_linea(v.justificacion)}"
                       for c, v in por_nombre[nombre].criterios().items()]
            lineas.append("")
        resultado = "sin_revision"
        if decision := estado["decision_humana"]:
            resultado = "aprobado" if decision.aprobado else "retenido"
            lineas.append(f"Revisión humana: {resultado}. {decision.comentario}".rstrip())
        _revisiones.add(1, {"tfg.resultado": resultado})
        logger.info("Pre-revisión terminada: %s, %d secciones", resultado, len(estado["secciones"]))
        return {"informe": "\n".join(lineas)}

    g = StateGraph(EstadoRevision)
    for nodo in (preparar, evaluar_seccion, resumir_seccion, consolidar, revision_humana, informe):
        g.add_node(nodo.__name__, nodo)
    g.add_edge(START, "preparar")
    g.add_conditional_edges("preparar", repartir, ["evaluar_seccion", "resumir_seccion"])
    g.add_edge(["evaluar_seccion", "resumir_seccion"], "consolidar")  # espera a todas las ramas
    g.add_conditional_edges("consolidar", ruta)
    g.add_edge("revision_humana", "informe")
    g.add_edge("informe", END)
    return g.compile(checkpointer=checkpointer or _checkpointer_en_memoria(), name="pre_revision")
