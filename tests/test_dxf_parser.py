import ezdxf
import pytest

import dxf_parser
from dxf_parser import DxfParseError


def _save(doc, tmp_path, name="test.dxf"):
    path = tmp_path / name
    doc.saveas(path)
    return path


def test_layer_inventory_and_basic_extraction(tmp_path, config):
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    doc.layers.add("DRILL")
    doc.layers.add("HOLE")
    doc.layers.add("OUTER")
    msp.add_point((10, 10), dxfattribs={"layer": "DRILL"})
    msp.add_point((20, 10), dxfattribs={"layer": "DRILL"})
    msp.add_point((30, 10), dxfattribs={"layer": "DRILL"})
    msp.add_circle((40, 10), 1.0, dxfattribs={"layer": "DRILL"})
    msp.add_circle((50, 50), 10.0, dxfattribs={"layer": "HOLE"})
    msp.add_lwpolyline([(0, 0), (100, 0), (100, 100), (0, 100)], close=True, dxfattribs={"layer": "OUTER"})
    path = _save(doc, tmp_path)

    parsed = dxf_parser.load_dxf(path, config)
    counts = {layer.name: layer.entity_count for layer in parsed.layers}
    assert counts["DRILL"] == 4
    assert counts["HOLE"] == 1
    assert counts["OUTER"] == 1

    d_pts, d_conts, d_warn = dxf_parser.interpret_layer(parsed.geometry["DRILL"], "drill", config)
    assert len(d_pts) == 4
    assert any(abs(p.x - 40) < 1e-6 and abs(p.y - 10) < 1e-6 for p in d_pts)
    assert d_conts == []

    i_pts, i_conts, _ = dxf_parser.interpret_layer(parsed.geometry["HOLE"], "inner", config)
    assert i_pts == []
    assert len(i_conts) == 1
    assert i_conts[0].kind == "circle"
    assert i_conts[0].circle == pytest.approx((50.0, 50.0, 10.0))

    o_pts, o_conts, o_warn = dxf_parser.interpret_layer(parsed.geometry["OUTER"], "outer", config)
    assert len(o_conts) == 1
    assert o_conts[0].kind == "polyline"
    bbox = o_conts[0].bbox()
    assert bbox == pytest.approx((0.0, 0.0, 100.0, 100.0))
    assert o_warn == []


def test_single_lines_chain_into_closed_contour_and_open_warning(tmp_path, config):
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    doc.layers.add("OUTER")
    # квадрат из 4 отдельных линий
    corners = [(0, 0), (10, 0), (10, 10), (0, 10)]
    for i in range(4):
        a = corners[i]
        b = corners[(i + 1) % 4]
        msp.add_line(a, b, dxfattribs={"layer": "OUTER"})
    # незамкнутая цепочка из двух линий
    msp.add_line((50, 0), (60, 0), dxfattribs={"layer": "OUTER"})
    msp.add_line((60, 0), (60, 10), dxfattribs={"layer": "OUTER"})
    path = _save(doc, tmp_path)

    parsed = dxf_parser.load_dxf(path, config)
    pts, conts, warns = dxf_parser.interpret_layer(parsed.geometry["OUTER"], "outer", config)
    assert len(conts) == 1
    assert conts[0].bbox() == pytest.approx((0.0, 0.0, 10.0, 10.0))
    assert any("незамкнутый контур" in w for w in warns)


def test_cross_marker_and_point_dedupe(tmp_path, config):
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    doc.layers.add("MARK")
    msp.add_line((100, 40), (100, 50), dxfattribs={"layer": "MARK"})
    msp.add_line((95, 45), (105, 45), dxfattribs={"layer": "MARK"})
    path = _save(doc, tmp_path)

    parsed = dxf_parser.load_dxf(path, config)
    pts, _, _ = dxf_parser.interpret_layer(parsed.geometry["MARK"], "drill", config)
    assert len(pts) == 1
    assert (pts[0].x, pts[0].y) == pytest.approx((100.0, 45.0))

    # две близкие точки на слое кернения схлопываются
    doc2 = ezdxf.new("R2010")
    msp2 = doc2.modelspace()
    doc2.layers.add("DRILL")
    msp2.add_point((0, 0), dxfattribs={"layer": "DRILL"})
    msp2.add_point((0.1, 0), dxfattribs={"layer": "DRILL"})
    msp2.add_point((50, 50), dxfattribs={"layer": "DRILL"})
    parsed2 = dxf_parser.load_dxf(_save(doc2, tmp_path, "dup.dxf"), config)
    pts2, _, _ = dxf_parser.interpret_layer(parsed2.geometry["DRILL"], "drill", config)
    assert len(pts2) == 2


def test_drill_layer_closed_shapes_become_centers(tmp_path, config):
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    doc.layers.add("DRILL")
    msp.add_circle((10, 20), 0.5, dxfattribs={"layer": "DRILL"})
    # квадрат-маркер, центр (30, 40)
    msp.add_lwpolyline([(28, 38), (32, 38), (32, 42), (28, 42)], close=True, dxfattribs={"layer": "DRILL"})
    parsed = dxf_parser.load_dxf(_save(doc, tmp_path), config)
    pts, _, _ = dxf_parser.interpret_layer(parsed.geometry["DRILL"], "drill", config)
    coords = sorted((round(p.x, 6), round(p.y, 6)) for p in pts)
    assert coords == [(10.0, 20.0), (30.0, 40.0)]


def test_unsupported_entity_warning(tmp_path, config):
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    doc.layers.add("OUTER")
    msp.add_lwpolyline([(0, 0), (10, 0), (10, 10), (0, 10)], close=True, dxfattribs={"layer": "OUTER"})
    msp.add_text("надпись", dxfattribs={"layer": "OUTER", "insert": (1, 1), "height": 1})
    parsed = dxf_parser.load_dxf(_save(doc, tmp_path), config)
    pts, conts, warns = dxf_parser.interpret_layer(parsed.geometry["OUTER"], "outer", config)
    assert len(conts) == 1
    assert any("неподдерживаемые" in w and "TEXT" in w for w in warns)


def test_empty_active_layer_warning(tmp_path, config):
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    doc.layers.add("PUSTO")
    msp.add_lwpolyline([(0, 0), (10, 0), (10, 10), (0, 10)], close=True, dxfattribs={"layer": "OUTER"})
    parsed = dxf_parser.load_dxf(_save(doc, tmp_path), config)
    _, _, warns = dxf_parser.interpret_layer(parsed.geometry["PUSTO"], "inner", config)
    assert any("пуст" in w for w in warns)


def test_open_polyline_on_cut_layer_skipped_with_warning(tmp_path, config):
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    doc.layers.add("OUTER")
    msp.add_lwpolyline([(0, 0), (20, 0), (20, 10)], close=False, dxfattribs={"layer": "OUTER"})
    msp.add_lwpolyline([(100, 100), (120, 100), (120, 120), (100, 120)], close=True, dxfattribs={"layer": "OUTER"})
    parsed = dxf_parser.load_dxf(_save(doc, tmp_path), config)
    _, conts, warns = dxf_parser.interpret_layer(parsed.geometry["OUTER"], "outer", config)
    assert len(conts) == 1
    assert any("незамкнутый контур" in w and "LWPOLYLINE" in w for w in warns)


def test_ellipse_and_bulge_polyline_geometry(tmp_path, config):
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    doc.layers.add("OUTER")
    msp.add_ellipse((0, 0), major_axis=(10, 0), ratio=0.5, dxfattribs={"layer": "OUTER"})
    # прямоугольник со скруглением (bulge = 1 на одном ребре)
    msp.add_lwpolyline(
        [(50, 0, 0.5), (60, 0, 0), (60, 10, 0), (50, 10, 0)],
        format="xyb",
        close=True,
        dxfattribs={"layer": "OUTER"},
    )
    parsed = dxf_parser.load_dxf(_save(doc, tmp_path), config)
    _, conts, _ = dxf_parser.interpret_layer(parsed.geometry["OUTER"], "outer", config)
    assert len(conts) == 2
    ellipses = [c for c in conts if c.bbox()[0] < 0]
    assert len(ellipses) == 1
    assert ellipses[0].bbox() == pytest.approx((-10.0, -5.0, 10.0, 5.0), abs=0.02)
    assert len(ellipses[0].points) > 20  # не упрощено в круг/полигон
    rounded = [c for c in conts if c.bbox()[0] > 40][0]
    assert len(rounded.points) > 10


def test_arc_flattening_keeps_exact_bounds(tmp_path, config):
    """Дуги сохраняются как дуги: точные габариты без приближения ломаной."""
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    doc.layers.add("OUTER")
    msp.add_arc((0, -250), 450, 188.3051095280506, 0, dxfattribs={"layer": "OUTER"})
    msp.add_arc((0, 0), 450, 0, 171.6948904719498, dxfattribs={"layer": "OUTER"})
    msp.add_line((450, -250), (450, 0), dxfattribs={"layer": "OUTER"})
    msp.add_line(
        (-445.2808102759428, 65), (-445.2808102759428, -315), dxfattribs={"layer": "OUTER"}
    )
    path = _save(doc, tmp_path)

    parsed = dxf_parser.load_dxf(path, config)
    _, conts, warns = dxf_parser.interpret_layer(parsed.geometry["OUTER"], "outer", config)
    assert len(conts) == 1
    assert warns == []
    bbox = conts[0].bbox()
    # Точные габариты дуг: X [-445.2808, 450], Y [-700, 450].
    assert bbox == pytest.approx((-445.2808102759428, -700.0, 450.0, 450.0), abs=1e-3)

    # Контур собран из двух дуговых и двух прямых сегментов — без разбиения в ломаную
    import path_model as pm

    loop = conts[0].loop
    assert loop is not None
    kinds = [segment.kind for segment in loop.segments]
    assert kinds.count("arc") == 2
    assert kinds.count("line") == 2
    arcs = [s for s in loop.segments if isinstance(s, pm.Arc)]
    assert all(abs(a.radius - 450.0) < 1e-9 for a in arcs)


def test_insert_block_expansion_and_drill_point(tmp_path, config):
    doc = ezdxf.new("R2010")
    block = doc.blocks.new(name="CIRCLE_PART")
    block.add_circle((0, 0), 10, dxfattribs={"layer": "0"})
    msp = doc.modelspace()
    msp.add_blockref("CIRCLE_PART", (50, 60), dxfattribs={"layer": "OUTER"})
    msp.add_blockref("CIRCLE_PART", (20, 20), dxfattribs={"layer": "DRILL"})
    parsed = dxf_parser.load_dxf(_save(doc, tmp_path), config)

    _, conts, _ = dxf_parser.interpret_layer(parsed.geometry["OUTER"], "outer", config)
    circles = [c for c in conts if c.kind == "circle"]
    assert len(circles) == 1
    assert circles[0].circle == pytest.approx((50.0, 60.0, 10.0))

    pts, _, _ = dxf_parser.interpret_layer(parsed.geometry["DRILL"], "drill", config)
    assert len(pts) == 1
    assert (pts[0].x, pts[0].y) == pytest.approx((20.0, 20.0))


def test_load_missing_or_bad_file(tmp_path, config):
    with pytest.raises(DxfParseError):
        dxf_parser.load_dxf(tmp_path / "nope.dxf", config)
    bad = tmp_path / "bad.dxf"
    bad.write_text("это не DXF", encoding="utf-8")
    with pytest.raises(DxfParseError):
        dxf_parser.load_dxf(bad, config)
    txt = tmp_path / "file.txt"
    txt.write_text("x", encoding="utf-8")
    with pytest.raises(DxfParseError):
        dxf_parser.load_dxf(txt, config)


def test_role_none_returns_nothing_and_no_empty_warning(tmp_path, config):
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    doc.layers.add("EMPTY")
    msp.add_lwpolyline([(0, 0), (10, 0), (10, 10), (0, 10)], close=True, dxfattribs={"layer": "OUTER"})
    parsed = dxf_parser.load_dxf(_save(doc, tmp_path), config)
    pts, conts, warns = dxf_parser.interpret_layer(parsed.geometry["EMPTY"], "none", config)
    assert pts == [] and conts == []
    assert not any("пуст" in w for w in warns)
