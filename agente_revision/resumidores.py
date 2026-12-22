"""Interfaz Resumidor y sus dos adaptadores: primera frase (sin coste) y el GptHandler de la app."""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Protocol

# Copia del prompt de server/src/services/summary.py: importar ese módulo arrastra mongoengine y los modelos.
PROMPT_RESUMEN = """Act as a research paper summarizer. I will provide you with a research paper section by section, and you will create a summary of the main points and findings of the paper section.
Your focus lies on the '{section_name}' section of a manuscript titled {article_title}, Process the provided {section_name} section, summarize it according to the following instructions:
Your summary should be concise and should accurately and objectively communicate the key points of the paper.
You should not include any personal opinions or interpretations in your summary, but rather focus on objectively presenting the information from the paper.
Your summary should be written in your own words and should not include any direct quotes from the paper. Please ensure that your summary is clear, concise, and accurately reflects the content of the original paper.

The summary generated for section {section_name} must be in Markdown format.

Section text:"""


class ErrorResumen(Exception):
    """No hay resumen de la sección."""


class Resumidor(Protocol):
    def resumir(self, titulo: str, seccion: str, texto: str) -> str: ...


class ResumidorSimple:
    """Sin LLM y sin coste: se queda con la primera frase de la sección."""

    def resumir(self, titulo: str, seccion: str, texto: str) -> str:
        frase = re.split(r"(?<=[.!?])\s", texto.strip(), maxsplit=1)[0]
        if not frase:
            raise ErrorResumen("La sección está vacía")
        return frase


def importar_gpt_handler():
    """La app importa sus módulos como «src.…» desde server/: hay que añadir esa carpeta al path."""
    server = str(Path(__file__).resolve().parents[1] / "server")
    if server not in sys.path:
        sys.path.insert(0, server)
    from src.services import gptHandler
    return gptHandler


class ResumidorTFG:
    """Adaptador sobre el GptHandler: el agente reutiliza el módulo LLM de la app."""

    def __init__(self, gpt_handler) -> None:
        self.gpt = gpt_handler
        self._errores = importar_gpt_handler().MENSAJES_DE_ERROR

    @classmethod
    def con_openai(cls, api_key: str, modelo: str, temperatura: float = 0.2) -> ResumidorTFG:
        gpt = importar_gpt_handler().GptHandler(
            openai_api_key=api_key, system_prompt_base=PROMPT_RESUMEN, temperature=temperatura, model=modelo)
        # Las peticiones llevan el texto del manuscrito: store=False pide que no se guarde la respuesta,
        # pero no quita los registros de abuso. Se añade aquí para no tocar el GptHandler.
        gpt.llm = gpt.llm.bind(store=False)
        return cls(gpt)

    def resumir(self, titulo: str, seccion: str, texto: str) -> str:
        resumen = self.gpt.gpt_request(PROMPT_RESUMEN.format(section_name=seccion, article_title=titulo), texto)
        # El GptHandler no lanza: si no se miran sus textos de error, saldrían como si fueran el resumen.
        if resumen in self._errores or not resumen.strip():
            raise ErrorResumen(resumen.strip() or "El modelo devolvió un texto vacío")
        return resumen
