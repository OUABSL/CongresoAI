import runpy
from pathlib import Path

DEMO = Path(__file__).parents[1] / "demo.py"


def test_la_demo_ensena_la_pausa_y_termina_en_el_informe(capsys):
    runpy.run_path(str(DEMO), run_name="__main__")
    salida = capsys.readouterr().out
    pausa, informe = salida.split("# Pre-revisión: ")
    assert "PAUSA para revisión humana" in pausa and "'Methodology', 'Results'" in pausa
    assert "Revisión humana: aprobado. Pedir más detalle en Methodology." in informe
