import ezdxf
import pytest

import converter
from converter import ConversionError
from tests.gcode_utils import (
    arcs,
    axis_value,
    code_without_comments,
    motion_gcodes,
    operations,
    parse_program,
    section,
    z_axis_tokens,
)


def _make_standard_dxf(tmp_path, name="detail.dxf", points=None):
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    doc.layers.add("DRILL")
    doc.layers.add("HOLE")
    doc.layers.add("OUTER")
    for p in points if points is not None else [(20, 20), (40, 20), (20, 40)]:
        msp.add_point(p, dxfattribs={"layer": "DRILL"})
    msp.add_circle((100, 80), 20.0, dxfattribs={"layer": "HOLE"})
    msp.add_circle((45, 80), 3.0, dxfattribs={"layer": "HOLE"})
    msp.add_lwpolyline([(0, 0), (200, 0), (200, 150), (0, 150)], close=True, dxfattribs={"layer": "OUTER"})
    path = tmp_path / name
    doc.saveas(path)
    return path


def _count_token(blocks, token):
    return sum(1 for b in blocks if token in b.tokens)


def test_auto_roles_and_standard_conversion(tmp_path, config):
    dxf = _make_standard_dxf(tmp_path)
    res = converter.convert(dxf, 3, output_dir=tmp_path, config=config)
    assert res.roles["DRILL"] == "drill"
    assert res.roles["HOLE"] == "inner"
    assert res.roles["OUTER"] == "outer"
    assert res.roles["0"] == "none"
    assert res.roles["Defpoints"] == "none"
    assert res.stats == {"drill_points": 3, "inner_contours": 2, "outer_contours": 1}

    out = tmp_path / "detail_3мм.tap"
    assert res.output_path == str(out)
    assert out.exists()
    assert out.read_bytes().decode("cp1251") == res.code


def test_no_z_axis_and_no_forbidden_commands(tmp_path, config):
    dxf = _make_standard_dxf(tmp_path)
    res = converter.convert(dxf, 3, output_dir=tmp_path, config=config)
    code = res.code
    assert z_axis_tokens(code) == []
    stripped = code_without_comments(code)
    tokens = [t for t in stripped.replace("\n", " ").split() if t]
    assert "G28.1" not in tokens
    assert "G31" not in tokens
    assert not any(t.startswith("Z") for t in tokens)
    # комментарий с именем постпроцессора содержит Z — это допустимо
    assert "(Post processor: Mach3 plasma no Z.scpost)" in code


def test_drill_sequence_m03_g04_m05_g04(tmp_path, config):
    dxf = _make_standard_dxf(tmp_path)
    res = converter.convert(dxf, 3, output_dir=tmp_path, config=config)
    blocks = parse_program(res.code)
    drill = section(blocks, "Сверление")

    m03_indices = [i for i, b in enumerate(drill) if "M03" in b.tokens]
    m05_indices = [i for i, b in enumerate(drill) if b.tokens == ["M05"]]
    assert len(m03_indices) == 3
    assert len(m05_indices) == 3

    for idx in m03_indices:
        next_block = drill[idx + 1]
        assert next_block.tokens[0] == "G04"
        assert axis_value(next_block.tokens, "P") == pytest.approx(3.0)
        assert any(t.startswith("G01") for t in drill[idx + 2].tokens)
        assert "F300.0" in drill[idx + 2].tokens

    for idx in m05_indices:
        next_block = drill[idx + 1]
        assert next_block.tokens[0] == "G04"
        assert axis_value(next_block.tokens, "P") == pytest.approx(3.0)

    # Между поджигом и M05 есть G04 прожига, а после M05 — обязательная пауза
    assert _count_token(drill, "G04") == 6
    # Секция кернения заканчивается обязательной паузой после M05
    assert drill[-1].tokens[0] == "G04"
    assert len(drill) >= 3 * 6


@pytest.mark.parametrize(
    "thickness, pierce, post, feed_inner, feed_outer",
    [
        ("1", 1.0, 1.0, 1450.0, 1600.0),
        ("1.5", 1.5, 1.5, 1300.0, 1400.0),
        ("2", 2.0, 2.0, 1100.0, 1200.0),
        ("3", 3.0, 3.0, 1000.0, 1100.0),
    ],
)
def test_thickness_modes_from_config(tmp_path, config, thickness, pierce, post, feed_inner, feed_outer):
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    doc.layers.add("DRILL")
    doc.layers.add("HOLE")
    doc.layers.add("OUTER")
    msp.add_point((10, 10), dxfattribs={"layer": "DRILL"})
    msp.add_circle((50, 50), 10.0, dxfattribs={"layer": "HOLE"})
    msp.add_lwpolyline([(0, 0), (100, 0), (100, 100), (0, 100)], close=True, dxfattribs={"layer": "OUTER"})
    dxf = tmp_path / f"detail_{thickness}.dxf"
    doc.saveas(dxf)

    res = converter.convert(dxf, thickness, origin="dxf", output_dir=tmp_path, config=config)
    blocks = parse_program(res.code)

    drill = section(blocks, "Сверление")
    pauses = [
        axis_value(b.tokens, "P")
        for b in drill
        if b.tokens and b.tokens[0] == "G04"
    ]
    assert pauses == pytest.approx([pierce, post])
    assert any("F300.0" in b.tokens for b in drill)

    inner = section(blocks, "Смещение Внутри")
    outer = section(blocks, "Смещение Снаружи")
    assert any(t == f"F{feed_inner:.1f}" for b in inner for t in b.tokens)
    assert any(t == f"F{feed_outer:.1f}" for b in outer for t in b.tokens)
    # задержка прокола контура из config.json
    contour_pauses = [
        axis_value(b.tokens, "P")
        for b in inner
        if b.tokens and b.tokens[0] == "G04"
    ]
    assert contour_pauses == [pytest.approx(0.5)]


def test_operation_order_independent_of_layer_order(tmp_path, config):
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    doc.layers.add("OUTER")
    doc.layers.add("HOLE")
    doc.layers.add("DRILL")
    # Сначала создаём сущности наружного контура, затем отверстия, затем точки
    msp.add_lwpolyline([(0, 0), (200, 0), (200, 150), (0, 150)], close=True, dxfattribs={"layer": "OUTER"})
    msp.add_circle((100, 80), 20.0, dxfattribs={"layer": "HOLE"})
    msp.add_point((30, 30), dxfattribs={"layer": "DRILL"})
    dxf = tmp_path / "reverse.dxf"
    doc.saveas(dxf)

    res = converter.convert(dxf, 3, output_dir=tmp_path, config=config)
    blocks = parse_program(res.code)
    ops = operations(blocks)
    comments = [c for _, c in ops]
    assert len(ops) == 3
    assert "Сверление" in comments[0]
    assert "Смещение Внутри" in comments[1]
    assert "Смещение Снаружи" in comments[2]
    assert ops[0][0] < ops[1][0] < ops[2][0]
    # между операциями не перемешано
    assert "M03" in [t for b in blocks[ops[0][0]:ops[1][0]] for t in b.tokens]
    assert "M03" not in [t for b in blocks[:ops[0][0]] for t in b.tokens]


def test_no_point_limit(tmp_path, config):
    points = [(x * 5.0, y * 5.0) for x in range(15) for y in range(10)]  # 150 точек
    assert len(points) == 150
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    doc.layers.add("DRILL")
    for p in points:
        msp.add_point(p, dxfattribs={"layer": "DRILL"})
    dxf = tmp_path / "many_points.dxf"
    doc.saveas(dxf)

    res = converter.convert(dxf, 3, origin="dxf", output_dir=tmp_path, config=config)
    assert res.stats["drill_points"] == 150
    blocks = parse_program(res.code)
    drill = section(blocks, "Сверление")
    assert _count_token(drill, "M03") == 150
    assert sum(1 for b in drill if b.tokens == ["M05"]) == 150
    # на каждую точку: G04 прожига и G04 после M05
    assert _count_token(drill, "G04") == 300

    # все 150 координат присутствуют
    rapid_positions = []
    for b in drill:
        if b.tokens and "G00" in motion_gcodes(b):
            rapid_positions.append((axis_value(b.tokens, "X"), axis_value(b.tokens, "Y")))
    assert len(rapid_positions) == 150
    assert set((round(x, 4), round(y, 4)) for x, y in rapid_positions) == set(
        (round(x, 4), round(y, 4)) for x, y in points
    )


def test_output_filename_includes_thickness(tmp_path, config):
    dxf = _make_standard_dxf(tmp_path, name="Фрагмент фланец МР-2.dxf")
    res3 = converter.convert(dxf, 3, output_dir=None, config=config)
    assert res3.output_path == str(tmp_path / "Фрагмент фланец МР-2_3мм.tap")
    assert (tmp_path / "Фрагмент фланец МР-2_3мм.tap").exists()

    res15 = converter.convert(dxf, "1.5", output_dir=tmp_path / "other", config=config)
    assert res15.output_path == str(tmp_path / "other" / "Фрагмент фланец МР-2_1.5мм.tap")
    assert (tmp_path / "other" / "Фрагмент фланец МР-2_1.5мм.tap").exists()

    converter.convert(dxf, 1, output_dir=tmp_path / "one", config=config)
    assert (tmp_path / "one" / "Фрагмент фланец МР-2_1мм.tap").exists()

    custom_file = tmp_path / "custom.tap"
    res_custom = converter.convert(dxf, 2, output_file=custom_file, config=config)
    assert res_custom.output_path == str(custom_file)
    assert custom_file.exists()


def test_header_numbering_and_comments(tmp_path, config):
    dxf = _make_standard_dxf(tmp_path)
    res = converter.convert(dxf, 3, output_dir=tmp_path, config=config, date_str="06.11.2026")
    blocks = parse_program(res.code)
    numbers = [b.n for b in blocks]
    assert numbers == list(range(10, 10 + 10 * len(blocks), 10))
    assert blocks[0].text == "(Filename: detail_3мм.tap)"
    assert blocks[1].text == "(Post processor: Mach3 plasma no Z.scpost)"
    assert blocks[2].text == "(Date: 06.11.2026)"
    assert blocks[3].tokens == ["G21"]
    # Склеенные G-команды разбиты на отдельные кадры с собственными номерами.
    assert [blocks[i].tokens for i in range(4, 8)] == [
        ["G53"], ["G90"], ["G91.1"], ["G40"],
    ]
    assert blocks[8].tokens == ["F1"]
    assert blocks[9].tokens == ["S500"]
    assert blocks[10].text == "(Part: detail)"
    assert blocks[-2].tokens == ["M05"]
    assert blocks[-1].tokens == ["M30"]
    # комментарии операций с шириной пропила
    assert any("Сверление" in (b.comment or "") for b in blocks)
    assert any("Смещение Внутри" in (b.comment or "") and "ширина пропила" in (b.comment or "") for b in blocks)
    assert any("Смещение Снаружи" in (b.comment or "") for b in blocks)


def test_layer_role_override_and_validation(tmp_path, config):
    dxf = _make_standard_dxf(tmp_path)
    res = converter.convert(
        dxf, 3, roles={"DRILL": "drill", "HOLE": "inner", "OUTER": "inner"},
        output_dir=tmp_path, config=config,
    )
    assert res.stats["inner_contours"] == 3
    assert res.stats["outer_contours"] == 0
    assert "Смещение Снаружи" not in res.code

    with pytest.raises(ConversionError):
        converter.convert(dxf, 3, roles={"OUTER": "bad_role"}, output_dir=tmp_path, config=config)
    with pytest.raises(ConversionError):
        converter.convert(dxf, 3, roles={"NO_SUCH_LAYER": "outer"}, output_dir=tmp_path, config=config)


def test_single_layer_auto_and_explicit_role(tmp_path, config):
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    doc.layers.add("DETAIL")
    msp.add_lwpolyline([(0, 0), (30, 0), (30, 20), (0, 20)], close=True, dxfattribs={"layer": "DETAIL"})
    dxf = tmp_path / "single_layer.dxf"
    doc.saveas(dxf)

    # Единственный слой с неочевидным именем: роль не выбрана — ошибка без падения
    with pytest.raises(ConversionError) as exc_info:
        converter.convert(dxf, 3, output_dir=tmp_path, config=config)
    assert "Нет активной геометрии" in str(exc_info.value)

    res_outer = converter.convert(dxf, 3, roles={"DETAIL": "Наружу"}, output_dir=tmp_path, config=config)
    assert res_outer.stats["outer_contours"] == 1
    assert res_outer.stats["inner_contours"] == 0

    res_inner = converter.convert(dxf, 3, roles={"DETAIL": "Внутрь"}, output_dir=tmp_path, config=config)
    assert res_inner.stats["inner_contours"] == 1
    assert res_inner.stats["outer_contours"] == 0


def test_open_contour_unsupported_and_empty_layer_warnings(tmp_path, config):
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    doc.layers.add("DRILL")
    doc.layers.add("HOLE")
    doc.layers.add("OUTER")
    msp.add_point((10, 10), dxfattribs={"layer": "DRILL"})
    # незамкнутая полилиния и текст на активном слое
    msp.add_lwpolyline([(0, 0), (20, 0), (20, 10)], close=False, dxfattribs={"layer": "OUTER"})
    msp.add_text("TEXT", dxfattribs={"layer": "OUTER", "insert": (5, 5), "height": 1})
    msp.add_lwpolyline([(100, 0), (150, 0), (150, 50), (100, 50)], close=True, dxfattribs={"layer": "OUTER"})
    dxf = tmp_path / "warnings.dxf"
    doc.saveas(dxf)

    res = converter.convert(
        dxf, 3,
        roles={"DRILL": "drill", "HOLE": "inner", "OUTER": "outer"},
        output_dir=tmp_path, config=config,
    )
    assert res.stats["drill_points"] == 1
    assert res.stats["outer_contours"] == 1
    assert res.stats["inner_contours"] == 0
    all_warnings = "\n".join(res.warnings)
    assert "незамкнутый контур" in all_warnings
    assert "неподдерживаемые" in all_warnings and "TEXT" in all_warnings
    assert "пуст" in all_warnings  # слой HOLE пуст
    assert (tmp_path / "warnings_3мм.tap").exists()


def test_all_arcs_consistent(tmp_path, config):
    dxf = _make_standard_dxf(tmp_path)
    res = converter.convert(dxf, 3, output_dir=tmp_path, config=config)
    blocks = parse_program(res.code)
    all_arcs = arcs(blocks)
    assert len(all_arcs) > 0
    for arc in all_arcs:
        assert arc.radius_start > 0
        assert arc.radius_start == pytest.approx(arc.radius_end, abs=1e-3)
        assert arc.gcode in ("G02", "G03")


def test_outer_circle_exact_radius(tmp_path, config):
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    doc.layers.add("OUTER")
    msp.add_circle((100, 100), 20.0, dxfattribs={"layer": "OUTER"})
    dxf = tmp_path / "outer_circle.dxf"
    doc.saveas(dxf)

    res = converter.convert(dxf, 3, roles={"OUTER": "outer"}, origin="dxf",
                            output_dir=tmp_path, config=config)
    blocks = parse_program(res.code)
    outer_arcs = arcs(section(blocks, "Смещение Снаружи"))
    radii = sorted(round(a.radius_start, 4) for a in outer_arcs)
    # один блок на полный оборот радиуса 20.5 и две дуги врезки/выхода радиуса 4
    assert radii == pytest.approx([4.0, 4.0, 20.5], abs=1e-3)
    path_arcs = [a for a in outer_arcs if abs(a.radius_start - 20.5) < 1e-2]
    for arc in path_arcs:
        assert arc.center == pytest.approx((100.0, 100.0), abs=1e-2)
