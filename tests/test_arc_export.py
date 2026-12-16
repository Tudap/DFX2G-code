"""Экспорт траекторий: истинные дуги G02/G03, один проход по окружности,
направление обхода как в эталонном посте SheetCam (``Mach3 plasma no Z``).

Геометрия теста повторяет реальную деталь: наружный контур из двух дуг R450 и
двух прямых (слой ``OUTER``) и два отверстия R13.5 (слой ``HOLE``).
"""

import copy
import math

import ezdxf
import pytest

import converter
from tests.gcode_utils import (
    arcs,
    axis_value,
    motion_gcodes,
    parse_program,
    section,
    sweep_degrees,
)

#: Радиус дуг подвода/отвода из config.json (lead_in/lead_out length = 4).
LEAD_RADIUS = 4.0


def _oval_dxf(tmp_path, name="oval.dxf"):
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    doc.layers.add("OUTER")
    doc.layers.add("HOLE")
    # нижняя дуга R450 (188.3°..360°) и верхняя дуга R450 (0°..171.7°)
    msp.add_arc((0.0, -250.0), 450.0, 188.3051095280506, 0.0, dxfattribs={"layer": "OUTER"})
    msp.add_arc((0.0, 0.0), 450.0, 0.0, 171.6948904719498, dxfattribs={"layer": "OUTER"})
    msp.add_line((450.0, -250.0), (450.0, 0.0), dxfattribs={"layer": "OUTER"})
    msp.add_line((-445.2808102759428, 65.0), (-445.2808102759428, -315.0),
                 dxfattribs={"layer": "OUTER"})
    msp.add_circle((0.0, -600.0), 13.5, dxfattribs={"layer": "HOLE"})
    msp.add_circle((0.0, 350.0), 13.5, dxfattribs={"layer": "HOLE"})
    path = tmp_path / name
    doc.saveas(path)
    return path


def _convert(tmp_path, config, **kwargs):
    dxf = _oval_dxf(tmp_path)
    return converter.convert(
        dxf, 3,
        roles={"OUTER": "outer", "HOLE": "inner"},
        origin="bottom-left",
        output_dir=tmp_path / "out",
        config=config,
        **kwargs,
    )


def _no_lead_config(config):
    cfg = copy.deepcopy(config)
    for mode in cfg["thicknesses"].values():
        mode["lead_in"] = {"type": "none", "length": 0.0}
        mode["lead_out"] = {"type": "none", "length": 0.0}
    return cfg


def _blocks(result, keyword):
    return section(parse_program(result.code), keyword)


def _arc_bbox(arc):
    """Габарит дуги с учётом прохождения кардинальных углов."""
    cx, cy = arc.center
    radius = arc.radius_start
    start_angle = math.atan2(arc.start[1] - cy, arc.start[0] - cx)
    total = math.radians(sweep_degrees(arc))
    sign = 1.0 if arc.gcode == "G03" else -1.0
    points = [arc.start, arc.end]
    for index in range(4):
        angle = index * math.pi / 2.0
        delta = ((angle - start_angle) if sign > 0 else (start_angle - angle)) % (2.0 * math.pi)
        if delta <= total + 1e-9:
            points.append((cx + radius * math.cos(angle), cy + radius * math.sin(angle)))
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return (min(xs), min(ys), max(xs), max(ys))


def _leads(arc_list):
    return [a for a in arc_list if abs(a.radius_start - LEAD_RADIUS) < 1e-2]


def _contour_arcs(arc_list):
    return [a for a in arc_list if abs(a.radius_start - LEAD_RADIUS) >= 1e-2]


def test_arc_entities_are_exported_as_g03_not_polyline(tmp_path, config):
    res = _convert(tmp_path, config)
    outer = _blocks(res, "Смещение Снаружи")
    outer_arcs = arcs(outer)
    radii = sorted(round(a.radius_start, 2) for a in outer_arcs)

    # Дуги наружного контура: R450 + kerf/2 = 450.5 и скругления углов R0.5,
    # а также две дуги подвода/отвода расчётного радиуса 4.
    assert radii.count(450.5) == 2
    assert radii.count(0.5) == 2
    assert radii.count(LEAD_RADIUS) == 2

    # Ни одна дуга контура не разбита на отрезки: прямых участков мало.
    straight_blocks = [b for b in outer if "G01" in motion_gcodes(b)]
    assert len(straight_blocks) <= 4
    # И весь контур укладывается в небольшое число кадров (эталон SheetCam — 9).
    cutting_blocks = [
        b for b in outer if motion_gcodes(b) and "G00" not in motion_gcodes(b)
    ]
    assert len(cutting_blocks) <= 12


def test_arc_offset_keeps_centre_and_changes_radius(tmp_path, config):
    res = _convert(tmp_path, config)
    outer_arcs = arcs(_blocks(res, "Смещение Снаружи"))
    big = [a for a in _contour_arcs(outer_arcs) if a.radius_start > 100.0]
    assert len(big) == 2
    centres = sorted((round(a.center[0], 3), round(a.center[1], 3)) for a in big)
    # центры дуг исходного DXF, сдвинутые привязкой к левому нижнему углу
    assert centres == [(445.281, 450.0), (445.281, 700.0)]
    for arc in big:
        # допуск объясняется округлением I/J до 4 знаков в кадре УП
        assert arc.radius_start == pytest.approx(450.5, abs=1e-3)
        assert arc.radius_end == pytest.approx(450.5, abs=1e-3)


def test_outer_contour_is_ccw_and_leads_are_g02(tmp_path, config):
    res = _convert(tmp_path, config)
    outer_arcs = arcs(_blocks(res, "Смещение Снаружи"))
    contour = _contour_arcs(outer_arcs)
    leads = _leads(outer_arcs)
    # Наружу — против часовой стрелки
    assert contour and all(a.gcode == "G03" for a in contour)
    # заход и выход — дугой G02 со стороны отхода
    assert len(leads) == 2
    assert all(a.gcode == "G02" for a in leads)


def test_hole_is_cut_exactly_once_360(tmp_path, config):
    res = _convert(tmp_path, config)
    inner = _blocks(res, "Смещение Внутри")
    inner_arcs = arcs(inner)

    path_arcs = [a for a in inner_arcs if abs(a.radius_start - 13.0) < 1e-2]
    # Один блок на отверстие — без повторного второго круга
    assert len(path_arcs) == 2  # два отверстия в детали
    for arc in path_arcs:
        assert sweep_degrees(arc) == pytest.approx(360.0, abs=1e-6)
        assert arc.start == pytest.approx(arc.end, abs=1e-4)
        assert arc.radius_end == pytest.approx(13.0, abs=1e-3)

    # Суммарный путь по контурам отверстий — ровно 2 x 360°, не 720° на отверстие
    total = sum(sweep_degrees(a) for a in path_arcs)
    assert total == pytest.approx(720.0, abs=1e-6)


def test_hole_is_cut_clockwise_with_g02_leads(tmp_path, config):
    res = _convert(tmp_path, config)
    inner = _blocks(res, "Смещение Внутри")
    inner_arcs = arcs(inner)
    # Внутрь — по часовой стрелке, включая заход и выход
    assert inner_arcs
    assert all(a.gcode == "G02" for a in inner_arcs)
    # M05 стоит после каждого отверстия, до переезда к следующему
    texts = [b.text for b in inner]
    first_m05 = next(i for i, text in enumerate(texts) if text.startswith("M05"))
    assert any(text.startswith("G00") for text in texts[first_m05:])


def test_hole_kerf_offset_is_inward(tmp_path, config):
    res = _convert(tmp_path, config)
    inner_arcs = arcs(_blocks(res, "Смещение Внутри"))
    path_arcs = _contour_arcs(inner_arcs)
    # В DXF R13.5, путь реза внутри отверстия: R13.5 - kerf/2 = 13.0
    assert path_arcs
    for arc in path_arcs:
        assert arc.radius_start == pytest.approx(13.0, abs=1e-3)


def test_outer_extents_match_offset_geometry(tmp_path, config):
    res = _convert(tmp_path, _no_lead_config(config))
    outer = _blocks(res, "Смещение Снаружи")
    # Без подводов/отводов все перемещения лежат на смещённом контуре:
    # деталь 895.2808 x 1150 мм плюс kerf/2 = 0.5 мм с каждой стороны.
    xs, ys = [], []
    for arc in arcs(outer):
        x0, y0, x1, y1 = _arc_bbox(arc)
        xs.extend((x0, x1))
        ys.extend((y0, y1))
    for block in outer:
        if not motion_gcodes(block):
            continue
        x = axis_value(block.tokens, "X")
        y = axis_value(block.tokens, "Y")
        if x is not None:
            xs.append(x)
        if y is not None:
            ys.append(y)
    assert (min(xs), min(ys), max(xs), max(ys)) == pytest.approx(
        (-0.5, -0.5, 895.7808, 1150.5), abs=1e-3
    )


def test_bulge_polyline_is_kept_as_arc(tmp_path, config):
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    doc.layers.add("OUTER")
    # скругление по одному ребру (bulge=0.5) — должно остаться дугой
    msp.add_lwpolyline(
        [(50, 0, 0.5), (60, 0, 0), (60, 10, 0), (50, 10, 0)],
        format="xyb", close=True, dxfattribs={"layer": "OUTER"},
    )
    dxf = tmp_path / "bulge.dxf"
    doc.saveas(dxf)

    res = converter.convert(dxf, 3, roles={"OUTER": "outer"}, origin="dxf",
                            output_dir=tmp_path / "out", config=config)
    outer = _blocks(res, "Смещение Снаружи")
    outer_arcs = arcs(outer)
    # дуга скругления R6.25 + kerf/2 = 6.75 (центр сохранён), плюс скругления
    # прямых углов R0.5 и дуги подвода/отвода
    assert any(abs(a.radius_start - 6.75) < 1e-2 for a in outer_arcs)
    assert any(abs(a.radius_start - 0.5) < 1e-6 for a in outer_arcs)
    straight_blocks = [b for b in outer if "G01" in motion_gcodes(b)]
    assert len(straight_blocks) <= 5


def test_circle_arc_segments_option_still_works(tmp_path, config):
    cfg = copy.deepcopy(config)
    cfg["geometry"]["circle_arc_segments"] = 2
    res = _convert(tmp_path, cfg)
    inner_arcs = arcs(_blocks(res, "Смещение Внутри"))
    path_arcs = [a for a in inner_arcs if abs(a.radius_start - 13.0) < 1e-2]
    # при circle_arc_segments=2 окружность по-прежнему проходится один раз (2 x 180°)
    assert len(path_arcs) == 4
    for arc in path_arcs:
        assert sweep_degrees(arc) == pytest.approx(180.0, abs=1e-6)
    total = sum(sweep_degrees(a) for a in path_arcs)
    assert total == pytest.approx(720.0, abs=1e-6)