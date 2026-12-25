"""Построение сцены для 2D-предпросмотра детали, траектории и врезок.

Модуль не зависит от tkinter: сцена представляет собой обычные списки точек
в координатах G-кода (уже с учётом привязки 0,0 и смещения). GUI только
рисует её на Canvas. Благодаря этому геометрия предпросмотра тестируется
без графической сессии.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

import path_model as pm
from geometry_engine import LeadMove
from path_model import Arc, Loop

if TYPE_CHECKING:  # pragma: no cover - только для аннотаций
    from converter import ConversionPlan

Point2D = Tuple[float, float]
BBox = Tuple[float, float, float, float]


@dataclass
class ScenePath:
    """Ломаная для отрисовки одного элемента сцены.

    ``kind``: ``original`` (исходный DXF), ``rapid`` (G00), ``cut``
    (G01/G02/G03 контура), ``lead_in`` / ``lead_out`` (подвод/отвод).
    Для замкнутых контуров первая точка повторяется в конце.
    """

    kind: str
    role: str
    points: List[Point2D]
    key: str = ""
    layer: str = ""


@dataclass
class LeadMarker:
    """Маркер начала реза (точки врезки) на смещённом контуре."""

    key: str
    role: str
    point: Point2D
    number: int
    layer: str = ""
    source: str = ""


@dataclass
class PreviewScene:
    paths: List[ScenePath] = field(default_factory=list)
    markers: List[LeadMarker] = field(default_factory=list)
    drill_points: List[Point2D] = field(default_factory=list)
    source_points: List[Point2D] = field(default_factory=list)
    toolpath_keys: List[str] = field(default_factory=list)
    bbox: BBox = (0.0, 0.0, 0.0, 0.0)
    has_geometry: bool = False


def _translate(points: List[Point2D], dx: float, dy: float) -> List[Point2D]:
    return [(x + dx, y + dy) for x, y in points]


def _closed(points: List[Point2D]) -> List[Point2D]:
    if len(points) >= 2 and points[0] != points[-1]:
        return points + [points[0]]
    return points


def _sample_open_segments(segments: List[Any], tolerance: float) -> List[Point2D]:
    points: List[Point2D] = []
    for segment in segments:
        points.extend(pm.sample_segment(segment, tolerance, skip_first=bool(points)))
    return points


def lead_to_polyline(lead: LeadMove, tolerance: float = 0.02) -> List[Point2D]:
    """Превратить lead-in/lead-out в ломаную по направлению движения."""
    if lead.kind != "arc" or lead.center is None:
        return [lead.start, lead.end]
    start_angle = math.atan2(lead.start[1] - lead.center[1], lead.start[0] - lead.center[0])
    end_angle = math.atan2(lead.end[1] - lead.center[1], lead.end[0] - lead.center[0])
    cw = (lead.direction or "cw").lower() != "ccw"
    if cw:
        sweep = -((start_angle - end_angle) % pm.TAU)
    else:
        sweep = (end_angle - start_angle) % pm.TAU
    if abs(sweep) < 1e-12:
        sweep = -pm.TAU if cw else pm.TAU
    radius = math.hypot(lead.start[0] - lead.center[0], lead.start[1] - lead.center[1])
    arc = Arc(lead.center, radius, start_angle, sweep)
    return pm.sample_segment(arc, tolerance)


def build_preview_scene(plan: "ConversionPlan") -> PreviewScene:
    """Собрать всё, что нужно нарисовать для текущего состояния плана."""
    scene = PreviewScene()
    geo_cfg = plan.config.get("geometry", {})
    tolerance = max(float(geo_cfg.get("flatten_tolerance", 0.01)), 0.02)
    dx, dy = plan.origin_shift.dx, plan.origin_shift.dy

    # 1. Исходная геометрия DXF (все слои, включая необрабатываемые).
    for layer_name, geom in plan.parsed.geometry.items():
        role = plan.roles.get(layer_name, "none")
        for raw_point in geom.points:
            scene.source_points.append((raw_point.x + dx, raw_point.y + dy))

        for raw_circle in geom.circles:
            circle = Arc((raw_circle.cx + dx, raw_circle.cy + dy), raw_circle.r, 0.0, pm.TAU)
            points = _closed(pm.sample_segment(circle, tolerance))
            scene.paths.append(
                ScenePath("original", role, points, layer=layer_name)
            )

        for contour in geom.contours:
            translated = contour.loop().translated(dx, dy)
            points = _closed(pm.sample_loop(translated, tolerance))
            if len(points) >= 2:
                scene.paths.append(
                    ScenePath("original", role, points, layer=layer_name)
                )

        for open_path in geom.open_paths:
            points = _translate(
                _sample_open_segments(open_path.segments, tolerance), dx, dy
            )
            if len(points) >= 2:
                scene.paths.append(
                    ScenePath("original", role, points, layer=layer_name)
                )

    # 2. Кернение (точки уже с учётом привязки 0,0).
    scene.drill_points = [(point.x, point.y) for point in plan.drill_points]

    toolpaths = plan.all_toolpaths()
    scene.toolpath_keys = [toolpath.key for toolpath in toolpaths]
    scene.markers = [
        LeadMarker(
            key=toolpath.key,
            role=toolpath.role,
            point=toolpath.start,
            number=index + 1,
            layer=toolpath.layer,
            source=toolpath.source,
        )
        for index, toolpath in enumerate(toolpaths)
    ]

    # 3. Холостые переезды G00 в фактическом технологическом порядке.
    rapid_paths: List[ScenePath] = []

    def add_rapid(start: Point2D, end: Point2D, role: str, key: str = "") -> None:
        if math.hypot(end[0] - start[0], end[1] - start[1]) <= 1e-9:
            return
        rapid_paths.append(ScenePath("rapid", role, [start, end], key=key))

    previous: Point2D = (0.0, 0.0)
    for point in scene.drill_points:
        add_rapid(previous, point, "drill")
        previous = point

    cut_paths: List[ScenePath] = []
    lead_paths: List[ScenePath] = []
    for toolpath in toolpaths:
        entry = toolpath.lead_in.start if toolpath.lead_in is not None else toolpath.start
        add_rapid(previous, entry, toolpath.role, toolpath.key)

        loop_points = pm.sample_loop(Loop(toolpath.segments), tolerance)
        cut_paths.append(
            ScenePath(
                "cut",
                toolpath.role,
                _closed(loop_points),
                key=toolpath.key,
                layer=toolpath.layer,
            )
        )

        if toolpath.lead_in is not None:
            lead_paths.append(
                ScenePath(
                    "lead_in",
                    toolpath.role,
                    lead_to_polyline(toolpath.lead_in, tolerance),
                    key=toolpath.key,
                    layer=toolpath.layer,
                )
            )
        if toolpath.lead_out is not None:
            lead_paths.append(
                ScenePath(
                    "lead_out",
                    toolpath.role,
                    lead_to_polyline(toolpath.lead_out, tolerance),
                    key=toolpath.key,
                    layer=toolpath.layer,
                )
            )

        if toolpath.lead_out is not None:
            previous = toolpath.lead_out.end
        elif toolpath.segments:
            previous = pm.seg_end(toolpath.segments[-1])
        else:
            previous = toolpath.start

    scene.paths.extend(rapid_paths)
    scene.paths.extend(cut_paths)
    scene.paths.extend(lead_paths)

    # 4. Габариты для «Вписать в экран»: всегда включаем начало координат,
    # чтобы оси X/Y и точка 0,0 были видны после вписывания.
    xs: List[float] = [0.0]
    ys: List[float] = [0.0]
    for path in scene.paths:
        xs.extend(point[0] for point in path.points)
        ys.extend(point[1] for point in path.points)
    xs.extend(point[0] for point in scene.source_points)
    ys.extend(point[1] for point in scene.source_points)
    xs.extend(point[0] for point in scene.drill_points)
    ys.extend(point[1] for point in scene.drill_points)
    scene.bbox = (min(xs), min(ys), max(xs), max(ys))
    scene.has_geometry = bool(
        scene.source_points
        or scene.drill_points
        or scene.paths
        or scene.markers
    )
    return scene
