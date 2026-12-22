"""El grafo completo con el evaluador de reglas, sin llamar a ninguna API."""
import threading
import time
import traceback
from collections import Counter

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from pydantic import BaseModel, ValidationError

from agente_revision.ejemplos import LARGO, MANUSCRITO_CON_PROBLEMAS, MANUSCRITO_CORRECTO
from agente_revision.evaluadores import EvaluadorReglas
from agente_revision.grafo_revision import construir_grafo
from agente_revision.modelos import Criterio, DecisionHumana


class Ajena(BaseModel):
    """Clase que el grafo no usa."""


@pytest.fixture
def grafo():
    return construir_grafo(EvaluadorReglas())


def hilo(nombre):
    return {"configurable": {"thread_id": nombre}}


def titulos(informe):
    return [linea[3:] for linea in informe.splitlines() if linea.startswith("## ")]


def sigue_en_pausa(grafo, config):
    estado = grafo.get_state(config)
    return estado.next == ("revision_humana",) and not estado.values["informe"]


def test_sin_problemas_llega_al_informe_sin_pausa(grafo):
    salida = grafo.invoke(MANUSCRITO_CORRECTO, hilo("a"))
    assert "__interrupt__" not in salida and salida["secciones_a_revisar"] == []
    assert salida["informe"].startswith("# Pre-revisión: Monitoring LLM Agents")
    assert "Revisión humana" not in salida["informe"]


@pytest.mark.parametrize("aprobado, texto", [(True, "aprobado"), (False, "retenido"), ("false", "retenido")])
def test_con_problemas_se_para_y_sigue_con_la_decision(grafo, aprobado, texto):
    salida = grafo.invoke(MANUSCRITO_CON_PROBLEMAS, hilo("b"))
    assert salida["__interrupt__"][0].value["secciones"] == ["Methodology", "Results"]
    assert sigue_en_pausa(grafo, hilo("b"))
    final = grafo.invoke(Command(resume={"aprobado": aprobado, "comentario": "Ver Methodology"}), hilo("b"))
    assert final["informe"].endswith(f"Revisión humana: {texto}. Ver Methodology")


@pytest.mark.parametrize("invalida", [
    True, False, "sí", "", 0, [], {"comentario": "falta decidir"}, {"aprobado": "quizá"}, {"aprobado": None},
])
def test_una_respuesta_invalida_no_aprueba_ni_rompe_el_hilo(grafo, invalida):
    grafo.invoke(MANUSCRITO_CON_PROBLEMAS, hilo("c"))
    with pytest.raises(ValidationError):
        grafo.invoke(Command(resume=invalida), hilo("c"))
    assert sigue_en_pausa(grafo, hilo("c"))
    final = grafo.invoke(Command(resume={"aprobado": False}), hilo("c"))
    assert final["informe"].endswith("Revisión humana: retenido.")


def test_tras_una_respuesta_invalida_la_siguiente_valida_la_sustituye(grafo):
    grafo.invoke(MANUSCRITO_CON_PROBLEMAS, hilo("k"))
    with pytest.raises(ValidationError):
        grafo.invoke(Command(resume={"comentario": "falta decidir"}), hilo("k"))
    # Sin una respuesta nueva, LangGraph vuelve a validar la anterior.
    for sin_respuesta in (Command(resume={}), None):
        with pytest.raises(ValidationError):
            grafo.invoke(sin_respuesta, hilo("k"))
        assert sigue_en_pausa(grafo, hilo("k"))
        assert grafo.get_state(hilo("k")).values["decision_humana"] is None
    final = grafo.invoke(Command(resume={"aprobado": True}), hilo("k"))
    assert final["informe"].endswith("Revisión humana: aprobado.")


@pytest.mark.parametrize("respuesta", [{"comentario": "El autor X plagia"}, "El autor X plagia"])
def test_el_error_de_una_respuesta_invalida_no_lleva_el_comentario(grafo, respuesta):
    grafo.invoke(MANUSCRITO_CON_PROBLEMAS, hilo("l"))
    with pytest.raises(ValidationError) as error:
        grafo.invoke(Command(resume=respuesta), hilo("l"))
    assert "plagia" not in "".join(traceback.format_exception(error.value))


def test_una_respuesta_vacia_deja_el_grafo_en_pausa(grafo):
    grafo.invoke(MANUSCRITO_CON_PROBLEMAS, hilo("d"))
    assert "__interrupt__" in grafo.invoke(Command(resume={}), hilo("d"))
    assert sigue_en_pausa(grafo, hilo("d"))
    assert "aprobado" in grafo.invoke(Command(resume={"aprobado": True}), hilo("d"))["informe"]


def test_cada_seccion_del_informe_lleva_sus_criterios_con_nivel_y_justificacion(grafo):
    grafo.invoke(MANUSCRITO_CON_PROBLEMAS, hilo("m"))
    informe = grafo.invoke(Command(resume={"aprobado": False}), hilo("m"))["informe"]
    resumen, criterios = informe.split("## Methodology\n")[1].split("\n\n")[:2]
    assert resumen == "Resumen:\n> We train a model and evaluate it."
    lineas = criterios.splitlines()
    assert len(lineas) == 5 and "- **clarity**: Must be improved. 7 palabras" in lineas


def test_el_evaluador_recibe_el_titulo_y_el_texto_de_cada_seccion():
    recibido = []

    class Espia(EvaluadorReglas):
        def evaluar(self, titulo, seccion, texto):
            recibido.append((titulo, seccion, texto))
            return super().evaluar(titulo, seccion, texto)

    construir_grafo(Espia()).invoke(MANUSCRITO_CON_PROBLEMAS, hilo("n"))
    titulo, secciones = MANUSCRITO_CON_PROBLEMAS["titulo"], MANUSCRITO_CON_PROBLEMAS["secciones"]
    assert sorted(recibido) == sorted((titulo, nombre, texto) for nombre, texto in secciones.items())


def test_el_informe_sigue_el_orden_del_manuscrito(grafo):
    orden = ["Introduction", "Background", "Results", "Conclusions"]
    salida = grafo.invoke({"titulo": "T", "secciones": dict.fromkeys(orden, LARGO)}, hilo("e"))
    assert titulos(salida["informe"]) == orden


@pytest.mark.parametrize("revisada", [True, False])
def test_una_segunda_version_en_el_mismo_hilo_no_arrastra_la_anterior(grafo, revisada):
    grafo.invoke(MANUSCRITO_CON_PROBLEMAS, hilo("f"))
    if revisada:  # y también si la primera se quedó en pausa
        grafo.invoke(Command(resume={"aprobado": True}), hilo("f"))
    salida = grafo.invoke(MANUSCRITO_CORRECTO, hilo("f"))
    assert "__interrupt__" not in salida and "Revisión humana" not in salida["informe"]
    assert titulos(salida["informe"]) == ["Introduction", "Conclusions"] and len(salida["evaluaciones"]) == 2


def test_una_segunda_version_con_problemas_vuelve_a_pedir_decision(grafo):
    grafo.invoke(MANUSCRITO_CON_PROBLEMAS, hilo("g"))
    grafo.invoke(Command(resume={"aprobado": True}), hilo("g"))
    salida = grafo.invoke(MANUSCRITO_CON_PROBLEMAS, hilo("g"))
    assert "__interrupt__" in salida and sigue_en_pausa(grafo, hilo("g"))
    assert salida["decision_humana"] is None and len(salida["evaluaciones"]) == 3


def test_tras_un_fallo_en_paralelo_solo_se_repite_la_seccion_que_fallo():
    llamadas = Counter()
    # La barrera obliga a que las tres ramas estén a la vez en marcha, y el evento a que las
    # otras dos terminen después del fallo: el orden no depende de cómo caigan los hilos.
    a_la_vez = threading.Barrier(3, timeout=5)
    ha_fallado = threading.Event()

    class FallaUnaVez(EvaluadorReglas):
        def evaluar(self, titulo, seccion, texto):
            llamadas[seccion] += 1
            if llamadas[seccion] == 1:
                a_la_vez.wait()
                if seccion == "Results":
                    ha_fallado.set()
                    raise RuntimeError("429 simulado")
                assert ha_fallado.wait(timeout=5)
                time.sleep(0.05)
            return super().evaluar(titulo, seccion, texto)

    grafo = construir_grafo(FallaUnaVez())
    with pytest.raises(RuntimeError, match="429"):
        grafo.invoke(MANUSCRITO_CON_PROBLEMAS, hilo("h"))
    salida = grafo.invoke(None, hilo("h"))  # None: sigue por donde iba
    assert llamadas == {"Introduction": 1, "Methodology": 1, "Results": 2}
    assert [e.seccion for e in salida["evaluaciones"]] == ["Introduction", "Methodology", "Results"]


@pytest.mark.parametrize("secciones", [{"secciones": {}}, {}])
def test_un_manuscrito_sin_secciones_es_un_error(grafo, secciones):
    with pytest.raises(ValueError, match="secciones"):
        grafo.invoke({"titulo": "Vacío", **secciones}, hilo("i"))


def test_una_version_vacia_en_un_hilo_ya_usado_es_un_error(grafo):
    grafo.invoke(MANUSCRITO_CORRECTO, hilo("o"))
    with pytest.raises(ValueError, match="secciones"):
        grafo.invoke({"titulo": "Vacío", "secciones": {}}, hilo("o"))


def test_el_checkpointer_por_defecto_solo_reconstruye_las_clases_declaradas(grafo):
    criterio = Criterio(nivel="YES", justificacion="-")
    propios = [criterio, EvaluadorReglas().evaluar("t", "s", LARGO), DecisionHumana(aprobado=True)]
    serde = grafo.checkpointer.serde
    assert [serde.loads_typed(serde.dumps_typed(p)) for p in propios] == propios
    # Sin lista de permitidos, LangGraph reconstruiría también esta, con un aviso.
    assert not isinstance(serde.loads_typed(serde.dumps_typed(Ajena())), Ajena)


def test_el_grafo_tiene_nombre_y_acepta_otro_checkpointer():
    propio = InMemorySaver()
    grafo = construir_grafo(EvaluadorReglas(), checkpointer=propio)
    assert grafo.name == "pre_revision" and grafo.checkpointer is propio
