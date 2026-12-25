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


@pytest.mark.skipif(
    os.environ.get("DFX2GCODE_GUI_TEST") != "1",
    reason="Реальный запуск окна tkinter требует графической сессии (DFX2GCODE_GUI_TEST=1)",
)
def test_gui_preview_and_lead_editing(tmp_path):
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    doc.layers.add("HOLE")
    doc.layers.add("OUTER")
    msp.add_circle((50, 50), 10, dxfattribs={"layer": "HOLE"})
    msp.add_lwpolyline(
        [(0, 0), (100, 0), (100, 80), (0, 80)],
        close=True,
        dxfattribs={"layer": "OUTER"},
    )
    dxf = tmp_path / "preview.dxf"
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
        app.deiconify()
        app.update()
        assert app.plan is not None
        assert app.preview_scene is not None
        assert len(app.preview_scene.markers) == 2
        assert app.preview.find_all()  # холст действительно что-то нарисовал
        assert "Контуров: 2" in app.preview_hint_var.get()

        key = app.plan.all_toolpaths()[0].key
        before = app.plan.code
        old_start = app.plan.all_toolpaths()[0].start
        updated = app.move_lead_to_fraction(key, 0.37)
        assert updated is not None
        assert app.selected_toolpath_key == key
        assert app.lead_overrides == {key: pytest.approx(0.37)}
        assert app.plan.code != before
        assert app.plan.all_toolpaths()[0].start != old_start
        assert "врезок изменено: 1" in app.preview_hint_var.get()
        assert app.preview.find_all()

        app.reset_leads()
        assert app.lead_overrides == {}
        assert app.plan.all_toolpaths()[0].start == old_start
        assert app.plan.code == before
    finally:
        app.destroy()


def test_initial_window_metrics_scale_with_windows_dpi():
    # 100%: базовый размер как раньше
    assert gui.initial_window_metrics() == (1320, 880, 1060, 700)
    # 200% (например, 2560x1440 при масштабе Windows 200%): окно растёт,
    # но остаётся в пределах экрана, а minsize не больше самой ширины/высоты
    assert gui.initial_window_metrics(2.0, 2560, 1440) == (2520, 1340, 2120, 1340)
    # Маленький экран: размеры обрезаются по экрану
    width, height, min_width, min_height = gui.initial_window_metrics(1.5, 1366, 768)
    assert width <= 1366 and height <= 768
    assert min_width <= width and min_height <= height
