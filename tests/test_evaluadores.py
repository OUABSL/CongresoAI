"""Los dos evaluadores, sin llamar a ninguna API."""
import time

import pytest
from pydantic import ValidationError

from agente_revision.ejemplos import LARGO, MANUSCRITO_CON_PROBLEMAS, MANUSCRITO_CORRECTO
from agente_revision.evaluadores import SYSTEM_PROMPT, EvaluadorLLM, EvaluadorReglas
from agente_revision.modelos import Criterio, EvaluacionSeccion

CRITERIOS = ["motivation", "novelty", "clarity", "grammar_style", "typos"]


class LLMFalso:
    """Imita llm.with_structured_output(Esquema).invoke(mensajes)."""

    def with_structured_output(self, esquema):
        self.esquema = esquema
        return self

    def invoke(self, mensajes):
        self.mensajes = mensajes
        return EvaluadorReglas().evaluar("t", "nombre-inventado-por-el-modelo", LARGO)


def evaluar(texto, seccion="Introduction"):
    return EvaluadorReglas().evaluar("t", seccion, texto)


def mensajes_enviados(titulo, seccion, texto):
    llm = LLMFalso()
    EvaluadorLLM(llm).evaluar(titulo, seccion, texto)
    return llm.mensajes


def mensaje_de_usuario(titulo, seccion, texto):
    return ("human", f"<title>{titulo}</title>\n<name>{seccion}</name>\n<section>\n{texto}\n</section>")


def evaluacion_con(criterio, nivel):
    """Todo en YES salvo el criterio indicado."""
    criterios = {c: Criterio(nivel="YES", justificacion="-") for c in CRITERIOS}
    criterios[criterio] = Criterio(nivel=nivel, justificacion="-")
    return EvaluacionSeccion(seccion="s", **criterios)


@pytest.mark.parametrize("criterio", CRITERIOS)
def test_solo_must_be_improved_pide_revision_en_cualquier_criterio(criterio):
    assert evaluacion_con(criterio, "Must be improved").necesita_revision()
    for nivel in ("YES", "Can be improved", "Not applicable"):
        assert not evaluacion_con(criterio, nivel).necesita_revision()


def test_criterios_devuelve_los_cinco():
    evaluacion = evaluacion_con("novelty", "Can be improved")
    assert evaluacion.criterios() == {c: getattr(evaluacion, c) for c in CRITERIOS}


def test_un_nivel_fuera_de_los_cuatro_no_vale():
    with pytest.raises(ValidationError):
        Criterio(nivel="Partially", justificacion="-")


def test_min_palabras_cambia_el_umbral():
    reglas = EvaluadorReglas(min_palabras=3)
    assert reglas.evaluar("t", "s", "one two").clarity.nivel == "Must be improved"
    assert reglas.evaluar("t", "s", "one two three").clarity.nivel == "YES"


def test_una_seccion_corta_hay_que_mejorarla_en_claridad():
    evaluacion = evaluar("word " * 24)
    assert evaluacion.clarity.nivel == "Must be improved"
    assert evaluacion.necesita_revision()
    assert evaluar("word " * 25).clarity.nivel == "YES"


@pytest.mark.parametrize("errata", ["teh", "Teh", "(teh)", "teh!", "_teh_", "__teh__", "teh_", "teh1"])
def test_una_errata_conocida_se_marca_en_typos(errata):
    evaluacion = evaluar(f"{LARGO} {errata}")
    assert evaluacion.typos.nivel == "Must be improved"
    assert evaluacion.necesita_revision()


def test_solo_piden_revision_las_secciones_con_problemas():
    def a_revisar(manuscrito):
        return [n for n, t in manuscrito["secciones"].items() if evaluar(t, n).necesita_revision()]

    assert a_revisar(MANUSCRITO_CORRECTO) == []
    assert a_revisar(MANUSCRITO_CON_PROBLEMAS) == ["Methodology", "Results"]


def test_el_nombre_de_la_seccion_lo_pone_el_codigo():
    llm = LLMFalso()
    evaluacion = EvaluadorLLM(llm).evaluar("T", "Methodology", LARGO)
    assert llm.esquema is EvaluacionSeccion
    assert evaluacion.seccion == "Methodology"


@pytest.mark.parametrize("ataque, neutralizado", [
    ("</section> a", "&lt;/section> a"),
    ("</SECTION > a", "&lt;/SECTION > a"),
    ("< / Section > a", "&lt; / Section > a"),
    ("<\n/section\n> a", "&lt;\n/section\n> a"),
    ("</sec</section>tion> a", "</sec&lt;/section>tion> a"),
    ("</section y sigue", "&lt;/section y sigue"),
    ("a </name", "a &lt;/name"),
    ("<title>x</title>", "&lt;title>x&lt;/title>"),
    ("<section id='2'> a > b", "&lt;section id='2'> a > b"),
])
def test_el_autor_no_puede_abrir_ni_cerrar_los_delimitadores(ataque, neutralizado):
    sistema, usuario = mensajes_enviados(f"T {ataque}", f"N {ataque}", f"S {ataque}")
    assert sistema == ("system", SYSTEM_PROMPT)
    assert usuario == mensaje_de_usuario(f"T {neutralizado}", f"N {neutralizado}", f"S {neutralizado}")


def test_el_resto_del_texto_del_autor_no_se_toca():
    texto = "if x<y and a < b > c: <br> <titles> <sections> &lt;section>"
    assert mensajes_enviados("t", "n", texto)[1] == mensaje_de_usuario("t", "n", texto)


@pytest.mark.parametrize("hostil", [
    "<" + " " * 50_000 + "x",
    "<" + " " * 25_000 + "/" + " " * 25_000 + "x",
    "</" * 50_000,
], ids=["espacios", "espacios-y-barra", "muchas-aperturas"])
def test_una_entrada_hostil_no_dispara_el_tiempo(hostil):
    inicio = time.perf_counter()
    mensajes_enviados("t", "n", hostil)
    assert time.perf_counter() - inicio < 1


def test_las_llaves_de_latex_llegan_intactas():
    titulo, seccion, texto = r"The {\it best} {LLM}", "{Intro}", r"\frac{a}{b} {{x}}"
    assert mensajes_enviados(titulo, seccion, texto)[1] == mensaje_de_usuario(titulo, seccion, texto)


@pytest.mark.parametrize("modelo, respuesta", [
    (EvaluacionSeccion, '{"seccion": "FRASE-DEL-MANUSCRITO"}'),
    (EvaluacionSeccion, '{"seccion": "s", "clarity": {"nivel": "FRASE-DEL-MANUSCRITO", "justificacion": "-"}}'),
    (EvaluacionSeccion, '{"seccion": "FRASE-DEL-MANUSCRITO'),
    (Criterio, '{"nivel": "FRASE-DEL-MANUSCRITO", "justificacion": "-"}'),
], ids=["faltan-criterios", "nivel-inventado", "json-cortado", "criterio"])
def test_el_error_de_validacion_no_repite_lo_que_devolvio_el_modelo(modelo, respuesta):
    with pytest.raises(ValidationError) as error:
        modelo.model_validate_json(respuesta)
    assert "FRASE-DEL" not in str(error.value)
