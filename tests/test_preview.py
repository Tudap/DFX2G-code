"""Предпросмотр и управление точками врезки без графической сессии."""

import math
from collections import Counter
from pathlib import Path

import ezdxf
import pytest

import converter
import path_model as pm
from converter import ConversionError
from geometry_engine import LeadMove
from preview_scene import build_preview_scene, lead_to_polyline


def _make_dxf(tmp_path, name="preview_detail.dxf"):
    """Прямоугольник (10,20)-(60,50), отверстие R4 в (36,36), точка (15,25)."""
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    doc.layers.add("DRILL")
    doc.layers.add("HOLE")
    doc.layers.add("OUTER")
    msp.add_lwpolyline(
        [(10, 20), (60, 20), (60, 50), (10, 50)],
        close=True,
        dxfattribs={"layer": "OUTER"},
    )
    msp.add_circle((36, 36), 4.0, dxfattribs={"layer": "HOLE"})
    msp.add_point((15, 25), dxfattribs={"layer": "DRILL"})
    path = tmp_path / name
    doc.saveas(path)
    return path


def _plan(tmp_path, config, **kwargs):
    dxf = _make_dxf(tmp_path)
    options = dict(
        roles={"DRILL": "drill", "HOLE": "inner", "OUTER": "outer"},
        origin="dxf",
        output_dir=tmp_path,
        config=config,
    )
    options.update(kwargs)
    return converter.build_plan(dxf, 3, **options)


def test_scene_contains_source_offsets_rapids_cuts_drills_and_leads(tmp_path, config):
    plan = _plan(tmp_path, config)
    scene = build_preview_scene(plan)
    kinds = Counter(path.kind for path in scene.paths)

    assert kinds["original"] >= 2  # окружность и контур DXF
    assert kinds["rapid"] >= 3  # к точке кернения, к двум врезкам
    assert kinds["cut"] == 2
    assert kinds["lead_in"] == len(plan.all_toolpaths()) == 2
    assert kinds["lead_out"] == 2
    assert scene.drill_points == [(15.0, 25.0)]
    assert (15.0, 25.0) in scene.source_points
    assert len(scene.markers) == 2
    assert {marker.key for marker in scene.markers} == {
        "inner:0", "outer:0"
    }

    # Исходный контур остался на месте DXF, а траектория смещена на kerf/2=0.5.
    outer_original = [
        path for path in scene.paths
        if path.kind == "original" and path.layer == "OUTER"
    ]
    outer_cut = [
        path for path in scene.paths
        if path.kind == "cut" and path.key == "outer:0"
    ]
    assert outer_original and outer_cut
    xs = [p[0] for p in outer_original[0].points]
    ys = [p[1] for p in outer_original[0].points]
    assert (min(xs), min(ys), max(xs), max(ys)) == pytest.approx(
        (10.0, 20.0, 60.0, 50.0), abs=1e-9
    )
    cx = [p[0] for p in outer_cut[0].points]
    cy = [p[1] for p in outer_cut[0].points]
    assert (min(cx), min(cy), max(cx), max(cy)) == pytest.approx(
        (9.5, 19.5, 60.5, 50.5), abs=1e-6
    )

    # Каждый маркер стоит на начале реза; lead-in приходит в эту точку,
    # lead-out выходит из неё; оба направления движения заданы.
    by_key = {tp.key: tp for tp in plan.all_toolpaths()}
    for marker in scene.markers:
        tp = by_key[marker.key]
        assert marker.point == pytest.approx(tp.start, abs=1e-9)
        assert tp.lead_in is not None and tp.lead_out is not None
        assert tp.lead_in.end == pytest.approx(tp.start, abs=1e-9)
        assert tp.lead_out.start == pytest.approx(tp.start, abs=1e-9)
        for path in scene.paths:
            if path.kind == "lead_in" and path.key == marker.key:
                assert path.points[0] == pytest.approx(tp.lead_in.start, abs=1e-9)
                assert path.points[-1] == pytest.approx(tp.lead_in.end, abs=1e-9)
            if path.kind == "lead_out" and path.key == marker.key:
                assert path.points[0] == pytest.approx(tp.lead_out.start, abs=1e-9)
                assert path.points[-1] == pytest.approx(tp.lead_out.end, abs=1e-9)

    # Габариты сцены включают 0,0, исходную геометрию и подводы.
    assert scene.bbox[0] <= -0.0 and scene.bbox[1] <= -0.0
    assert scene.bbox[2] >= 60.0 and scene.bbox[3] >= 50.0
    assert scene.has_geometry is True


def test_lead_arc_polyline_follows_direction_and_endpoints():
    # Дуга по часовой стрелке: из (-4,0) вверх в (0,4) вокруг центра (0,0).
    lead = LeadMove("arc", (-4.0, 0.0), (0.0, 4.0), (0.0, 0.0), "cw")
    points = lead_to_polyline(lead, 0.01)
    assert points[0] == pytest.approx(lead.start)
    assert points[-1] == pytest.approx(lead.end)
    assert len(points) > 3
    # Идём по короткой четверти через левую верхнюю точку (x<0, y>0).
    assert points[1][0] < 0.0 and points[1][1] > 0.0
    # Все точки лежат на окружности радиуса 4.
    assert all(math.hypot(x, y) == pytest.approx(4.0, abs=1e-9) for x, y in points)


def test_move_lead_recomputes_lead_in_out_scene_and_gcode(tmp_path, config):
    plan = _plan(tmp_path, config)
    outer = next(tp for tp in plan.all_toolpaths() if tp.key == "outer:0")
    inner = next(tp for tp in plan.all_toolpaths() if tp.key == "inner:0")
    old_outer_start = outer.start
    old_outer_lead_start = outer.lead_in.start
    old_code = plan.code

    # Переносим врезку наружного контура на середину правой стороны.
    updated, fraction = plan.move_lead("outer:0", (60.5, 35.0))
    assert fraction == pytest.approx(plan.lead_overrides["outer:0"])
    assert updated.key == "outer:0"
    assert updated.start == pytest.approx((60.5, 35.0), abs=1e-9)
    assert updated.start != pytest.approx(old_outer_start)
    assert updated.lead_custom is True

    # Вход приходит в новую точку, выход из неё, оба пересчитаны;
    # внутренний контур не изменился.
    assert updated.lead_in.end == pytest.approx(updated.start, abs=1e-9)
    assert updated.lead_out.start == pytest.approx(updated.start, abs=1e-9)
    assert updated.lead_in.start != pytest.approx(old_outer_lead_start)
    assert updated.lead_in.start != pytest.approx(updated.lead_in.end)
    assert updated.lead_out.start != pytest.approx(updated.lead_out.end)
    # Контур остаётся замкнутым и проходится один раз.
    assert updated.segments
    assert pm.seg_end(updated.segments[-1]) == pytest.approx(
        updated.start, abs=1e-9
    )
    inner_after = next(tp for tp in plan.all_toolpaths() if tp.key == "inner:0")
    assert inner_after.start == pytest.approx(inner.start)
    assert inner_after.lead_in.start == pytest.approx(inner.lead_in.start)

    # G-код и сцена обновились.
    assert plan.code != old_code
    assert "X60.5000 Y35.0000" in plan.code
    scene = build_preview_scene(plan)
    marker = next(m for m in scene.markers if m.key == "outer:0")
    assert marker.point == pytest.approx((60.5, 35.0), abs=1e-9)
    lead_in = next(p for p in scene.paths if p.kind == "lead_in" and p.key == "outer:0")
    lead_out = next(p for p in scene.paths if p.kind == "lead_out" and p.key == "outer:0")
    assert lead_in.points[-1] == pytest.approx((60.5, 35.0), abs=1e-9)
    assert lead_out.points[0] == pytest.approx((60.5, 35.0), abs=1e-9)
    assert plan.lead_overrides == {"outer:0": pytest.approx(fraction)}

    # Запись плана сохраняет именно пересчитанный G-код в cp1251/CRLF.
    written = plan.write()
    raw = Path(written.output_path).read_bytes()
    assert b"X60.5000 Y35.0000" in raw
    assert raw.count(b"\r\n") == raw.count(b"\n") == raw.count(b"\r")
    assert "Смещение Снаружи".encode("cp1251") in raw


def test_move_lead_to_arc_and_reset_restores_gcode(tmp_path, config):
    plan = _plan(tmp_path, config)
    initial_code = plan.code
    # Отверстие — окружность: перенос по дуге меняет точку старта на дуге.
    inner = next(tp for tp in plan.all_toolpaths() if tp.key == "inner:0")
    angle = math.radians(135.0)
    target = (36.0 + 3.5 * math.cos(angle), 36.0 + 3.5 * math.sin(angle))
    updated, fraction = plan.move_lead("inner:0", target)
    assert updated.start == pytest.approx(target, abs=1e-7)
    assert fraction == pytest.approx(plan.lead_overrides["inner:0"])
    assert plan.code != initial_code
    assert updated.lead_in is not None and updated.lead_out is not None
    assert updated.lead_in.end == pytest.approx(updated.start, abs=1e-7)
    assert updated.lead_out.start == pytest.approx(updated.start, abs=1e-7)

    plan.reset_leads()
    assert plan.lead_overrides == {}
    restored = next(tp for tp in plan.all_toolpaths() if tp.key == "inner:0")
    assert restored.lead_custom is False
    assert restored.start == pytest.approx(inner.start)
    assert plan.code == initial_code


def test_lead_override_survives_rebuild_with_other_origin(tmp_path, config):
    dxf = _make_dxf(tmp_path)
    roles = {"DRILL": "drill", "HOLE": "inner", "OUTER": "outer"}
    plan = converter.build_plan(
        dxf, 3, roles=roles, origin="dxf", output_dir=tmp_path, config=config
    )
    _, fraction = plan.move_lead("outer:0", (60.5, 35.0))
    assert plan.lead_overrides["outer:0"] == pytest.approx(fraction)

    shifted = converter.build_plan(
        dxf, 3, roles=roles, origin="center", output_dir=tmp_path, config=config,
        lead_overrides=plan.lead_overrides,
    )
    moved = next(tp for tp in shifted.all_toolpaths() if tp.key == "outer:0")
    assert moved.lead_fraction == pytest.approx(fraction)
    assert moved.lead_custom is True
    # При смене привязки точка сместилась вместе с контуром (центр детали — 0,0).
    assert shifted.origin_shift.dx == pytest.approx(-35.0)
    assert shifted.origin_shift.dy == pytest.approx(-35.0)
    assert moved.start == pytest.approx((25.5, 0.0), abs=1e-6)


def test_preview_without_roles_still_shows_source_geometry(tmp_path, config):
    dxf = _make_dxf(tmp_path)
    plan = converter.build_plan(
        dxf, 3, roles={"OUTER": "none", "HOLE": "none", "DRILL": "none"},
        origin="dxf", output_dir=tmp_path, config=config, strict=False,
    )
    assert plan.has_geometry is False
    assert plan.all_toolpaths() == []
    assert plan.code  # шапка/конец программы доступны, но операций нет
    scene = build_preview_scene(plan)
    assert scene.has_geometry is True
    assert any(path.kind == "original" and path.layer == "OUTER" for path in scene.paths)
    assert scene.markers == []
    with pytest.raises(ConversionError):
        converter.build_plan(
            dxf, 3, roles={"OUTER": "none", "HOLE": "none", "DRILL": "none"},
            origin="dxf", output_dir=tmp_path, config=config, strict=True,
        )


def test_move_lead_rejects_unknown_toolpath(tmp_path, config):
    plan = _plan(tmp_path, config)
    with pytest.raises(ValueError):
        plan.set_lead_fraction("outer:99", 0.2)
    with pytest.raises(ValueError):
        plan.move_lead("nope:0", (0.0, 0.0))
