"""Demo del agente. Desde la raíz del repo:

    python demo.py          sin coste: evaluador de reglas y primera frase como resumen
    python demo.py --tfg    sin coste: el resumen lo hace el GptHandler de la app con un modelo simulado
    python demo.py --llm    modelo real de OpenAI para todo (necesita OPENAI_API_KEY)

Con --otel se envían trazas, métricas y logs por OTLP a localhost:4318 (o a
OTEL_EXPORTER_OTLP_ENDPOINT); con --otel consola salen por pantalla. Se combina con las otras opciones.

Después del informe hay una pregunta de ejemplo al asistente. Sin --llm, el asistente es un modelo
simulado que sigue un guion.
"""
from __future__ import annotations

import argparse
import os
import sys
from itertools import cycle

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_openai import ChatOpenAI
from langgraph.types import Command

from agente_revision.asistente import construir_asistente
from agente_revision.ejemplos import MANUSCRITO_CON_PROBLEMAS
from agente_revision.evaluadores import EvaluadorLLM, EvaluadorReglas
from agente_revision.grafo_revision import construir_grafo
from agente_revision.observabilidad import configurar_observabilidad
from agente_revision.resumidores import ResumidorTFG

MODELO = "gpt-6-luna"


class ModeloConGuion(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self  # el guion ya decide qué herramienta se pide


def asistente_simulado() -> ModeloConGuion:
    return ModeloConGuion(messages=iter([
        AIMessage("", tool_calls=[{"name": "ver_evaluacion", "args": {"nombre": "Methodology"}, "id": "llamada-1"}]),
        AIMessage("Methodology tiene 'Must be improved' en clarity: es demasiado corta."),
    ]))


def resumidor_simulado() -> ResumidorTFG:
    """El GptHandler real de la app (troceo, tokens, mensajes) con un modelo simulado dentro."""
    resumidor = ResumidorTFG.con_openai("sk-simulada", MODELO)
    resumidor.gpt.llm = GenericFakeChatModel(messages=cycle([AIMessage("Resumen simulado de la sección.")]))
    return resumidor


def preguntar(llm, evaluaciones) -> None:
    """Una pregunta del revisor: el modelo elige qué herramienta usar para contestarla."""
    asistente = construir_asistente(llm, MANUSCRITO_CON_PROBLEMAS["secciones"], evaluaciones)
    # recursion_limit corta a un modelo que no deje de pedir herramientas
    # Otro hilo que el del grafo: con un checkpointer común, la pregunta borraría una pausa pendiente
    config = {"configurable": {"thread_id": "asistente-manuscrito-1"}, "recursion_limit": 10}
    salida = asistente.invoke({"messages": [HumanMessage("¿Qué habría que mejorar en Methodology?")]}, config)
    print("\n--- Pregunta al asistente ---")
    for mensaje in salida["messages"]:
        pedidas = [f"{p['name']}({p['args']})" for p in getattr(mensaje, "tool_calls", [])]
        print(f"[{mensaje.type}]", " ".join(filter(None, [mensaje.text, *pedidas])))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    modo = parser.add_mutually_exclusive_group()
    modo.add_argument("--tfg", action="store_true", help="resumen con el GptHandler de la app, modelo simulado")
    modo.add_argument("--llm", action="store_true", help="modelo real de OpenAI (tiene coste)")
    parser.add_argument("--otel", nargs="?", const="otlp", choices=["otlp", "consola"],
                        help="telemetría por OTLP o por pantalla")
    args = parser.parse_args()
    # Redirigida en Windows, la salida puede ser cp1252: un «≥» del modelo no puede tirar el informe
    sys.stdout.reconfigure(errors="backslashreplace")

    if args.llm:
        if not (clave := os.getenv("OPENAI_API_KEY")):
            raise SystemExit("Falta la variable de entorno OPENAI_API_KEY")
        # Sin razonamiento: con él, la API no admite temperature. Y store=False: con herramientas se usa
        # la Responses API, que por defecto guarda las peticiones, con el texto del manuscrito dentro.
        llm = ChatOpenAI(model=MODELO, temperature=0, reasoning_effort="none", store=False)
        evaluador = EvaluadorLLM(llm)
        resumidor = ResumidorTFG.con_openai(clave, MODELO)
    else:
        llm = asistente_simulado()
        evaluador, resumidor = EvaluadorReglas(), resumidor_simulado() if args.tfg else None

    obs = configurar_observabilidad(args.otel) if args.otel else None  # antes de construir el grafo
    try:
        grafo = construir_grafo(evaluador, resumidor)
        config = {"configurable": {"thread_id": "manuscrito-1"}}  # un hilo por manuscrito

        salida = grafo.invoke(MANUSCRITO_CON_PROBLEMAS, config)
        if "__interrupt__" in salida:  # un modelo real puede no encontrar nada que revisar
            print("PAUSA para revisión humana:", salida["__interrupt__"][0].value)
            decision = {"aprobado": True, "comentario": "Pedir más detalle en Methodology."}
            print("Se reanuda con:", decision, end="\n\n")
            salida = grafo.invoke(Command(resume=decision), config)
        print(salida["informe"])
        preguntar(llm, salida["evaluaciones"])
    finally:
        if obs:
            obs.cerrar()  # también si algo ha fallado: es cuando más falta hace la traza


if __name__ == "__main__":
    main()
