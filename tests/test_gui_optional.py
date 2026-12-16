import os

import ezdxf
import pytest

import gui


def test_gui_module_exposes_interface():
    assert hasattr(gui, "launch_gui")
    assert hasattr(gui, "OperatorGUI")
    assert hasattr(gui, "ORIGIN_LABELS")
    assert gui.ORIGIN_LABELS["bottom-left"].startswith("Левый нижний угол")


@pytest.mark.skipif(
    os.environ.get("DFX2GCODE_GUI_TEST") != "1",
    reason="Реальный запуск окна tkinter требует графической сессии (DFX2GCODE_GUI_TEST=1)",
)
def test_gui_window_generates_tap(tmp_path):
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    doc.layers.add("DRILL")
    doc.layers.add("HOLE")
    doc.layers.add("OUTER")
    msp.add_point((10, 10), dxfattribs={"layer": "DRILL"})
    msp.add_circle((50, 50), 10, dxfattribs={"layer": "HOLE"})
    msp.add_lwpolyline([(0, 0), (100, 0), (100, 100), (0, 100)], close=True, dxfattribs={"layer": "OUTER"})
    dxf = tmp_path / "gui_demo.dxf"
    doc.saveas(dxf)

    if not gui.TK_AVAILABLE:
        pytest.skip("tkinter недоступен")
    try:
        app = gui.OperatorGUI()
    except Exception as exc:  # pragma: no cover
        pytest.skip(f"Нет графической сессии: {exc}")
    try:
        app.withdraw()
        app.load_dxf(dxf)
        app.update_idletasks()
        rows = {r["name"]: r["var"].get() for r in app.layer_rows}
        assert rows["DRILL"] == "Кернение"
        assert rows["HOLE"] == "Внутрь"
        assert rows["OUTER"] == "Наружу"
        app.thickness_var.set("3")
        app.origin_var.set("bottom-left")
        app.output_dir_var.set(str(tmp_path))
        app.generate()
        app.update_idletasks()
        assert "Готово" in app.status_var.get()
        assert (tmp_path / "gui_demo_3мм.tap").exists()
    finally:
        app.destroy()


@pytest.mark.skipif(
    os.environ.get("DFX2GCODE_GUI_TEST") != "1",
    reason="Реальный запуск окна tkinter требует графической сессии (DFX2GCODE_GUI_TEST=1)",
)
def test_gui_single_layer_not_autoselected(tmp_path):
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    doc.layers.add("OUTER")
    msp.add_lwpolyline([(0, 0), (30, 0), (30, 20), (0, 20)], close=True, dxfattribs={"layer": "OUTER"})
    dxf = tmp_path / "single.dxf"
    doc.saveas(dxf)

    if not gui.TK_AVAILABLE:
        pytest.skip("tkinter недоступен")
    try:
        app = gui.OperatorGUI()
    except Exception as exc:  # pragma: no cover
        pytest.skip(f"Нет графической сессии: {exc}")
    try:
        app.withdraw()
        app.load_dxf(dxf)
        app.update_idletasks()
        active_rows = [r for r in app.layer_rows if r["count"] > 0]
        assert len(active_rows) == 1
        # Для единственного активного слоя роль не подставляется автоматически
        assert active_rows[0]["var"].get() == "Не резать"
    finally:
        app.destroy()
