"""Модульные тесты модели контура (path_model): дуги, смещение, обрыв."""

import math

import pytest

import path_model as pm


def _square(size=10.0, origin=(0.0, 0.0)):
    x0, y0 = origin
    points = [(x0, y0), (x0 + size, y0), (x0 + size, y0 + size), (x0, y0 + size)]
    return pm.Loop([
        pm.Line(points[i], points[(i + 1) % 4]) for i in range(4)
    ])


def _circle(cx, cy, radius, ccw=True):
    return pm.Loop([pm.Arc((cx, cy), radius, 0.0, pm.TAU if ccw else -pm.TAU)])


def test_loop_area_and_orientation():
    square = _square(10.0)
    assert pm.loop_signed_area(square) == pytest.approx(100.0)
    assert pm.loop_is_ccw(square)
    reversed_square = square.reversed()
    assert pm.loop_signed_area(reversed_square) == pytest.approx(-100.0)
    assert not pm.loop_is_ccw(reversed_square)

    circle = _circle(0.0, 0.0, 5.0)
    assert pm.loop_signed_area(circle) == pytest.approx(math.pi * 25.0)
    assert pm.loop_signed_area(circle.reversed()) == pytest.approx(-math.pi * 25.0)


def test_loop_bbox_is_exact_for_arcs():
    circle = _circle(10.0, -5.0, 3.0)
    assert pm.loop_bbox(circle) == pytest.approx((7.0, -8.0, 13.0, -2.0), abs=1e-9)


def test_reverse_arc_flips_sweep_and_keeps_geometry():
    arc = pm.Arc((0.0, 0.0), 10.0, math.radians(30.0), math.radians(120.0))
    mirrored = arc.mirrored()
    assert mirrored.center == arc.center
    assert mirrored.radius == arc.radius
    assert mirrored.sweep == pytest.approx(-arc.sweep)
    assert mirrored.start_point() == pytest.approx(arc.end_point())
    assert mirrored.end_point() == pytest.approx(arc.start_point())


def test_offset_square_adds_round_joins_of_half_kerf():
    square = _square(10.0)
    offset = pm.offset_loop(square, 0.5)
    assert offset is not None
    lines = [s for s in offset.segments if isinstance(s, pm.Line)]
    arcs = [s for s in offset.segments if isinstance(s, pm.Arc)]
    assert len(lines) == 4
    assert len(arcs) == 4  # скругления на всех четырёх углах
    for arc in arcs:
        assert arc.radius == pytest.approx(0.5)
        assert abs(arc.sweep) == pytest.approx(math.pi / 2.0)
    assert pm.loop_bbox(offset) == pytest.approx((-0.5, -0.5, 10.5, 10.5), abs=1e-9)
    # стыки сегментов совпадают точно
    for index, segment in enumerate(offset.segments):
        following = offset.segments[(index + 1) % len(offset.segments)]
        assert pm.seg_end(segment) == pytest.approx(pm.seg_start(following), abs=1e-12)


def test_offset_shrinks_square_and_keeps_shape():
    offset = pm.offset_loop(_square(10.0), -0.5)
    assert offset is not None
    assert pm.loop_bbox(offset) == pytest.approx((0.5, 0.5, 9.5, 9.5), abs=1e-9)


def test_offset_circle_changes_radius_only():
    circle = _circle(3.0, 4.0, 10.0)
    outward = pm.offset_loop(circle, 0.5)
    inward = pm.offset_loop(circle, -0.5)
    assert outward is not None and inward is not None
    assert len(outward.segments) == 1 and len(inward.segments) == 1
    assert isinstance(outward.segments[0], pm.Arc)
    assert outward.segments[0].center == (3.0, 4.0)
    assert outward.segments[0].radius == pytest.approx(10.5)
    assert inward.segments[0].center == (3.0, 4.0)
    assert inward.segments[0].radius == pytest.approx(9.5)


def test_offset_arc_keeps_center_and_stays_arc():
    """Смещение дуги сохраняет центр и меняет радиус — без разбиения в ломаную."""
    # Прямоугольник с полукруглым «укусом» сверху (вогнутая дуга).
    bite = pm.Arc((50.0, 50.0), 10.0, 0.0, -math.pi)  # по часовой: от (60,50) к (40,50)
    loop = pm.Loop([
        pm.Line((0.0, 0.0), (100.0, 0.0)),
        pm.Line((100.0, 0.0), (100.0, 50.0)),
        pm.Line((100.0, 50.0), (60.0, 50.0)),
        bite,
        pm.Line((40.0, 50.0), (0.0, 50.0)),
        pm.Line((0.0, 50.0), (0.0, 0.0)),
    ])
    assert pm.loop_is_ccw(loop)
    offset = pm.offset_loop(loop, -0.5)
    assert offset is not None
    arcs = [s for s in offset.segments if isinstance(s, pm.Arc)]
    # вогнутая дуга радиуса 10 при уменьшении области становится радиусом 10.5
    bite_arcs = [a for a in arcs if a.radius > 1.0]
    assert len(bite_arcs) == 1
    assert bite_arcs[0].center == pytest.approx((50.0, 50.0))
    assert bite_arcs[0].radius == pytest.approx(10.5)
    assert bite_arcs[0].sweep < 0  # направление обхода сохранено
    # при уменьшении области выпуклые углы подрезаются, а не скругляются
    assert all(abs(a.radius - 0.5) > 1e-9 for a in arcs)
    assert pm.loop_is_simple(offset)


def test_offset_returns_none_when_shape_collapses():
    circle = _circle(0.0, 0.0, 0.4)
    assert pm.offset_loop(circle, -0.5) is None


def test_offset_is_simple_and_not_self_intersecting():
    loop = _square(10.0)
    offset = pm.offset_loop(loop, 1.0)
    assert offset is not None
    assert pm.loop_is_simple(offset)


def test_split_loop_at_point_on_line_and_arc():
    circle = _circle(0.0, 0.0, 10.0)
    split = pm.loop_split_at_point(circle, (0.0, 10.0))
    assert split is not None
    assert pm.loop_start(split) == pytest.approx((0.0, 10.0), abs=1e-9)
    assert pm.loop_end(split) == pytest.approx((0.0, 10.0), abs=1e-9)

    square = _square(10.0)
    split = pm.loop_split_at_point(square, (5.0, 0.0))
    assert split is not None
    assert pm.loop_start(split) == pytest.approx((5.0, 0.0), abs=1e-9)
    assert pm.loop_length(split) == pytest.approx(pm.loop_length(square))


def test_sample_loop_closes_and_starts_at_loop_start():
    square = _square(4.0)
    points = pm.sample_loop(square, tolerance=0.1)
    assert points[0] == square.start_point()
    assert len(points) == 4


def test_arc_tangents_follow_sweep_direction():
    ccw = pm.Arc((0.0, 0.0), 1.0, 0.0, math.pi / 2.0)
    assert ccw.tangent_start() == pytest.approx((0.0, 1.0), abs=1e-12)
    cw = pm.Arc((0.0, 0.0), 1.0, 0.0, -math.pi / 2.0)
    assert cw.tangent_start() == pytest.approx((0.0, -1.0), abs=1e-12)
    assert cw.tangent_end() == pytest.approx((-1.0, 0.0), abs=1e-12)