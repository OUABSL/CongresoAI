"""Demo del agente. Desde la raíz del repo:

    python demo.py          sin coste: evaluador de reglas y primera frase como resumen
    python demo.py --tfg    sin coste: el resumen lo hace el GptHandler de la app con un modelo simulado
    python demo.py --llm    modelo real de OpenAI para todo (necesita OPENAI_API_KEY)
"""
from __future__ import annotations

import argparse
import os
from itertools import cycle

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_openai import ChatOpenAI
from langgraph.types import Command

from agente_revision.ejemplos import MANUSCRITO_CON_PROBLEMAS
from agente_revision.evaluadores import EvaluadorLLM, EvaluadorReglas
from agente_revision.grafo_revision import construir_grafo
from agente_revision.resumidores import ResumidorTFG

MODELO = "gpt-6-luna"


def resumidor_simulado() -> ResumidorTFG:
    """El GptHandler real de la app (troceo, tokens, mensajes) con un modelo simulado dentro."""
    resumidor = ResumidorTFG.con_openai("sk-simulada", MODELO)
    resumidor.gpt.llm = GenericFakeChatModel(messages=cycle([AIMessage("Resumen simulado de la sección.")]))
    return resumidor


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    modo = parser.add_mutually_exclusive_group()
    modo.add_argument("--tfg", action="store_true", help="resumen con el GptHandler de la app, modelo simulado")
    modo.add_argument("--llm", action="store_true", help="modelo real de OpenAI (tiene coste)")
    args = parser.parse_args()

    if args.llm:
        if not (clave := os.getenv("OPENAI_API_KEY")):
            raise SystemExit("Falta la variable de entorno OPENAI_API_KEY")
        # Sin razonamiento: con él, la API no admite temperature
        evaluador = EvaluadorLLM(ChatOpenAI(model=MODELO, temperature=0, reasoning_effort="none"))
        resumidor = ResumidorTFG.con_openai(clave, MODELO)
    else:
        evaluador, resumidor = EvaluadorReglas(), resumidor_simulado() if args.tfg else None

    grafo = construir_grafo(evaluador, resumidor)
    config = {"configurable": {"thread_id": "manuscrito-1"}}  # un hilo por manuscrito

    salida = grafo.invoke(MANUSCRITO_CON_PROBLEMAS, config)
    if "__interrupt__" in salida:  # un modelo real puede no encontrar nada que revisar
        print("PAUSA para revisión humana:", salida["__interrupt__"][0].value)
        decision = {"aprobado": True, "comentario": "Pedir más detalle en Methodology."}
        print("Se reanuda con:", decision, end="\n\n")
        salida = grafo.invoke(Command(resume=decision), config)
    print(salida["informe"])


if __name__ == "__main__":
    main()
