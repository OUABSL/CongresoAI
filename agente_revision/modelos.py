"""Tipos del dominio."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

# Los cuatro niveles de evaluación de la app (server/src/services/preEvaluation.py).
Nivel = Literal["YES", "Can be improved", "Must be improved", "Not applicable"]


class Criterio(BaseModel):
    nivel: Nivel
    justificacion: str = Field(description="Una o dos frases con un ejemplo concreto del texto")


class EvaluacionSeccion(BaseModel):
    """Evaluación de una sección con los cinco criterios de la app. Es también el esquema de la
    salida estructurada del LLM: el modelo no devuelve Markdown libre, devuelve este objeto."""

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
