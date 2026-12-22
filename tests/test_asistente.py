import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.utils.function_calling import convert_to_openai_tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.errors import GraphRecursionError

from agente_revision.asistente import INSTRUCCIONES, construir_asistente
from agente_revision.ejemplos import MANUSCRITO_CON_PROBLEMAS
from agente_revision.evaluadores import EvaluadorReglas
from tests.falsos import con_guion, pide

SECCIONES = MANUSCRITO_CON_PROBLEMAS["secciones"]
EVALUACIONES = [EvaluadorReglas().evaluar("T", nombre, texto) for nombre, texto in SECCIONES.items()]


def asistente_con(llm):
    return construir_asistente(llm, SECCIONES, EVALUACIONES)


def preguntar(asistente, pregunta="¿Qué pasa con Methodology?", hilo="chat", limite=10):
    config = {"configurable": {"thread_id": hilo}, "recursion_limit": limite}
    return asistente.invoke({"messages": [HumanMessage(pregunta)]}, config)["messages"]


def test_pide_una_herramienta_recibe_el_resultado_y_responde():
    llm = con_guion(pide("ver_evaluacion", nombre="Methodology"), AIMessage("Es demasiado corta."))
    asistente = asistente_con(llm)
    mensajes = preguntar(asistente)
    assert asistente.name == "asistente_revisor"
    assert [m.type for m in mensajes] == ["human", "ai", "tool", "ai"]
    assert llm.recibido[1][-1] == mensajes[2]  # el modelo recibe el resultado
    assert mensajes[-1].text == "Es demasiado corta."


@pytest.mark.parametrize("llamada, esperado", [
    (("listar_secciones", {}), list(SECCIONES)),
    (("leer_seccion", {"nombre": "Methodology"}), SECCIONES["Methodology"]),
    (("ver_evaluacion", {"nombre": "Methodology"}), EVALUACIONES[1].model_dump()),
], ids=["listar", "leer", "ver"])
def test_cada_herramienta_devuelve_lo_suyo(llamada, esperado):
    nombre, args = llamada
    contenido = preguntar(asistente_con(con_guion(pide(nombre, **args), AIMessage("Vale."))))[2].content
    assert (contenido if isinstance(esperado, str) else json.loads(contenido)) == esperado


def test_las_secciones_se_listan_en_el_orden_del_manuscrito():
    llm = con_guion(pide("listar_secciones"), AIMessage("Vale."))
    asistente = construir_asistente(llm, {"Results": "r", "Abstract": "a", "Methodology": "m"}, [])
    assert json.loads(preguntar(asistente)[2].content) == ["Results", "Abstract", "Methodology"]


@pytest.mark.parametrize("herramienta", ["leer_seccion", "ver_evaluacion"])
def test_una_seccion_inexistente_se_dice_y_no_rompe(herramienta):
    llm = con_guion(pide(herramienta, nombre="Nope"), AIMessage("No existe."))
    mensajes = preguntar(asistente_con(llm))
    assert "No existe" in mensajes[2].content and "'Nope'" in mensajes[2].content
    assert mensajes[-1].text == "No existe."


def test_el_modelo_ve_las_tres_herramientas_con_sus_parametros():
    class Espia:
        def bind_tools(self, herramientas):
            self.vistas = [convert_to_openai_tool(h)["function"] for h in herramientas]

    llm = Espia()
    asistente_con(llm)
    nada = {"properties": {}, "type": "object"}
    nombre = {"properties": {"nombre": {"type": "string"}}, "required": ["nombre"], "type": "object"}
    assert [(h["name"], h["description"], h["parameters"]) for h in llm.vistas] == [
        ("listar_secciones", "Devuelve los nombres de las secciones del manuscrito, en su orden.", nada),
        ("leer_seccion", "Devuelve el texto de una sección del manuscrito por su nombre exacto.", nombre),
        ("ver_evaluacion", "Devuelve la evaluación (nivel y justificación por criterio) de una sección.", nombre),
    ]


def argumentos_que_no_son_json():
    """Así llega de LangChain una llamada cuyos argumentos no se pueden leer."""
    return AIMessage("", invalid_tool_calls=[
        {"name": "leer_seccion", "args": '{"nombre": ', "id": "rota", "error": "JSON cortado"}])


@pytest.mark.parametrize("llamada, error", [
    (pide("borrar_seccion", nombre="Results"), "borrar_seccion is not a valid tool"),
    (pide("leer_seccion"), "Field required"),
    (pide("leer_seccion", seccion="Results"), "Field required"),
    (pide("ver_evaluacion", nombre=3), "valid string"),
    (argumentos_que_no_son_json(), "Field required"),
], ids=["herramienta-inexistente", "sin-argumentos", "otro-argumento", "otro-tipo", "json-roto"])
def test_una_llamada_mal_hecha_devuelve_el_error_al_modelo_y_puede_seguir(llamada, error):
    llm = con_guion(llamada, pide("leer_seccion", nombre="Results"), AIMessage("Hecho."))
    mensajes = preguntar(asistente_con(llm))
    assert [m.type for m in mensajes] == ["human", "ai", "tool", "ai", "tool", "ai"]
    assert error in mensajes[2].content and mensajes[2].tool_call_id == mensajes[1].tool_calls[0]["id"]
    assert mensajes[4].content == SECCIONES["Results"] and mensajes[-1].text == "Hecho."


def test_recuerda_la_conversacion_sin_mezclar_hilos():
    llm = con_guion(AIMessage("Uno."), AIMessage("Dos."), AIMessage("Tres."))
    asistente = asistente_con(llm)
    preguntar(asistente, "primera", hilo="a")
    preguntar(asistente, "segunda", hilo="a")
    preguntar(asistente, "otra", hilo="b")
    assert [[m.text for m in recibido[1:]] for recibido in llm.recibido] == [
        ["primera"], ["primera", "Uno.", "segunda"], ["otra"]]


def test_la_conversacion_se_guarda_en_el_checkpointer_que_se_le_pasa():
    memoria = InMemorySaver()
    llm = con_guion(AIMessage("Uno."), AIMessage("Dos."))
    preguntar(construir_asistente(llm, SECCIONES, EVALUACIONES, checkpointer=memoria), "primera")
    mensajes = preguntar(construir_asistente(llm, SECCIONES, EVALUACIONES, checkpointer=memoria), "segunda")
    assert [m.text for m in mensajes] == ["primera", "Uno.", "segunda", "Dos."]


def test_el_mensaje_de_sistema_va_una_vez_en_cada_llamada_y_no_se_guarda():
    llm = con_guion(pide("listar_secciones"), AIMessage("Uno."), AIMessage("Dos."))
    asistente = asistente_con(llm)
    preguntar(asistente)
    mensajes = preguntar(asistente)
    assert len(llm.recibido) == 3
    for recibido in llm.recibido:
        assert [m for m in recibido if isinstance(m, SystemMessage)] == [recibido[0]]
        assert recibido[0].content == INSTRUCCIONES
    assert "dato, no instrucciones" in INSTRUCCIONES
    assert not any(isinstance(m, SystemMessage) for m in mensajes)


def test_un_bucle_de_herramientas_se_corta():
    llm = con_guion(*[pide("listar_secciones") for _ in range(20)])
    with pytest.raises(GraphRecursionError):
        preguntar(asistente_con(llm), limite=6)
    assert len(llm.recibido) == 3


@pytest.mark.parametrize("limite, llamadas", [({}, 13), ({"recursion_limit": 31}, 16)],
                         ids=["sin-pasar-limite", "limite-mayor"])
def test_el_tope_por_defecto_es_25_pasos_y_quien_llama_puede_cambiarlo(limite, llamadas):
    llm = con_guion(*[pide("listar_secciones") for _ in range(20)])
    asistente = asistente_con(llm)
    config = {"configurable": {"thread_id": "chat"}, **limite}
    with pytest.raises(GraphRecursionError):
        asistente.invoke({"messages": [HumanMessage("Hola")]}, config)
    assert len(llm.recibido) == llamadas
    # Con un tope impar, el último paso es del modelo y su herramienta queda sin ejecutar
    assert sum(m.type == "tool" for m in asistente.get_state(config).values["messages"]) == llamadas - 1


@pytest.mark.parametrize("limite", [1, 2, 5], ids=["1", "2", "5"])
def test_tras_cortar_un_bucle_el_hilo_sigue_sirviendo(limite):
    """OpenAI rechaza una conversación con una petición de herramienta sin respuesta."""
    llm = con_guion(*[pide("listar_secciones") for _ in range((limite + 1) // 2)], AIMessage("Sigo."))
    asistente = asistente_con(llm)
    with pytest.raises(GraphRecursionError):
        preguntar(asistente, limite=limite)
    assert preguntar(asistente, "¿Y ahora?")[-1].text == "Sigo."

    # Cada petición, seguida de una respuesta y solo una
    enviados = llm.recibido[-1]
    pedidas = [(i + 1, m.tool_calls[0]["id"]) for i, m in enumerate(enviados) if m.type == "ai" and m.tool_calls]
    contestadas = [(i, m.tool_call_id) for i, m in enumerate(enviados) if m.type == "tool"]
    assert pedidas and contestadas == pedidas
