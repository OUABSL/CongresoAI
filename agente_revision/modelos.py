"""Tipos del dominio y estado del grafo."""
from __future__ import annotations

import operator
from typing import Annotated, Literal, TypedDict

from pydantic import BaseModel, ConfigDict, Field

# Los cuatro niveles de evaluación de la app (server/src/services/preEvaluation.py).
Nivel = Literal["YES", "Can be improved", "Must be improved", "Not applicable"]

# Sin esto, un error de validación repite la entrada (el comentario del revisor o la respuesta del
# modelo, que puede citar el manuscrito) y acabaría en los logs y en las trazas.
_SIN_ENTRADA_EN_ERRORES = ConfigDict(hide_input_in_errors=True)


class Criterio(BaseModel):
    model_config = _SIN_ENTRADA_EN_ERRORES

    nivel: Nivel
    justificacion: str = Field(description="Una o dos frases con un ejemplo concreto del texto")


class EvaluacionSeccion(BaseModel):
    """Evaluación de una sección con los cinco criterios de la app. Es también el esquema de la
    salida estructurada del LLM: el modelo no devuelve Markdown libre, devuelve este objeto."""

    model_config = _SIN_ENTRADA_EN_ERRORES

    seccion: str
    motivation: Criterio
    novelty: Criterio
    clarity: Criterio
    grammar_style: Criterio
    typos: Criterio

    def criterios(self) -> dict[str, Criterio]:
        return {n: getattr(self, n) for n in ("motivation", "novelty", "clarity", "grammar_style", "typos")}

    def necesita_revision(self) -> bool:
        return any(c.nivel == "Must be improved" for c in self.criterios().values())


class DecisionHumana(BaseModel):
    """Respuesta de la persona al reanudar el grafo. LangGraph la valida antes de aceptarla."""

    model_config = _SIN_ENTRADA_EN_ERRORES

    aprobado: bool
    comentario: str = ""


class EstadoRevision(TypedDict, total=False):
    """Estado compartido del grafo. Cada nodo devuelve solo las claves que cambia."""

    titulo: str
    secciones: dict[str, str]  # nombre de la sección -> texto
    # Con reducer, las ramas paralelas añaden su evaluación en vez de pisarse.
    evaluaciones: Annotated[list[EvaluacionSeccion], operator.add]
    resumenes: Annotated[dict[str, str], operator.or_]  # cada rama aporta {sección: resumen}
    secciones_a_revisar: list[str]
    decision_humana: DecisionHumana | None
    informe: str


class TareaSeccion(TypedDict):
    """Lo que recibe cada rama paralela."""

    titulo: str
    seccion: str
    texto: str
