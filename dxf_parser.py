"""Загрузка и разбор плоских чертежей DXF.

Модуль отвечает только за чтение геометрии: инвентаризацию слоёв, извлечение
точек, окружностей и замкнутых контуров, сбор предупреждений. Интерпретация
геометрии под роль слоя (``Кернение`` / ``Внутрь`` / ``Наружу``) выполняется
функцией :func:`interpret_layer`, чтобы оператор мог менять роли без повторного
чтения файла.

Контуры сохраняются как последовательность сегментов :class:`path_model.Line`
и :class:`path_model.Arc`, то есть дуги ``ARC``, окружности ``CIRCLE`` и
скругления ``LWPOLYLINE``/``POLYLINE`` (параметр ``bulge``) **не** превращаются
в ломаную на этапе разбора. Ломаной разворачиваются только ``SPLINE`` и
``ELLIPSE``, для которых дуг в G-коде не существует.
"""

from __future__ import annotations

import math
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import ezdxf
from ezdxf import path as ezdxf_path

import path_model as pm
from path_model import Arc, Line, Loop, Segment

Point2D = Tuple[float, float]
Ring = List[Point2D]


class DxfParseError(Exception):
    """Не удалось прочитать DXF-файл."""


# ---------------------------------------------------------------------------
# Сырые геометрические примитивы, извлечённые из DXF
# ---------------------------------------------------------------------------

@dataclass
class RawPoint:
    x: float
    y: float
    source: str = "POINT"


@dataclass
class RawCircle:
    cx: float
    cy: float
    r: float
    source: str = "CIRCLE"


@dataclass
class RawClosedContour:
    segments: List[Segment]
    source: str = "LWPOLYLINE"

    def loop(self) -> Loop:
        return Loop(list(self.segments))

    def sample(self, tolerance: float) -> Ring:
        return pm.sample_loop(self.loop(), tolerance)

    def bbox(self) -> Tuple[float, float, float, float]:
        return pm.loop_bbox(self.loop())


@dataclass
class RawOpenPath:
    segments: List[Segment]
    source: str = "LINE"

    @property
    def start(self) -> Point2D:
        return pm.seg_start(self.segments[0])

    @property
    def end(self) -> Point2D:
        return pm.seg_end(self.segments[-1])

    def sample(self, tolerance: float) -> Ring:
        points: Ring = []
        for segment in self.segments:
            points.extend(pm.sample_segment(segment, tolerance, skip_first=bool(points)))
        return points


@dataclass
class LayerGeometry:
    name: str
    entity_count: int = 0
    points: List[RawPoint] = field(default_factory=list)
    circles: List[RawCircle] = field(default_factory=list)
    contours: List[RawClosedContour] = field(default_factory=list)
    open_paths: List[RawOpenPath] = field(default_factory=list)
    unsupported: Counter = field(default_factory=Counter)
    warnings: List[str] = field(default_factory=list)


@dataclass
class LayerSummary:
    name: str
    entity_count: int


@dataclass
class ParsedDxf:
    path: str
    layers: List[LayerSummary]
    geometry: "OrderedDict[str, LayerGeometry]"
    warnings: List[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Интерпретация под роль слоя
# ---------------------------------------------------------------------------

@dataclass
class PointFeature:
    layer: str
    x: float
    y: float


@dataclass
class ContourFeature:
    layer: str
    kind: str  # "circle" | "polyline"
    points: Ring = field(default_factory=list)  # сэмплированная ломаная (для отчётов)
    circle: Optional[Tuple[float, float, float]] = None  # (cx, cy, r)
    loop: Optional[Loop] = None  # точное представление контура
    source: str = ""

    def bbox(self) -> Tuple[float, float, float, float]:
        if self.kind == "circle" and self.circle is not None:
            cx, cy, r = self.circle
            return (cx - r, cy - r, cx + r, cy + r)
        if self.loop is not None and self.loop.segments:
            return pm.loop_bbox(self.loop)
        xs = [p[0] for p in self.points]
        ys = [p[1] for p in self.points]
        return (min(xs), min(ys), max(xs), max(ys))


def _dist(a: Point2D, b: Point2D) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _dedupe_consecutive(points: Sequence[Point2D], eps: float = 1e-9) -> List[Point2D]:
    result: List[Point2D] = []
    for x, y in points:
        if not result or _dist(result[-1], (x, y)) > eps:
            result.append((x, y))
    return result


def _normalize_ring(points: Sequence[Point2D], close_tol: float = 1e-6) -> Optional[Ring]:
    """Убрать повтор первой точки в конце и вырожденные вершины."""
    ring = _dedupe_consecutive(points)
    if len(ring) >= 2 and _dist(ring[0], ring[-1]) <= close_tol:
        ring = ring[:-1]
    if len(ring) >= 3 and _dist(ring[0], ring[-1]) <= close_tol:
        ring = ring[:-1]
    if len(ring) < 3:
        return None
    area2 = 0.0
    for i in range(len(ring)):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % len(ring)]
        area2 += x1 * y2 - x2 * y1
    if abs(area2) < 1e-9:
        return None
    return ring


def _to_2d(points: Iterable[Any]) -> List[Point2D]:
    result = []
    for pt in points:
        result.append((float(pt[0]), float(pt[1])))
    return result


def _flatten_entity(entity: Any, tolerance: float) -> List[Point2D]:
    """Развернуть сущность в ломаную с заданным допуском (мм).

    Используется только для сущностей без дугового эквивалента в G-коде
    (``SPLINE``, ``ELLIPSE``) и как аварийный запасной вариант.
    """
    etype = entity.dxftype()
    if etype in ("ARC", "LINE"):
        try:
            return _dedupe_consecutive(_to_2d(entity.flattening(tolerance)))
        except Exception:
            pass
    if etype in ("LWPOLYLINE", "POLYLINE"):
        try:
            pts: List[Point2D] = []
            for child in entity.virtual_entities():
                child_pts = _flatten_entity(child, tolerance)
                if not child_pts:
                    continue
                if pts and _dist(pts[-1], child_pts[0]) <= 1e-9:
                    child_pts = child_pts[1:]
                pts.extend(child_pts)
            if pts:
                return _dedupe_consecutive(pts)
        except Exception:
            pass
    p = ezdxf_path.make_path(entity)
    pts = _to_2d(p.flattening(tolerance, segments=4))
    return _dedupe_consecutive(pts)


def _segments_from_entity(entity: Any, tolerance: float) -> List[Segment]:
    """Извлечь сегменты (отрезки/дуги) одной сущности DXF."""
    etype = entity.dxftype()

    if etype == "LINE":
        start = entity.dxf.start
        end = entity.dxf.end
        return [Line((float(start.x), float(start.y)), (float(end.x), float(end.y)))]

    if etype == "ARC":
        center = entity.dxf.center
        radius = float(entity.dxf.radius)
        if radius <= 0:
            return []
        start_angle = math.radians(float(entity.dxf.start_angle))
        end_angle = math.radians(float(entity.dxf.end_angle))
        sweep = (end_angle - start_angle) % pm.TAU
        if sweep <= 1e-12:
            sweep = pm.TAU
        return [Arc((float(center.x), float(center.y)), radius, start_angle, sweep)]

    if etype in ("LWPOLYLINE", "POLYLINE"):
        # virtual_entities() уже разворачивает bulge-дуги в настоящие ARC,
        # поэтому скругления полилиний сохраняются как дуги.
        segments: List[Segment] = []
        for child in entity.virtual_entities():
            segments.extend(_segments_from_entity(child, tolerance))
        return segments

    if etype in ("SPLINE", "ELLIPSE"):
        points = _flatten_entity(entity, tolerance)
        return [Line(points[i], points[i + 1]) for i in range(len(points) - 1)]

    return []


def _path_midpoint(points: Sequence[Point2D]) -> Point2D:
    """Точка на середине длины ломаной."""
    if len(points) == 1:
        return points[0]
    total = 0.0
    segments = []
    for i in range(len(points) - 1):
        length = _dist(points[i], points[i + 1])
        segments.append(length)
        total += length
    if total <= 0:
        return points[0]
    half = total / 2.0
    acc = 0.0
    for i, length in enumerate(segments):
        if acc + length >= half and length > 0:
            t = (half - acc) / length
            x1, y1 = points[i]
            x2, y2 = points[i + 1]
            return (x1 + (x2 - x1) * t, y1 + (y2 - y1) * t)
        acc += length
    return points[-1]


def _ring_centroid(ring: Sequence[Point2D]) -> Point2D:
    """Центроид замкнутого кольца (через shapely, с запасным вариантом)."""
    try:
        from shapely.geometry import Polygon

        poly = Polygon(ring)
        if not poly.is_valid:
            poly = poly.buffer(0)
        if not poly.is_empty and poly.area > 0:
            c = poly.centroid
            return (float(c.x), float(c.y))
    except Exception:
        pass
    xs = [p[0] for p in ring]
    ys = [p[1] for p in ring]
    return (sum(xs) / len(xs), sum(ys) / len(ys))


def _chain_paths(
    paths: Sequence[RawOpenPath], tolerance: float
) -> Tuple[List[RawClosedContour], List[RawOpenPath]]:
    """Склеить одиночные LINE/ARC в замкнутые контуры или длинные цепочки."""
    work = [RawOpenPath(list(p.segments), p.source) for p in paths if p.segments]
    used = [False] * len(work)
    closed: List[RawClosedContour] = []
    open_result: List[RawOpenPath] = []

    for i in range(len(work)):
        if used[i]:
            continue
        used[i] = True
        chain: List[Segment] = list(work[i].segments)
        source = work[i].source
        changed = True
        while changed:
            changed = False
            for j in range(len(work)):
                if used[j]:
                    continue
                segments = work[j].segments
                chain_start = pm.seg_start(chain[0])
                chain_end = pm.seg_end(chain[-1])
                path_start = pm.seg_start(segments[0])
                path_end = pm.seg_end(segments[-1])
                if _dist(chain_end, path_start) <= tolerance:
                    chain.extend(segments)
                    used[j] = True
                    changed = True
                elif _dist(chain_end, path_end) <= tolerance:
                    chain.extend([pm.seg_reverse(s) for s in reversed(segments)])
                    used[j] = True
                    changed = True
                elif _dist(chain_start, path_end) <= tolerance:
                    chain = list(segments) + chain
                    used[j] = True
                    changed = True
                elif _dist(chain_start, path_start) <= tolerance:
                    chain = [pm.seg_reverse(s) for s in reversed(segments)] + chain
                    used[j] = True
                    changed = True
                if changed:
                    break

        is_closed = len(chain) >= 2 and _dist(
            pm.seg_start(chain[0]), pm.seg_end(chain[-1])
        ) <= tolerance
        if is_closed:
            loop = pm.close_loop(Loop(chain), max(tolerance, 1e-6))
            if loop is not None and abs(pm.loop_signed_area(loop)) > 1e-9:
                closed.append(RawClosedContour(list(loop.segments), source))
                continue
        open_result.append(RawOpenPath(chain, source))
    return closed, open_result


# ---------------------------------------------------------------------------
# Разбор сущностей DXF
# ---------------------------------------------------------------------------

_SUPPORTED_TYPES = {
    "POINT", "CIRCLE", "ARC", "LINE", "LWPOLYLINE", "POLYLINE",
    "SPLINE", "ELLIPSE", "INSERT",
}


def _add_closed_or_open(
    layer_geom: LayerGeometry,
    segments: List[Segment],
    source: str,
    closed: bool,
    chain_tol: float,
) -> None:
    if not segments:
        layer_geom.warnings.append(
            f"Слой '{layer_geom.name}': вырожденная сущность {source} пропущена"
        )
        return
    closes_itself = len(segments) >= 2 and _dist(
        pm.seg_start(segments[0]), pm.seg_end(segments[-1])
    ) <= chain_tol
    if closed or closes_itself:
        loop = pm.close_loop(Loop(list(segments)), max(chain_tol, 1e-6))
        if loop is None or abs(pm.loop_signed_area(loop)) <= 1e-9:
            layer_geom.warnings.append(
                f"Слой '{layer_geom.name}': вырожденный замкнутый контур {source} пропущен"
            )
        else:
            layer_geom.contours.append(RawClosedContour(list(loop.segments), source))
    else:
        layer_geom.open_paths.append(RawOpenPath(list(segments), source))


def _process_entity(
    entity: Any,
    layer_name: str,
    layer_geom: LayerGeometry,
    config: Dict[str, Any],
    depth: int = 0,
) -> None:
    geo_cfg = config.get("geometry", {})
    flatten_tol = float(geo_cfg.get("flatten_tolerance", 0.01))
    chain_tol = float(geo_cfg.get("chain_tolerance", 0.05))

    etype = entity.dxftype()

    if etype == "INSERT":
        # Точка вставки полезна для слоя Кернение; содержимое блока разворачиваем
        # для контуров, чтобы поддержать детали/маркеры, нарисованные блоками.
        try:
            ins = entity.dxf.insert
            layer_geom.points.append(RawPoint(float(ins.x), float(ins.y), "INSERT"))
        except Exception:
            pass
        if depth > 8:
            layer_geom.unsupported["INSERT(вложенность)"] += 1
            return
        try:
            children = list(entity.virtual_entities())
        except Exception:
            layer_geom.unsupported["INSERT"] += 1
            return
        for child in children:
            _process_entity(child, layer_name, layer_geom, config, depth + 1)
        return

    if etype not in _SUPPORTED_TYPES:
        layer_geom.unsupported[etype] += 1
        return

    try:
        if etype == "POINT":
            loc = entity.dxf.location
            layer_geom.points.append(RawPoint(float(loc.x), float(loc.y), "POINT"))
            return

        if etype == "CIRCLE":
            center = entity.dxf.center
            radius = float(entity.dxf.radius)
            if radius <= 0:
                layer_geom.warnings.append(
                    f"Слой '{layer_name}': окружность с нулевым радиусом пропущена"
                )
                return
            layer_geom.circles.append(
                RawCircle(float(center.x), float(center.y), radius, "CIRCLE")
            )
            return

        if etype in ("LWPOLYLINE", "POLYLINE"):
            closed = bool(
                entity.closed if etype == "LWPOLYLINE" else entity.is_closed
            )
            segments = _segments_from_entity(entity, flatten_tol)
            _add_closed_or_open(layer_geom, segments, etype, closed, chain_tol)
            return

        if etype == "ELLIPSE":
            start = float(entity.dxf.start_param)
            end = float(entity.dxf.end_param)
            full = abs((end - start) % (2.0 * math.pi)) < 1e-6
            segments = _segments_from_entity(entity, flatten_tol)
            _add_closed_or_open(layer_geom, segments, "ELLIPSE", full, chain_tol)
            return

        if etype in ("LINE", "ARC", "SPLINE"):
            segments = _segments_from_entity(entity, flatten_tol)
            _add_closed_or_open(layer_geom, segments, etype, False, chain_tol)
            return

    except Exception as exc:  # повреждённая сущность не должна ронять приложение
        layer_geom.warnings.append(
            f"Слой '{layer_name}': сущность {etype} не обработана ({exc})"
        )
        layer_geom.unsupported[etype] += 1


def load_dxf(dxf_path: str | Path, config: Dict[str, Any]) -> ParsedDxf:
    """Прочитать DXF и вернуть инвентаризацию слоёв и сырую геометрию."""
    path = Path(dxf_path).expanduser()
    if not path.exists():
        raise DxfParseError(f"Файл DXF не найден: {path}")
    if path.suffix.lower() != ".dxf":
        raise DxfParseError(f"Ожидается файл с расширением .dxf: {path.name}")

    try:
        doc = ezdxf.readfile(str(path))
    except Exception as exc:
        raise DxfParseError(f"Не удалось прочитать DXF {path.name}: {exc}") from exc

    msp = doc.modelspace()
    layer_names: List[str] = []
    for layer in doc.layers:
        layer_names.append(layer.dxf.name)

    counts: Counter = Counter()
    geometry: "OrderedDict[str, LayerGeometry]" = OrderedDict()
    for name in layer_names:
        geometry[name] = LayerGeometry(name=name)

    entities = list(msp)
    for entity in entities:
        layer_name = str(entity.dxf.get("layer", "0") or "0")
        counts[layer_name] += 1
        if layer_name not in geometry:
            geometry[layer_name] = LayerGeometry(name=layer_name)
        _process_entity(entity, layer_name, geometry[layer_name], config)

    # Склейка одиночных LINE/ARC в замкнутые контуры (и длинные открытые цепочки)
    chain_tol = float(config.get("geometry", {}).get("chain_tolerance", 0.05))
    for name, geom in geometry.items():
        if geom.open_paths:
            closed, remaining = _chain_paths(geom.open_paths, chain_tol)
            geom.contours.extend(closed)
            geom.open_paths = remaining

    layers: List[LayerSummary] = []
    for name, geom in geometry.items():
        geom.entity_count = int(counts.get(name, 0))
        layers.append(LayerSummary(name=name, entity_count=geom.entity_count))

    warnings: List[str] = []
    if not entities:
        warnings.append("В модель-пространстве DXF нет графических сущностей")

    return ParsedDxf(path=str(path), layers=layers, geometry=geometry, warnings=warnings)


# ---------------------------------------------------------------------------
# Интерпретация слоя под роль
# ---------------------------------------------------------------------------

def interpret_layer(
    layer_geom: LayerGeometry,
    role: str,
    config: Dict[str, Any],
) -> Tuple[List[PointFeature], List[ContourFeature], List[str]]:
    """Извлечь точки и/или контуры слоя согласно выбранной роли.

    Роли: ``drill`` (Кернение), ``inner`` (Внутрь), ``outer`` (Наружу), ``none``.
    """
    points: List[PointFeature] = []
    contours: List[ContourFeature] = []
    warnings: List[str] = list(layer_geom.warnings)
    name = layer_geom.name
    flatten_tol = float(config.get("geometry", {}).get("flatten_tolerance", 0.01))

    if layer_geom.unsupported and role != "none":
        details = ", ".join(f"{k} ({v})" for k, v in sorted(layer_geom.unsupported.items()))
        warnings.append(f"Слой '{name}': неподдерживаемые сущности пропущены: {details}")

    if role == "none":
        return points, contours, warnings

    if layer_geom.entity_count == 0:
        warnings.append(f"Слой '{name}' пуст — пропущен")
        return points, contours, warnings

    if role == "drill":
        dedupe_tol = float(config.get("drill", {}).get("point_dedupe_tolerance", 0.5))
        raw_points: List[Point2D] = []
        for rp in layer_geom.points:
            raw_points.append((rp.x, rp.y))
        for rc in layer_geom.circles:
            raw_points.append((rc.cx, rc.cy))
        for cont in layer_geom.contours:
            raw_points.append(_ring_centroid(cont.sample(flatten_tol)))
        for op in layer_geom.open_paths:
            raw_points.append(_path_midpoint(op.sample(flatten_tol)))

        # дедупликация через пространственную сетку (без ограничения на число точек)
        cell = max(dedupe_tol, 1e-6)
        buckets: Dict[Tuple[int, int], List[Point2D]] = {}
        unique: List[Point2D] = []
        for x, y in raw_points:
            gx = int(math.floor(x / cell))
            gy = int(math.floor(y / cell))
            duplicate = False
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for ux, uy in buckets.get((gx + dx, gy + dy), []):
                        if math.hypot(x - ux, y - uy) <= dedupe_tol:
                            duplicate = True
                            break
                    if duplicate:
                        break
                if duplicate:
                    break
            if not duplicate:
                buckets.setdefault((gx, gy), []).append((x, y))
                unique.append((x, y))
        for x, y in unique:
            points.append(PointFeature(layer=name, x=float(x), y=float(y)))
        return points, contours, warnings

    if role in ("inner", "outer"):
        for rc in layer_geom.circles:
            contours.append(
                ContourFeature(
                    layer=name,
                    kind="circle",
                    circle=(rc.cx, rc.cy, rc.r),
                    source=rc.source,
                )
            )
        for cont in layer_geom.contours:
            loop = cont.loop()
            contours.append(
                ContourFeature(
                    layer=name,
                    kind="polyline",
                    points=pm.sample_loop(loop, flatten_tol),
                    loop=loop,
                    source=cont.source,
                )
            )
        for op in layer_geom.open_paths:
            points_count = len(op.sample(flatten_tol))
            warnings.append(
                f"Слой '{name}': незамкнутый контур ({op.source}, {points_count} точек) пропущен"
            )
        return points, contours, warnings

    warnings.append(f"Слой '{name}': неизвестная роль {role!r} — слой пропущен")
    return points, contours, warnings