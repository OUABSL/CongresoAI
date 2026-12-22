"""Pre-revisión como grafo: una rama por sección, ruta condicional y revisión humana."""
from __future__ import annotations

from typing import Literal

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph
from langgraph.types import Overwrite, Send, interrupt

from .evaluadores import Evaluador
from .modelos import Criterio, DecisionHumana, EstadoRevision, EvaluacionSeccion, TareaSeccion


def _checkpointer_en_memoria() -> InMemorySaver:
    """La pausa no sobrevive a un reinicio del proceso; para eso hace falta un checkpointer persistente."""
    # El estado guarda clases propias y hay que declararlas para poder deserializarlas.
    propias = (EvaluacionSeccion, Criterio, DecisionHumana)
    return InMemorySaver(serde=JsonPlusSerializer(allowed_msgpack_modules=propias))


def construir_grafo(evaluador: Evaluador, checkpointer=None):
    def preparar(estado: EstadoRevision) -> dict:
        if not estado.get("secciones"):
            raise ValueError("El manuscrito no tiene secciones")
        # Un hilo puede recibir otra versión del manuscrito: se limpian las evaluaciones, la decisión
        # y el informe (Overwrite se salta el reducer, que solo añade). La entrada tiene que venir
        # completa, con titulo y secciones: una clave ausente conserva el valor anterior.
        return {"evaluaciones": Overwrite([]), "decision_humana": None, "informe": ""}

    def repartir(estado: EstadoRevision) -> list[Send]:
        return [Send("evaluar_seccion", {"titulo": estado["titulo"], "seccion": nombre, "texto": texto})
                for nombre, texto in estado["secciones"].items()]

    def evaluar_seccion(tarea: TareaSeccion) -> dict:
        return {"evaluaciones": [evaluador.evaluar(tarea["titulo"], tarea["seccion"], tarea["texto"])]}

    def consolidar(estado: EstadoRevision) -> dict:
        por_nombre = {e.seccion: e for e in estado["evaluaciones"]}
        return {"secciones_a_revisar": [n for n in estado["secciones"] if por_nombre[n].necesita_revision()]}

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
        lineas = [f"# Pre-revisión: {estado['titulo']}", ""]
        for nombre in estado["secciones"]:  # el orden del manuscrito
            lineas.append(f"## {nombre}")
            lineas += [f"- **{c}**: {v.nivel}. {v.justificacion}" for c, v in por_nombre[nombre].criterios().items()]
            lineas.append("")
        if decision := estado["decision_humana"]:
            resultado = "aprobado" if decision.aprobado else "retenido"
            lineas.append(f"Revisión humana: {resultado}. {decision.comentario}".rstrip())
        return {"informe": "\n".join(lineas)}

    g = StateGraph(EstadoRevision)
    for nodo in (preparar, evaluar_seccion, consolidar, revision_humana, informe):
        g.add_node(nodo.__name__, nodo)
    g.add_edge(START, "preparar")
    g.add_conditional_edges("preparar", repartir, ["evaluar_seccion"])
    g.add_edge("evaluar_seccion", "consolidar")
    g.add_conditional_edges("consolidar", ruta)
    g.add_edge("revision_humana", "informe")
    g.add_edge("informe", END)
    return g.compile(checkpointer=checkpointer or _checkpointer_en_memoria(), name="pre_revision")
