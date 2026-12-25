"""Чистая математика обзора предпросмотра (без графической сессии)."""

import pytest

pytest.importorskip("tkinter")

from preview_canvas import ViewTransform, nice_grid_step


def test_fit_centers_bbox_and_toggles_initialized():
    view = ViewTransform()
    assert view.initialized is False
    view.fit((0.0, 0.0, 100.0, 50.0), 820, 520, margin=20.0)
    assert view.initialized is True
    center = view.world_to_screen((50.0, 25.0))
    assert center == pytest.approx((410.0, 260.0), abs=1e-9)
    # Вся деталь помещается с полями.
    for point in ((0.0, 0.0), (100.0, 0.0), (100.0, 50.0), (0.0, 50.0)):
        sx, sy = view.world_to_screen(point)
        assert 20.0 - 1e-9 <= sx <= 800.0 + 1e-9
        assert 20.0 - 1e-9 <= sy <= 500.0 + 1e-9
    # round-trip
    assert view.screen_to_world((123.4, 234.5)) == pytest.approx(
        view.screen_to_world((123.4, 234.5)), abs=1e-12
    )


def test_zoom_keeps_world_point_under_cursor():
    view = ViewTransform()
    view.fit((-10.0, -5.0, 10.0, 5.0), 800, 600, margin=40.0)
    cursor = (273.0, 411.0)
    before = view.screen_to_world(cursor)
    scale_before = view.scale
    view.zoom_at(cursor[0], cursor[1], 1.5)
    after = view.screen_to_world(cursor)
    assert view.scale == pytest.approx(scale_before * 1.5)
    assert after == pytest.approx(before, abs=1e-9)


def test_pan_moves_center_in_world_units():
    view = ViewTransform()
    view.fit((0.0, 0.0, 100.0, 100.0), 500, 500, margin=50.0)
    old_center = (view.center_x, view.center_y)
    old_scale = view.scale
    view.pan_pixels(40.0, -20.0)
    assert view.center_x == pytest.approx(old_center[0] - 40.0 / old_scale)
    assert view.center_y == pytest.approx(old_center[1] - 20.0 / old_scale)


def test_fit_degenerate_bbox_does_not_fail():
    view = ViewTransform()
    view.fit(None, 400, 300)
    assert view.initialized
    assert view.scale > 0
    view.fit((0.0, 0.0, 0.0, 0.0), 400, 300)
    assert view.world_to_screen((0.0, 0.0)) == pytest.approx((200.0, 150.0))


def test_nice_grid_step_round_numbers():
    assert nice_grid_step(0.7) == pytest.approx(1.0)
    assert nice_grid_step(1.1) == pytest.approx(2.0)
    assert nice_grid_step(2.3) == pytest.approx(5.0)
    assert nice_grid_step(7.0) == pytest.approx(10.0)
    assert nice_grid_step(0.0) == 1.0
