"""Геометрический движок DFX2G-code.

Отвечает за:
* привязку начала координат (левый нижний угол / центр / как в DXF);
* компенсацию ширины реза ``kerf / 2`` (наружу для внешних контуров, внутрь —
  для отверстий);
* построение безопасного входа (lead-in) и выхода (lead-out) дугой или прямой
  с автоматическим уменьшением длины на малых отверстиях;
* сохранение точной формы контуров (окружности обрабатываются аналитически,
  остальные контуры — с допуском разбиения из config.json, без упрощения в круг).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from shapely.geometry import Polygon
from shapely.geometry.polygon import orient

from dxf_parser import ContourFeature, PointFeature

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
    ring: Ring = field(default_factory=list)  # для polyline: замкнутое кольцо, ring[0] == start
    lead_in: Optional[LeadMove] = None
    lead_out: Optional[LeadMove] = None
    lead_reduced: bool = False
    source: str = ""


@dataclass
class OriginShift:
    mode: str
    dx: float
    dy: float


# ---------------------------------------------------------------------------
# Векторная математика
# ---------------------------------------------------------------------------

def _add(a: Point2D, b: Point2D, k: float = 1.0) -> Point2D:
    return (a[0] + b[0] * k, a[1] + b[1] * k)


def _sub(a: Point2D, b: Point2D) -> Point2D:
    return (a[0] - b[0], a[1] - b[1])


def _norm(v: Point2D) -> Point2D:
    length = math.hypot(v[0], v[1])
    if length <= 1e-12:
        return (0.0, 0.0)
    return (v[0] / length, v[1] / length)


def _rot90(v: Point2D) -> Point2D:
    """Поворот против часовой стрелки на 90°."""
    return (-v[1], v[0])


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


def _normalize_ring_points(points: Sequence[Point2D], eps: float = 1e-9) -> Ring:
    ring: Ring = []
    for x, y in points:
        if not ring or math.hypot(x - ring[-1][0], y - ring[-1][1]) > eps:
            ring.append((float(x), float(y)))
    if len(ring) >= 2 and math.hypot(ring[0][0] - ring[-1][0], ring[0][1] - ring[-1][1]) <= eps:
        ring.pop()
    return ring


def _offset_contour(
    contour: ContourFeature,
    role: str,
    half_kerf: float,
    config: Dict[str, Any],
    warnings: List[str],
) -> List[OffsetPath]:
    geo_cfg = config.get("geometry", {})
    sign = 1.0 if role == "outer" else -1.0
    min_radius = float(geo_cfg.get("min_contour_radius", 0.1))
    quad_segs = int(geo_cfg.get("arc_resolution_segments", 32))
    layer = contour.layer

    if contour.kind == "circle" and contour.circle is not None:
        cx, cy, r = contour.circle
        new_r = r + sign * half_kerf
        if new_r < min_radius:
            warnings.append(
                f"Слой '{layer}': окружность R={r:.3f} мм меньше компенсации реза "
                f"(kerf/2={half_kerf:.3f} мм) — пропущена"
            )
            return []
        return [
            OffsetPath(
                kind="circle",
                circle=(cx, cy, new_r),
                area=math.pi * new_r * new_r,
            )
        ]

    ring = _normalize_ring_points(contour.points)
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
            warnings.append(f"Слой '{layer}': самопересекающийся контур исправить не удалось — пропущен")
            return []
        warnings.append(
            f"Слой '{layer}': самопересекающийся контур автоматически исправлен"
        )
        poly = fixed

    if poly.is_empty or poly.area <= 0:
        warnings.append(f"Слой '{layer}': контур нулевой площади пропущен")
        return []

    try:
        offset = poly.buffer(sign * half_kerf, join_style="round", quad_segs=quad_segs)
    except Exception as exc:
        warnings.append(f"Слой '{layer}': ошибка смещения контура ({exc}) — пропущен")
        return []

    if offset.is_empty:
        warnings.append(
            f"Слой '{layer}': контур меньше компенсации реза (kerf/2={half_kerf:.3f} мм) — пропущен"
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
        warnings.append(f"Слой '{layer}': неожиданный результат смещения ({offset.geom_type}) — пропущен")
        return []

    result: List[OffsetPath] = []
    for geom in geoms:
        if geom.is_empty or geom.area <= 0:
            continue
        if len(getattr(geom, "interiors", [])) > 0:
            warnings.append(
                f"Слой '{layer}': во внутреннем кольце смещения возникло отверстие — "
                "обработан только внешний контур"
            )
        oriented = orient(geom, sign=1.0)  # внешнее кольцо против часовой стрелки
        ring_out = _normalize_ring_points(list(oriented.exterior.coords))
        if len(ring_out) < 3:
            continue
        result.append(OffsetPath(kind="polyline", ring=ring_out, area=float(geom.area)))
    return result


# ---------------------------------------------------------------------------
# Выбор точки старта и построение lead-in / lead-out
# ---------------------------------------------------------------------------

def _anchor_midpoint(ring: Ring) -> Tuple[Ring, Point2D, Point2D, Point2D]:
    """Старт в середине самой длинной прямой стороны кольца."""
    n = len(ring)
    best_i = 0
    best_len = -1.0
    for i in range(n):
        a = ring[i]
        b = ring[(i + 1) % n]
        length = math.hypot(b[0] - a[0], b[1] - a[1])
        if length > best_len:
            best_len = length
            best_i = i
    a = ring[best_i]
    b = ring[(best_i + 1) % n]
    mid = ((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0)
    tangent = _norm(_sub(b, a))
    ordered = [mid] + [ring[(best_i + 1 + k) % n] for k in range(n)]
    return ordered, mid, tangent, tangent


def _anchor_sharpest_corner(ring: Ring) -> Optional[Tuple[Ring, Point2D, Point2D, Point2D]]:
    """Самый острый угол кольца (для касательного входа/выхода наружных контуров)."""
    n = len(ring)
    if n < 3:
        return None
    best_i = None
    best_turn = 0.0
    for i in range(n):
        prev_p = ring[(i - 1) % n]
        cur_p = ring[i]
        next_p = ring[(i + 1) % n]
        v_in = _norm(_sub(cur_p, prev_p))
        v_out = _norm(_sub(next_p, cur_p))
        if v_in == (0.0, 0.0) or v_out == (0.0, 0.0):
            continue
        cross = v_in[0] * v_out[1] - v_in[1] * v_out[0]
        dot = max(-1.0, min(1.0, v_in[0] * v_out[0] + v_in[1] * v_out[1]))
        turn = abs(math.atan2(cross, dot))
        if turn > best_turn:
            best_turn = turn
            best_i = i
    if best_i is None or best_turn < 1e-4:
        return None
    k = best_i
    tangent_in = _norm(_sub(ring[k], ring[(k - 1) % n]))
    tangent_out = _norm(_sub(ring[(k + 1) % n], ring[k]))
    ordered = ring[k:] + ring[:k]
    return ordered, ring[k], tangent_in, tangent_out


def _choose_anchor(
    ring: Ring, prefer_corner: bool
) -> Tuple[Ring, Point2D, Point2D, Point2D]:
    if prefer_corner:
        corner = _anchor_sharpest_corner(ring)
        if corner is not None:
            return corner
    return _anchor_midpoint(ring)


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
    s = 1.0 if role == "inner" else -1.0
    n_left = _rot90(tangent)
    waste_normal = (s * n_left[0], s * n_left[1])  # нормаль в сторону отхода/отходной зоны

    lead_type = lead_type.lower()
    if lead_type == "arc":
        center = _add(start, waste_normal, length)
        if position == "in":
            p_start = _add(_add(start, waste_normal, length), tangent, -length)
            end = start
            return LeadMove("arc", p_start, end, center, "ccw" if s > 0 else "cw")
        p_end = _add(_add(start, waste_normal, length), tangent, length)
        return LeadMove("arc", start, p_end, center, "ccw" if s > 0 else "cw")

    # Прямой (касательный/радиальный) подвод-отвод
    if position == "in":
        if role == "inner":
            p_start = _add(start, waste_normal, length)  # изнутри отверстия
            return LeadMove("line", p_start, start)
        p_start = _add(start, tangent, -length)
        return LeadMove("line", p_start, start)

    if role == "inner":
        p_end = _add(start, waste_normal, length)  # обратно в полость отверстия
        return LeadMove("line", start, p_end)
    p_end = _add(start, tangent, length)
    return LeadMove("line", start, p_end)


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

def build_toolpaths(
    contours_by_role: Dict[str, List[ContourFeature]],
    thickness_cfg: Dict[str, Any],
    config: Dict[str, Any],
    warnings: List[str],
) -> Dict[str, List[Toolpath]]:
    """Построить траектории реза для ролей ``inner`` и ``outer``.

    Координаты контуров должны быть уже сдвинуты под выбранную привязку 0,0.
    """
    half_kerf = float(thickness_cfg["kerf"]) / 2.0
    feeds = {
        "inner": float(thickness_cfg["feed_inner"]),
        "outer": float(thickness_cfg["feed_outer"]),
    }
    result: Dict[str, List[Toolpath]] = {"inner": [], "outer": []}

    for role in ("inner", "outer"):
        for contour in contours_by_role.get(role, []):
            offsets = _offset_contour(contour, role, half_kerf, config, warnings)
            for offline in offsets:
                feed = feeds[role]
                if offline.kind == "circle" and offline.circle is not None:
                    cx, cy, radius = offline.circle
                    start = (cx + radius, cy)
                    tangent = (0.0, 1.0)
                    eq_radius = radius
                    lead_in, lead_out, reduced = _make_leads(
                        start, tangent, tangent, role, contour.layer, eq_radius,
                        thickness_cfg, config, warnings,
                    )
                    result[role].append(
                        Toolpath(
                            layer=contour.layer,
                            role=role,
                            feed=feed,
                            kind="circle",
                            start=start,
                            tangent_in=tangent,
                            tangent_out=tangent,
                            circle=offline.circle,
                            ring=[],
                            lead_in=lead_in,
                            lead_out=lead_out,
                            lead_reduced=reduced,
                            source=contour.source,
                        )
                    )
                    continue

                ring = _normalize_ring_points(offline.ring)
                if len(ring) < 3:
                    warnings.append(
                        f"Слой '{contour.layer}': вырожденный контур смещения пропущен"
                    )
                    continue

                # Для касательного подвода/отвода наружного контура стартуем в углу,
                # чтобы прямая не шла вдоль уже прорезанной стороны.
                lead_types = (
                    str((thickness_cfg.get("lead_in", {}) or {}).get("type", "none")).lower(),
                    str((thickness_cfg.get("lead_out", {}) or {}).get("type", "none")).lower(),
                )
                prefer_corner = role == "outer" and "tangent" in lead_types
                ordered, start, tangent_in, tangent_out = _choose_anchor(ring, prefer_corner)
                # Безопасный радиус: не больше эквивалентного радиуса площади и половины
                # меньшего габарита контура (защита узких пазов/щелей от врезки в стенку).
                xs = [p[0] for p in ring]
                ys = [p[1] for p in ring]
                half_min_dim = 0.5 * min(max(xs) - min(xs), max(ys) - min(ys))
                eq_radius = min(
                    math.sqrt(max(offline.area, 0.0) / math.pi),
                    max(half_min_dim, 0.0),
                )
                lead_in, lead_out, reduced = _make_leads(
                    start, tangent_in, tangent_out, role, contour.layer, eq_radius,
                    thickness_cfg, config, warnings,
                )
                result[role].append(
                    Toolpath(
                        layer=contour.layer,
                        role=role,
                        feed=feed,
                        kind="polyline",
                        start=start,
                        tangent_in=tangent_in,
                        tangent_out=tangent_out,
                        circle=None,
                        ring=ordered,
                        lead_in=lead_in,
                        lead_out=lead_out,
                        lead_reduced=reduced,
                        source=contour.source,
                    )
                )
    return result
