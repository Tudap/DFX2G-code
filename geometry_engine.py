"""Геометрический движок DFX2G-code.

Отвечает за:

* привязку начала координат (левый нижний угол / центр / как в DXF);
* компенсацию ширины реза ``kerf / 2``: наружный контур смещается наружу,
  отверстия — внутрь (в сторону отхода);
* выбор направления обхода как в посте ``Mach3 plasma no Z``: отверстия
  обходятся по часовой стрелке, наружный контур — против часовой;
* построение безопасного входа (lead-in) и выхода (lead-out) касательной дугой
  или прямой со стороны отхода, с автоматическим уменьшением длины на малых
  отверстиях;
* сохранение истинной формы контуров: дуги ``ARC``/``CIRCLE`` и скругления
  полилиний смещаются **аналитически** (радиус ± kerf/2, центр сохраняется),
  поэтому в G-код они попадают командами ``G02``/``G03`` с ``I``/``J``, а не
  ломаной ``G01``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from shapely.geometry import Polygon
from shapely.geometry.polygon import orient

import path_model as pm
from dxf_parser import ContourFeature, PointFeature
from path_model import Arc, Line, Loop, Segment

Point2D = Tuple[float, float]
Ring = List[Point2D]

ORIGIN_ALIASES = {
    "bottom-left": "bottom-left",
    "bottom_left": "bottom-left",
    "bottomleft": "bottom-left",
    "left-bottom": "bottom-left",
    "corner": "bottom-left",
    "низ-лево": "bottom-left",
    "левый нижний угол": "bottom-left",
    "center": "center",
    "centre": "center",
    "middle": "center",
    "центр": "center",
    "центр детали": "center",
    "dxf": "dxf",
    "as-is": "dxf",
    "as_is": "dxf",
    "as-is-dxf": "dxf",
    "как в dxf": "dxf",
}


class GeometryError(Exception):
    """Ошибка геометрического расчёта."""


@dataclass
class LeadMove:
    """Перемещение подвода/отвода: дуга (arc) или прямая (line)."""

    kind: str  # "arc" | "line"
    start: Point2D
    end: Point2D
    center: Optional[Point2D] = None
    direction: Optional[str] = None  # "cw" | "ccw"


@dataclass
class Toolpath:
    layer: str
    role: str  # "inner" | "outer"
    feed: float
    kind: str  # "circle" | "polyline"
    start: Point2D
    tangent_in: Point2D
    tangent_out: Point2D
    circle: Optional[Tuple[float, float, float]] = None  # смещённая окружность (cx, cy, r)
    ring: Ring = field(default_factory=list)  # сэмплированная ломаная, ring[0] == start
    segments: List[Segment] = field(default_factory=list)  # точная траектория реза
    lead_in: Optional[LeadMove] = None
    lead_out: Optional[LeadMove] = None
    lead_reduced: bool = False
    source: str = ""
    key: str = ""  # стабильный идентификатор контура в пределах программы
    base_loop: Optional[Loop] = None  # полный смещённый контур до разрыва
    lead_fraction: float = 0.0  # начало реза — доля длины base_loop [0, 1)
    lead_custom: bool = False  # точка врезки задана оператором


@dataclass
class OriginShift:
    mode: str
    dx: float
    dy: float


# ---------------------------------------------------------------------------
# Привязка начала координат
# ---------------------------------------------------------------------------

def normalize_origin_mode(mode: Optional[str]) -> str:
    if mode is None:
        return "bottom-left"
    raw = str(mode).strip().lower()
    if raw in ORIGIN_ALIASES:
        return ORIGIN_ALIASES[raw]
    raise GeometryError(
        f"Неизвестный режим привязки координат: {mode!r}. "
        "Допустимо: 'bottom-left' (левый нижний угол), 'center' (центр), 'dxf' (как в DXF)"
    )


def _geometry_bbox(
    points: Sequence[PointFeature], contours: Sequence[ContourFeature]
) -> Optional[Tuple[float, float, float, float]]:
    xs: List[float] = []
    ys: List[float] = []
    for p in points:
        xs.append(p.x)
        ys.append(p.y)
    for c in contours:
        x0, y0, x1, y1 = c.bbox()
        xs.extend((x0, x1))
        ys.extend((y0, y1))
    if not xs or not ys:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


def compute_origin_shift(
    points: Sequence[PointFeature],
    contours: Sequence[ContourFeature],
    mode: str,
    offset_x: float = 0.0,
    offset_y: float = 0.0,
) -> OriginShift:
    canonical = normalize_origin_mode(mode)
    bbox = _geometry_bbox(points, contours)
    if bbox is None:
        return OriginShift(canonical, float(offset_x), float(offset_y))
    minx, miny, maxx, maxy = bbox
    if canonical == "bottom-left":
        return OriginShift(canonical, -minx + float(offset_x), -miny + float(offset_y))
    if canonical == "center":
        return OriginShift(
            canonical,
            -(minx + maxx) / 2.0 + float(offset_x),
            -(miny + maxy) / 2.0 + float(offset_y),
        )
    return OriginShift(canonical, float(offset_x), float(offset_y))


def apply_origin(
    points: Sequence[PointFeature],
    contours: Sequence[ContourFeature],
    mode: str,
    offset_x: float = 0.0,
    offset_y: float = 0.0,
) -> Tuple[List[PointFeature], List[ContourFeature], OriginShift]:
    shift = compute_origin_shift(points, contours, mode, offset_x, offset_y)
    dx, dy = shift.dx, shift.dy

    moved_points = [
        PointFeature(layer=p.layer, x=p.x + dx, y=p.y + dy) for p in points
    ]
    moved_contours: List[ContourFeature] = []
    for c in contours:
        if c.kind == "circle" and c.circle is not None:
            cx, cy, r = c.circle
            moved_contours.append(
                ContourFeature(
                    layer=c.layer,
                    kind="circle",
                    circle=(cx + dx, cy + dy, r),
                    source=c.source,
                )
            )
        else:
            moved_contours.append(
                ContourFeature(
                    layer=c.layer,
                    kind="polyline",
                    points=[(x + dx, y + dy) for x, y in c.points],
                    loop=c.loop.translated(dx, dy) if c.loop is not None else None,
                    source=c.source,
                )
            )
    return moved_points, moved_contours, shift


# ---------------------------------------------------------------------------
# Смещение контура на kerf / 2
# ---------------------------------------------------------------------------

@dataclass
class OffsetPath:
    kind: str  # "circle" | "polyline"
    ring: Ring = field(default_factory=list)
    circle: Optional[Tuple[float, float, float]] = None
    area: float = 0.0
    loop: Optional[Loop] = None


def _normalize_ring_points(points: Sequence[Point2D], eps: float = 1e-9) -> Ring:
    ring: Ring = []
    for x, y in points:
        if not ring or math.hypot(x - ring[-1][0], y - ring[-1][1]) > eps:
            ring.append((float(x), float(y)))
    if len(ring) >= 2 and math.hypot(
        ring[0][0] - ring[-1][0], ring[0][1] - ring[-1][1]
    ) <= eps:
        ring.pop()
    return ring


def contour_loop(contour: ContourFeature) -> Optional[Loop]:
    """Точное представление контура: окружность, дуги или отрезки."""
    if contour.kind == "circle" and contour.circle is not None:
        cx, cy, r = contour.circle
        return Loop([Arc((cx, cy), r, 0.0, pm.TAU)])
    if contour.loop is not None and contour.loop.segments:
        return contour.loop.copy()
    ring = _normalize_ring_points(contour.points)
    if len(ring) < 3:
        return None
    return Loop([Line(ring[i], ring[(i + 1) % len(ring)]) for i in range(len(ring))])


def _shapely_offset_loops(
    loop: Loop,
    distance: float,
    config: Dict[str, Any],
    layer: str,
    warnings: List[str],
) -> List[Loop]:
    """Запасной путь: смещение через shapely (контур превращается в ломаную)."""
    geo_cfg = config.get("geometry", {})
    quad_segs = int(geo_cfg.get("arc_resolution_segments", 32))
    flatten_tol = float(geo_cfg.get("flatten_tolerance", 0.01))
    ring = _normalize_ring_points(pm.sample_loop(loop, flatten_tol))
    if len(ring) < 3:
        warnings.append(f"Слой '{layer}': вырожденный контур пропущен")
        return []
    try:
        poly = Polygon(ring)
    except Exception as exc:
        warnings.append(f"Слой '{layer}': не удалось построить контур ({exc}) — пропущен")
        return []
    if not poly.is_valid:
        fixed = poly.buffer(0)
        if fixed.is_empty:
            warnings.append(
                f"Слой '{layer}': самопересекающийся контур исправить не удалось — пропущен"
            )
            return []
        warnings.append(f"Слой '{layer}': самопересекающийся контур автоматически исправлен")
        poly = fixed
    if poly.is_empty or poly.area <= 0:
        warnings.append(f"Слой '{layer}': контур нулевой площади пропущен")
        return []
    try:
        offset = poly.buffer(distance, join_style="round", quad_segs=quad_segs)
    except Exception as exc:
        warnings.append(f"Слой '{layer}': ошибка смещения контура ({exc}) — пропущен")
        return []
    if offset.is_empty:
        warnings.append(
            f"Слой '{layer}': контур меньше компенсации реза "
            f"(kerf/2={abs(distance):.3f} мм) — пропущен"
        )
        return []

    geoms: List[Any]
    if offset.geom_type == "Polygon":
        geoms = [offset]
    elif offset.geom_type == "MultiPolygon":
        geoms = sorted(list(offset.geoms), key=lambda g: g.area, reverse=True)
        warnings.append(
            f"Слой '{layer}': смещение контура распалось на {len(geoms)} части — обработаны все"
        )
    else:
        warnings.append(
            f"Слой '{layer}': неожиданный результат смещения ({offset.geom_type}) — пропущен"
        )
        return []

    result: List[Loop] = []
    for geom in geoms:
        if geom.is_empty or geom.area <= 0:
            continue
        if len(getattr(geom, "interiors", [])) > 0:
            warnings.append(
                f"Слой '{layer}': во внутреннем кольце смещения возникло отверстие — "
                "обработан только внешний контур"
            )
        oriented = orient(geom, sign=1.0)
        ring_out = _normalize_ring_points(list(oriented.exterior.coords))
        if len(ring_out) < 3:
            continue
        result.append(
            Loop(
                [
                    Line(ring_out[i], ring_out[(i + 1) % len(ring_out)])
                    for i in range(len(ring_out))
                ]
            )
        )
    return result


def _offset_contour(
    contour: ContourFeature,
    role: str,
    half_kerf: float,
    config: Dict[str, Any],
    warnings: List[str],
) -> List[OffsetPath]:
    geo_cfg = config.get("geometry", {})
    sign = 1.0 if role == "outer" else -1.0
    distance = sign * half_kerf
    min_radius = float(geo_cfg.get("min_contour_radius", 0.1))
    flatten_tol = float(geo_cfg.get("flatten_tolerance", 0.01))
    layer = contour.layer

    if contour.kind == "circle" and contour.circle is not None:
        _cx, _cy, radius = contour.circle
        if radius + distance < min_radius:
            warnings.append(
                f"Слой '{layer}': окружность R={radius:.3f} мм меньше компенсации реза "
                f"(kerf/2={half_kerf:.3f} мм) — пропущена"
            )
            return []

    loop = contour_loop(contour)
    if loop is None:
        warnings.append(f"Слой '{layer}': вырожденный контур пропущен")
        return []

    oriented = pm.loop_oriented(loop, True)  # смещение считаем для обхода CCW
    loops: List[Loop] = []
    if abs(distance) <= 1e-12:
        loops = [oriented]
    else:
        # Самопересекающийся контур аналитически смещать нельзя: отдаём его
        # shapely, который умеет «лечить» такую геометрию через buffer(0).
        source_is_simple = pm.loop_is_simple(oriented, flatten_tol)
        offset_loop = (
            pm.offset_loop(oriented, distance, min_radius=min_radius)
            if source_is_simple
            else None
        )
        if offset_loop is not None:
            loops = [offset_loop]
        else:
            reason = (
                "контур самопересекается"
                if not source_is_simple
                else "аналитическое смещение невозможно"
            )
            warnings.append(
                f"Слой '{layer}': {reason} — использовано разбиение контура в ломаную"
            )
            loops = _shapely_offset_loops(oriented, distance, config, layer, warnings)
    if not loops:
        return []

    result: List[OffsetPath] = []
    for offset_loop in loops:
        # Направление обхода как в эталонном посте:
        # Внутрь — по часовой стрелке, Наружу — против.
        offset_loop = pm.loop_oriented(offset_loop, ccw=(role == "outer"))
        area = pm.loop_area(offset_loop)
        is_circle = (
            len(offset_loop.segments) == 1
            and isinstance(offset_loop.segments[0], Arc)
            and offset_loop.segments[0].is_full
        )
        if is_circle:
            arc = offset_loop.segments[0]
            result.append(
                OffsetPath(
                    kind="circle",
                    circle=(arc.center[0], arc.center[1], arc.radius),
                    area=area,
                    loop=offset_loop,
                )
            )
        else:
            result.append(
                OffsetPath(
                    kind="polyline",
                    ring=pm.sample_loop(offset_loop, flatten_tol),
                    area=area,
                    loop=offset_loop,
                )
            )
    return result


# ---------------------------------------------------------------------------
# Выбор точки старта
# ---------------------------------------------------------------------------

def _sharpest_junction_point(loop: Loop) -> Optional[Point2D]:
    """Точка стыка с наибольшим изломом (для касательного входа наружу)."""
    segments = loop.segments
    count = len(segments)
    best_point: Optional[Point2D] = None
    best_turn = 0.0
    for index in range(count):
        tangent_in = pm.seg_tangent_end(segments[index])
        tangent_out = pm.seg_tangent_start(segments[(index + 1) % count])
        cross = tangent_in[0] * tangent_out[1] - tangent_in[1] * tangent_out[0]
        dot = max(-1.0, min(1.0, tangent_in[0] * tangent_out[0] + tangent_in[1] * tangent_out[1]))
        turn = abs(math.atan2(cross, dot))
        if turn > best_turn and turn > 1e-3:
            best_turn = turn
            best_point = pm.seg_end(segments[index])
    return best_point


def _longest_line_midpoint(loop: Loop) -> Optional[Point2D]:
    best_length = -1.0
    best_point: Optional[Point2D] = None
    for segment in loop.segments:
        if isinstance(segment, Line) and segment.length > best_length:
            best_length = segment.length
            best_point = segment.point_at(0.5)
    return best_point


def choose_anchor_point(loop: Loop, prefer_corner: bool) -> Point2D:
    """Точка начала траектории реза."""
    if len(loop.segments) == 1:
        segment = loop.segments[0]
        if isinstance(segment, Arc) and segment.is_full:
            return segment.start_point()
    if prefer_corner:
        corner = _sharpest_junction_point(loop)
        if corner is not None:
            return corner
    midpoint = _longest_line_midpoint(loop)
    if midpoint is not None:
        return midpoint
    # Контур только из дуг: середина самой длинной дуги.
    best_length = -1.0
    best_point = loop.start_point()
    for segment in loop.segments:
        if isinstance(segment, Arc) and segment.length > best_length:
            best_length = segment.length
            best_point = segment.point_at(0.5)
    return best_point


# ---------------------------------------------------------------------------
# Построение lead-in / lead-out
# ---------------------------------------------------------------------------

def _safe_lead_length(
    requested: float,
    max_allowed: float,
    min_allowed: float,
) -> Tuple[float, str]:
    """Вернуть (фактическая длина, режим): 'ok' | 'reduced' | 'disabled'."""
    if requested <= 0:
        return 0.0, "disabled"
    effective = min(requested, max_allowed)
    if effective < min_allowed or effective <= 0:
        return 0.0, "disabled"
    if effective < requested - 1e-9:
        return effective, "reduced"
    return effective, "ok"


def _build_lead(
    position: str,  # "in" | "out"
    lead_type: str,
    length: float,
    start: Point2D,
    tangent: Point2D,
    role: str,
) -> LeadMove:
    """Касательный подвод/отвод со стороны отхода.

    Скрап-сторона — всегда справа по направлению движения (контуры Внутрь уже
    развёрнуты по часовой стрелке, Наружу — против), поэтому дуга подвода
    всегда описывается командой ``G02``, как в эталонном посте SheetCam.
    """
    direction = pm.right_normal(tangent)
    lead_type = lead_type.lower()

    if lead_type == "arc":
        center = pm.move_point(start, direction, length)
        if position == "in":
            pierce = pm.move_point(center, tangent, -length)
            return LeadMove("arc", pierce, start, center, "cw")
        end = pm.move_point(center, pm.rot_ccw(direction), length)
        return LeadMove("arc", start, end, center, "cw")

    if position == "in":
        return LeadMove("line", pm.move_point(start, direction, length), start)
    return LeadMove("line", start, pm.move_point(start, direction, length))


def _make_leads(
    start: Point2D,
    tangent_in: Point2D,
    tangent_out: Point2D,
    role: str,
    layer: str,
    eq_radius: float,
    mode_cfg: Dict[str, Any],
    config: Dict[str, Any],
    warnings: List[str],
) -> Tuple[Optional[LeadMove], Optional[LeadMove], bool]:
    geo_cfg = config.get("geometry", {})
    safety_ratio = float(geo_cfg.get("lead_safety_ratio", 0.35))
    min_len = float(geo_cfg.get("min_lead_length", 0.2))
    max_allowed = safety_ratio * max(eq_radius, 0.0)

    def prepare(cfg_key: str, label: str) -> Tuple[Optional[LeadMove], bool]:
        cfg = mode_cfg.get(cfg_key, {}) or {}
        lead_type = str(cfg.get("type", "none")).lower()
        requested = float(cfg.get("length", 0.0))
        if lead_type == "none" or requested <= 0:
            return None, False
        effective, status = _safe_lead_length(requested, max_allowed, min_len)
        if status == "disabled":
            warnings.append(
                f"Слой '{layer}': {label} отключён — контур/отверстие слишком малы "
                f"для безопасного захода (доступно {max_allowed:.2f} мм)"
            )
            return None, True
        if status == "reduced":
            warnings.append(
                f"Слой '{layer}': {label} уменьшен с {requested:g} до {effective:.2f} мм "
                "для защиты противоположной стенки малого контура"
            )
        tangent = tangent_out if cfg_key == "lead_in" else tangent_in
        return (
            _build_lead(
                "in" if cfg_key == "lead_in" else "out",
                lead_type,
                effective,
                start,
                tangent,
                role,
            ),
            status == "reduced",
        )

    lead_in, reduced_in = prepare("lead_in", "вход (lead-in)")
    lead_out, reduced_out = prepare("lead_out", "выход (lead-out)")
    return lead_in, lead_out, bool(reduced_in or reduced_out)


# ---------------------------------------------------------------------------
# Построение траекторий реза
# ---------------------------------------------------------------------------

def _build_cut_toolpath(
    offline: OffsetPath,
    *,
    role: str,
    layer: str,
    source: str,
    feed: float,
    key: str,
    prefer_corner: bool,
    flatten_tol: float,
    override_fraction: Optional[float],
    thickness_cfg: Dict[str, Any],
    config: Dict[str, Any],
    warnings: List[str],
) -> Optional[Toolpath]:
    """Собрать траекторию одного смещённого контура.

    Точка начала реза задаётся долей длины полного (неразорванного)
    смещённого контура. Это позволяет оператору перенести врезку в любую
    точку периметра и заново рассчитать касательные, lead-in и lead-out.
    """
    base_loop = offline.loop
    if base_loop is None or not base_loop.segments:
        return None

    if override_fraction is None:
        automatic_anchor = choose_anchor_point(base_loop, prefer_corner)
        _, automatic_fraction, _ = pm.loop_nearest_point(base_loop, automatic_anchor)
        lead_fraction = automatic_fraction % 1.0
        anchor = pm.loop_point_at_fraction(base_loop, lead_fraction)
    else:
        lead_fraction = float(override_fraction) % 1.0
        anchor = pm.loop_point_at_fraction(base_loop, lead_fraction)

    # Допуск чуть больше машинного: точка получена интерполяцией по длине
    # дуги и может отличаться от идеальной окружности на 1e-10.
    split = pm.loop_split_at_point(base_loop, anchor, tol=1e-5)
    loop = split if split is not None else base_loop.copy()
    start = pm.loop_start(loop)
    tangent_in = pm.loop_tangent_end(loop)
    tangent_out = pm.loop_tangent_start(loop)

    x0, y0, x1, y1 = pm.loop_bbox(base_loop)
    half_min_dim = 0.5 * min(x1 - x0, y1 - y0)
    eq_radius = min(
        math.sqrt(max(offline.area, 0.0) / math.pi),
        max(half_min_dim, 0.0),
    )
    lead_in, lead_out, reduced = _make_leads(
        start, tangent_in, tangent_out, role, layer, eq_radius,
        thickness_cfg, config, warnings,
    )
    return Toolpath(
        layer=layer,
        role=role,
        feed=feed,
        kind=offline.kind,
        start=start,
        tangent_in=tangent_in,
        tangent_out=tangent_out,
        circle=offline.circle,
        ring=pm.sample_loop(loop, flatten_tol),
        segments=list(loop.segments),
        lead_in=lead_in,
        lead_out=lead_out,
        lead_reduced=reduced,
        source=source,
        key=key,
        base_loop=base_loop,
        lead_fraction=lead_fraction,
        lead_custom=override_fraction is not None,
    )


def build_toolpaths(
    contours_by_role: Dict[str, List[ContourFeature]],
    thickness_cfg: Dict[str, Any],
    config: Dict[str, Any],
    warnings: List[str],
    lead_overrides: Optional[Dict[str, float]] = None,
) -> Dict[str, List[Toolpath]]:
    """Построить траектории реза для ролей ``inner`` и ``outer``.

    Координаты контуров должны быть уже сдвинуты под выбранную привязку 0,0.
    ``lead_overrides`` задаёт для ключей ``inner:0`` / ``outer:0`` ... долю
    длины смещённого контура, с которой должен начинаться рез. Ключи без
    переопределения получают автоматическую точку врезки.
    """
    geo_cfg = config.get("geometry", {})
    half_kerf = float(thickness_cfg["kerf"]) / 2.0
    flatten_tol = float(geo_cfg.get("flatten_tolerance", 0.01))
    feeds = {
        "inner": float(thickness_cfg["feed_inner"]),
        "outer": float(thickness_cfg["feed_outer"]),
    }
    lead_types = (
        str((thickness_cfg.get("lead_in", {}) or {}).get("type", "none")).lower(),
        str((thickness_cfg.get("lead_out", {}) or {}).get("type", "none")).lower(),
    )
    overrides = dict(lead_overrides or {})
    result: Dict[str, List[Toolpath]] = {"inner": [], "outer": []}

    for role in ("inner", "outer"):
        # Касательный вход имеет смысл только в углу контура.
        prefer_corner = role == "outer" and "tangent" in lead_types
        for contour_index, contour in enumerate(contours_by_role.get(role, [])):
            offsets = _offset_contour(contour, role, half_kerf, config, warnings)
            single_part = len(offsets) == 1
            for offset_index, offline in enumerate(offsets):
                # Ключ привязан к исходному контуру (а не к текущему числу
                # траекторий), чтобы ручная врезка не «переехала» на соседний
                # контур, если при смене толщины один из контуров пропал.
                key = (
                    f"{role}:{contour_index}"
                    if single_part
                    else f"{role}:{contour_index}:{offset_index}"
                )
                toolpath = _build_cut_toolpath(
                    offline,
                    role=role,
                    layer=contour.layer,
                    source=contour.source,
                    feed=feeds[role],
                    key=key,
                    prefer_corner=prefer_corner,
                    flatten_tol=flatten_tol,
                    override_fraction=overrides.get(key),
                    thickness_cfg=thickness_cfg,
                    config=config,
                    warnings=warnings,
                )
                if toolpath is not None:
                    result[role].append(toolpath)
    return result
