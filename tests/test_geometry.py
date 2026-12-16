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
    section_xy_extents,
)


def _make_dxf(tmp_path, name="detail.dxf"):
    """Прямоугольник (10,20)-(60,50), отверстие R5 в (35,35), точка (15,25)..."""
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    doc.layers.add("DRILL")
    doc.layers.add("HOLE")
    doc.layers.add("OUTER")
    msp.add_lwpolyline([(10, 20), (60, 20), (60, 50), (10, 50)], close=True, dxfattribs={"layer": "OUTER"})
    msp.add_circle((36, 36), 4.0, dxfattribs={"layer": "HOLE"})
    msp.add_point((15, 25), dxfattribs={"layer": "DRILL"})
    path = tmp_path / name
    doc.saveas(path)
    return path


def _drill_rapid_positions(blocks):
    result = []
    for b in blocks:
        if b.tokens and "G00" in motion_gcodes(b):
            x = axis_value(b.tokens, "X")
            y = axis_value(b.tokens, "Y")
            if x is not None and y is not None:
                result.append((x, y))
    return result


def _first_motion_blocks(blocks):
    result = []
    for b in blocks:
        if b.tokens and motion_gcodes(b):
            result.append(b)
    return result


def _circle_extents(arc):
    """Габарит полной окружности по параметрам дуги."""
    (cx, cy) = arc.center
    r = arc.radius_start
    return (cx - r, cy - r, cx + r, cy + r)


def _is_full_circle(arc, abs_tol=1e-4):
    return (
        abs(arc.start[0] - arc.end[0]) <= abs_tol
        and abs(arc.start[1] - arc.end[1]) <= abs_tol
    )


def test_origin_modes_bottom_left_center_dxf(tmp_path, no_kerf_no_lead_config):
    dxf = _make_dxf(tmp_path)
    roles = {"DRILL": "drill", "HOLE": "inner", "OUTER": "outer"}

    # Левый нижний угол (0,0)
    res_bl = converter.convert(dxf, 3, roles=roles, origin="bottom-left",
                               output_dir=tmp_path / "bl", config=no_kerf_no_lead_config)
    assert res_bl.origin_shift is not None
    assert res_bl.origin_shift.dx == pytest.approx(-10.0)
    assert res_bl.origin_shift.dy == pytest.approx(-20.0)
    blocks = parse_program(res_bl.code)
    drill_pos = _drill_rapid_positions(section(blocks, "Сверление"))
    assert drill_pos == [pytest.approx((5.0, 5.0), abs=1e-4)]
    outer_ext = section_xy_extents(section(blocks, "Смещение Снаружи"))
    assert outer_ext == pytest.approx((0.0, 0.0, 50.0, 30.0), abs=1e-4)

    # Центр детали (0,0)
    res_c = converter.convert(dxf, 3, roles=roles, origin="center",
                              output_dir=tmp_path / "c", config=no_kerf_no_lead_config)
    assert res_c.origin_shift.dx == pytest.approx(-35.0)
    assert res_c.origin_shift.dy == pytest.approx(-35.0)
    blocks_c = parse_program(res_c.code)
    drill_pos_c = _drill_rapid_positions(section(blocks_c, "Сверление"))
    assert drill_pos_c == [pytest.approx((-20.0, -10.0), abs=1e-4)]
    outer_ext_c = section_xy_extents(section(blocks_c, "Смещение Снаружи"))
    assert outer_ext_c == pytest.approx((-25.0, -15.0, 25.0, 15.0), abs=1e-4)

    # Как в DXF — без сдвига
    res_dxf = converter.convert(dxf, 3, roles=roles, origin="dxf",
                                output_dir=tmp_path / "dxf", config=no_kerf_no_lead_config)
    assert res_dxf.origin_shift.dx == pytest.approx(0.0)
    assert res_dxf.origin_shift.dy == pytest.approx(0.0)
    blocks_dxf = parse_program(res_dxf.code)
    drill_pos_dxf = _drill_rapid_positions(section(blocks_dxf, "Сверление"))
    assert drill_pos_dxf == [pytest.approx((15.0, 25.0), abs=1e-4)]
    outer_ext_dxf = section_xy_extents(section(blocks_dxf, "Смещение Снаружи"))
    assert outer_ext_dxf == pytest.approx((10.0, 20.0, 60.0, 50.0), abs=1e-4)


def test_user_offset_added_to_bottom_left(tmp_path, no_kerf_no_lead_config):
    dxf = _make_dxf(tmp_path)
    roles = {"DRILL": "drill", "HOLE": "inner", "OUTER": "outer"}
    res = converter.convert(
        dxf, 3, roles=roles, origin="bottom-left",
        offset_x=100.0, offset_y=-5.0,
        output_dir=tmp_path / "out", config=no_kerf_no_lead_config,
    )
    assert res.origin_shift.dx == pytest.approx(90.0)
    assert res.origin_shift.dy == pytest.approx(-25.0)
    blocks = parse_program(res.code)
    assert _drill_rapid_positions(section(blocks, "Сверление")) == [
        pytest.approx((105.0, 0.0), abs=1e-4)
    ]


def test_kerf_offset_inner_and_outer(tmp_path, no_lead_config):
    dxf = _make_dxf(tmp_path)
    roles = {"DRILL": "drill", "HOLE": "inner", "OUTER": "outer"}
    res = converter.convert(dxf, 3, roles=roles, origin="dxf",
                            output_dir=tmp_path / "out", config=no_lead_config)
    blocks = parse_program(res.code)

    # Наружу: +kerf/2 = +0.5 мм с закруглёнными углами
    outer_ext = section_xy_extents(section(blocks, "Смещение Снаружи"))
    assert outer_ext == pytest.approx((9.5, 19.5, 60.5, 50.5), abs=1e-3)

    # Внутрь: отверстие R4 уменьшается до R3.5 (путь реза внутри отверстия)
    inner_section = section(blocks, "Смещение Внутри")
    inner_arcs = arcs(inner_section)
    # Отверстие обходится ровно один раз: один блок на 360°
    assert len(inner_arcs) == 1
    inner_arc = inner_arcs[0]
    assert inner_arc.radius_start == pytest.approx(3.5, abs=1e-3)
    assert inner_arc.radius_end == pytest.approx(3.5, abs=1e-3)
    assert inner_arc.center == pytest.approx((36.0, 36.0), abs=1e-3)
    assert _is_full_circle(inner_arc)  # без повторного второго круга
    # Внутрь режется по часовой стрелке — как в эталонном посте SheetCam
    assert inner_arc.gcode == "G02"
    inner_ext = _circle_extents(inner_arc)
    assert inner_ext == pytest.approx((32.5, 32.5, 39.5, 39.5), abs=1e-2)


def test_kerf_zero_keeps_exact_original_coordinates(tmp_path, no_kerf_no_lead_config):
    dxf = _make_dxf(tmp_path)
    roles = {"DRILL": "drill", "HOLE": "inner", "OUTER": "outer"}
    res = converter.convert(dxf, 3, roles=roles, origin="dxf",
                            output_dir=tmp_path / "out", config=no_kerf_no_lead_config)
    blocks = parse_program(res.code)
    inner_arcs = arcs(section(blocks, "Смещение Внутри"))
    assert len(inner_arcs) == 1
    assert inner_arcs[0].radius_start == pytest.approx(4.0, abs=1e-3)
    assert inner_arcs[0].radius_end == pytest.approx(4.0, abs=1e-3)
    assert inner_arcs[0].center == pytest.approx((36.0, 36.0), abs=1e-3)
    inner_ext = _circle_extents(inner_arcs[0])
    assert inner_ext == pytest.approx((32.0, 32.0, 40.0, 40.0), abs=1e-2)


def test_small_hole_lead_reduction_and_warning(tmp_path, config):
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    doc.layers.add("HOLE")
    doc.layers.add("OUTER")
    msp.add_lwpolyline([(0, 0), (200, 0), (200, 150), (0, 150)], close=True, dxfattribs={"layer": "OUTER"})
    msp.add_circle((50, 50), 3.0, dxfattribs={"layer": "HOLE"})
    dxf = tmp_path / "small_hole.dxf"
    doc.saveas(dxf)

    roles = {"HOLE": "inner", "OUTER": "outer"}
    res = converter.convert(dxf, 3, roles=roles, origin="bottom-left",
                            output_dir=tmp_path / "out", config=config)
    blocks = parse_program(res.code)
    inner_section = section(blocks, "Смещение Внутри")
    inner_arcs = arcs(inner_section)

    # Путь отверстия: радиус 3 - 0.5 = 2.5, один проход на 360°
    path_arcs = [a for a in inner_arcs if abs(a.radius_start - 2.5) < 1e-2]
    assert len(path_arcs) == 1
    for arc in path_arcs:
        assert arc.center == pytest.approx((50.0, 50.0), abs=1e-2)
        assert arc.radius_end == pytest.approx(2.5, abs=1e-2)
        assert _is_full_circle(arc)

    # Врезка/выход: 0.35 * 2.5 = 0.875 мм < 4 мм — уменьшены
    lead_arcs = [a for a in inner_arcs if a.radius_start < 1.2]
    assert len(lead_arcs) == 2
    for arc in lead_arcs:
        assert arc.radius_start == pytest.approx(0.875, abs=1e-2)
        assert arc.radius_end == pytest.approx(arc.radius_start, abs=1e-2)
        assert arc.radius_start == pytest.approx(arc.radius_end, abs=1e-4)

    assert any("уменьшен" in w and "HOLE" in w for w in res.warnings)
    assert any("вход" in w for w in res.warnings)
    assert any("выход" in w for w in res.warnings)

    # Точка поджига входа и точка окончания выхода не выходят за номинал отверстия R3
    motions = _first_motion_blocks(inner_section)
    rapid = motions[0]
    assert "G00" in motion_gcodes(rapid)
    lead_start = (axis_value(rapid.tokens, "X"), axis_value(rapid.tokens, "Y"))
    assert math.hypot(lead_start[0] - 50, lead_start[1] - 50) < 3.0
    last_arc = inner_arcs[-1]
    assert math.hypot(last_arc.end[0] - 50, last_arc.end[1] - 50) < 3.0
    # Все дуги должны быть геометрически согласованы
    for arc in inner_arcs:
        assert arc.radius_start == pytest.approx(arc.radius_end, abs=1e-3)


def test_too_small_hole_skipped_with_warning(tmp_path, config):
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    doc.layers.add("HOLE")
    doc.layers.add("OUTER")
    msp.add_lwpolyline([(0, 0), (100, 0), (100, 100), (0, 100)], close=True, dxfattribs={"layer": "OUTER"})
    msp.add_circle((50, 50), 0.4, dxfattribs={"layer": "HOLE"})  # меньше kerf/2=0.5
    dxf = tmp_path / "tiny.dxf"
    doc.saveas(dxf)

    res = converter.convert(dxf, 3, roles={"HOLE": "inner", "OUTER": "outer"},
                            output_dir=tmp_path / "out", config=config)
    assert res.stats["inner_contours"] == 0
    assert res.stats["outer_contours"] == 1
    assert any("меньше компенсации реза" in w for w in res.warnings)
    assert "Смещение Внутри" not in res.code


def test_very_small_hole_disables_leads(tmp_path, config):
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    doc.layers.add("HOLE")
    doc.layers.add("OUTER")
    msp.add_lwpolyline([(0, 0), (100, 0), (100, 100), (0, 100)], close=True, dxfattribs={"layer": "OUTER"})
    msp.add_circle((50, 50), 0.8, dxfattribs={"layer": "HOLE"})  # путь R=0.3, max lead 0.105 < 0.2
    dxf = tmp_path / "very_small.dxf"
    doc.saveas(dxf)

    res = converter.convert(dxf, 3, roles={"HOLE": "inner", "OUTER": "outer"},
                            output_dir=tmp_path / "out", config=config)
    inner_arcs = arcs(section(parse_program(res.code), "Смещение Внутри"))
    assert len(inner_arcs) == 1
    for arc in inner_arcs:
        assert arc.radius_start == pytest.approx(0.3, abs=1e-3)
        assert _is_full_circle(arc)
    assert any("отключён" in w for w in res.warnings)


def test_narrow_slot_disables_leads(tmp_path, config):
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    doc.layers.add("HOLE")
    doc.layers.add("OUTER")
    msp.add_lwpolyline([(0, 0), (100, 0), (100, 100), (0, 100)], close=True, dxfattribs={"layer": "OUTER"})
    # узкий паз 40x2 мм: после kerf/2 остаётся ширина 1 мм, безопасная врезка невозможна
    msp.add_lwpolyline([(30, 49), (70, 49), (70, 51), (30, 51)], close=True, dxfattribs={"layer": "HOLE"})
    dxf = tmp_path / "slot.dxf"
    doc.saveas(dxf)

    res = converter.convert(dxf, 3, roles={"HOLE": "inner", "OUTER": "outer"},
                            output_dir=tmp_path / "out", config=config)
    blocks = parse_program(res.code)
    inner = section(blocks, "Смещение Внутри")
    assert arcs(inner) == []
    assert any("отключён" in w and "HOLE" in w for w in res.warnings)
    # траектория паза: 39x1 мм (смещение 0.5 внутрь)
    x0, y0, x1, y1 = section_xy_extents(inner)
    assert (x1 - x0) == pytest.approx(39.0, abs=1e-2)
    assert (y1 - y0) == pytest.approx(1.0, abs=1e-2)


def test_tangent_leads_geometry(tmp_path, config):
    cfg = copy.deepcopy(config)
    for field in ("lead_in", "lead_out"):
        cfg["thicknesses"]["3"][field] = {"type": "tangent", "length": 4.0}

    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    doc.layers.add("HOLE")
    doc.layers.add("OUTER")
    msp.add_lwpolyline([(0, 0), (50, 0), (50, 30), (0, 30)], close=True, dxfattribs={"layer": "OUTER"})
    msp.add_circle((25, 15), 8.0, dxfattribs={"layer": "HOLE"})
    dxf = tmp_path / "tangent.dxf"
    doc.saveas(dxf)

    res = converter.convert(dxf, 3, roles={"HOLE": "inner", "OUTER": "outer"},
                            origin="bottom-left", output_dir=tmp_path / "out", config=cfg)
    blocks = parse_program(res.code)

    # Внутренний контур: прямой вход (G01) с подачей feed_inner
    inner = section(blocks, "Смещение Внутри")
    motions = _first_motion_blocks(inner)
    assert "G00" in motion_gcodes(motions[0])
    lead_in = motions[1]
    assert "G01" in motion_gcodes(lead_in)
    assert axis_value(lead_in.tokens, "F") == pytest.approx(1000.0)
    lead_start = (axis_value(motions[0].tokens, "X"), axis_value(motions[0].tokens, "Y"))
    lead_end = (axis_value(lead_in.tokens, "X"), axis_value(lead_in.tokens, "Y"))
    assert math.hypot(lead_start[0] - 25, lead_start[1] - 15) < 8.0
    # Конец входа совпадает со стартом траектории отверстия (R - kerf/2 = 7.5)
    assert lead_end == pytest.approx((32.5, 15.0), abs=1e-4)
    path_arcs = arcs(inner)
    assert len(path_arcs) == 1
    for arc in path_arcs:
        assert arc.radius_start == pytest.approx(7.5, abs=1e-2)
        assert _is_full_circle(arc)
    assert any("уменьшен" in w and "HOLE" in w for w in res.warnings)

    # Наружный контур: касательный вход в углу снаружи детали
    outer = section(blocks, "Смещение Снаружи")
    motions_o = _first_motion_blocks(outer)
    rapid_o = motions_o[0]
    assert "G00" in motion_gcodes(rapid_o)
    lead_o = motions_o[1]
    assert "G01" in motion_gcodes(lead_o)
    assert axis_value(lead_o.tokens, "F") == pytest.approx(1100.0)
    p_start = (axis_value(rapid_o.tokens, "X"), axis_value(rapid_o.tokens, "Y"))
    p_end = (axis_value(lead_o.tokens, "X"), axis_value(lead_o.tokens, "Y"))
    # Точка входа снаружи смещённого контура (-0.5..50.5, -0.5..30.5)
    assert any([
        p_start[0] > 50.6, p_start[0] < -0.6,
        p_start[1] > 30.6, p_start[1] < -0.6,
    ])
    # Конец входа лежит на смещённом контуре
    assert -0.51 <= p_end[0] <= 50.51
    assert -0.51 <= p_end[1] <= 30.51
    # Середина прямой входа тоже снаружи детали (не режет тело детали)
    mid_x = (p_start[0] + p_end[0]) / 2.0
    mid_y = (p_start[1] + p_end[1]) / 2.0
    assert (mid_x > 50.5 + 1e-3 or mid_x < -0.5 - 1e-3
            or mid_y > 30.5 + 1e-3 or mid_y < -0.5 - 1e-3)


def test_ellipse_not_simplified_to_circle(tmp_path, no_lead_config):
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    doc.layers.add("HOLE")
    doc.layers.add("OUTER")
    msp.add_lwpolyline([(0, 0), (200, 0), (200, 100), (0, 100)], close=True, dxfattribs={"layer": "OUTER"})
    msp.add_ellipse((100, 50), major_axis=(20, 0), ratio=0.4, dxfattribs={"layer": "HOLE"})
    dxf = tmp_path / "ellipse.dxf"
    doc.saveas(dxf)

    res = converter.convert(dxf, 3, roles={"HOLE": "inner", "OUTER": "outer"},
                            origin="bottom-left", output_dir=tmp_path / "out", config=no_lead_config)
    blocks = parse_program(res.code)
    inner = section(blocks, "Смещение Внутри")
    x0, y0, x1, y1 = section_xy_extents(inner)
    width = x1 - x0
    height = y1 - y0
    # Эллипс 40x16, смещение внутрь на 0.5 → примерно 39x15; это не окружность
    assert width == pytest.approx(39.0, abs=0.3)
    assert height == pytest.approx(15.0, abs=0.3)
    assert width / height > 2.4
    g01_count = sum(1 for b in inner if "G01" in motion_gcodes(b))
    assert g01_count > 20  # сохраняется кривая, а не круг из 2 дуг


def test_multiple_parts_on_outer_layer(tmp_path, config):
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    doc.layers.add("OUTER")
    doc.layers.add("HOLE")
    msp.add_lwpolyline([(0, 0), (50, 0), (50, 30), (0, 30)], close=True, dxfattribs={"layer": "OUTER"})
    msp.add_lwpolyline([(100, 0), (150, 0), (150, 30), (100, 30)], close=True, dxfattribs={"layer": "OUTER"})
    msp.add_circle((25, 15), 6, dxfattribs={"layer": "HOLE"})
    dxf = tmp_path / "parts.dxf"
    doc.saveas(dxf)

    res = converter.convert(dxf, 2, roles={"HOLE": "inner", "OUTER": "outer"},
                            origin="bottom-left", output_dir=tmp_path / "out", config=config)
    assert res.stats["inner_contours"] == 1
    assert res.stats["outer_contours"] == 2
    blocks = parse_program(res.code)
    outer = section(blocks, "Смещение Снаружи")
    assert sum(1 for b in outer if "M03" in b.tokens) == 2
    assert sum(1 for b in outer if b.tokens == ["M05"]) == 2


def test_origin_center_on_single_circle(tmp_path, no_kerf_no_lead_config):
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    doc.layers.add("OUTER")
    msp.add_circle((120, 80), 10, dxfattribs={"layer": "OUTER"})
    dxf = tmp_path / "circle.dxf"
    doc.saveas(dxf)

    res = converter.convert(dxf, 3, roles={"OUTER": "outer"}, origin="center",
                            output_dir=tmp_path / "out", config=no_kerf_no_lead_config)
    assert res.origin_shift.dx == pytest.approx(-120.0)
    assert res.origin_shift.dy == pytest.approx(-80.0)
    blocks = parse_program(res.code)
    outer_arcs = arcs(section(blocks, "Смещение Снаружи"))
    assert len(outer_arcs) == 1
    for arc in outer_arcs:
        assert arc.center == pytest.approx((0.0, 0.0), abs=1e-3)
        assert arc.radius_start == pytest.approx(10.0, abs=1e-3)
        assert arc.radius_end == pytest.approx(10.0, abs=1e-3)
        assert _is_full_circle(arc)
        # Наружу — против часовой стрелки
        assert arc.gcode == "G03"
