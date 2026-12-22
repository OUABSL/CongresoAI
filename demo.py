"""Demo del agente, sin coste y sin red. Desde la raíz del repo: python demo.py"""
from __future__ import annotations

from langgraph.types import Command

from agente_revision.ejemplos import MANUSCRITO_CON_PROBLEMAS
from agente_revision.evaluadores import EvaluadorReglas
from agente_revision.grafo_revision import construir_grafo


def main() -> None:
    grafo = construir_grafo(EvaluadorReglas())
    config = {"configurable": {"thread_id": "manuscrito-1"}}  # un hilo por manuscrito

    salida = grafo.invoke(MANUSCRITO_CON_PROBLEMAS, config)
    print("PAUSA para revisión humana:", salida["__interrupt__"][0].value)

    decision = {"aprobado": True, "comentario": "Pedir más detalle en Methodology."}
    print("Se reanuda con:", decision, end="\n\n")
    salida = grafo.invoke(Command(resume=decision), config)
    print(salida["informe"])


if __name__ == "__main__":
    main()
