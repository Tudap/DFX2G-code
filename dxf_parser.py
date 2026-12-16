"""Загрузка и разбор плоских чертежей DXF.

Модуль отвечает только за чтение геометрии: инвентаризацию слоёв, извлечение
точек, окружностей, замкнутых контуров и сбор предупреждений. Интерпретация
геометрии под роль слоя (``Кернение`` / ``Внутрь`` / ``Наружу``) выполняется
функцией :func:`interpret_layer`, чтобы оператор мог менять роли без повторного
чтения файла.
"""

from __future__ import annotations

import math
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import ezdxf
from ezdxf import path as ezdxf_path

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
    points: Ring
    source: str = "LWPOLYLINE"


@dataclass
class RawOpenPath:
    points: List[Point2D]
    source: str = "LINE"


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
    points: Ring = field(default_factory=list)  # замкнутое кольцо без повтора первой точки
    circle: Optional[Tuple[float, float, float]] = None  # (cx, cy, r)
    source: str = ""

    def bbox(self) -> Tuple[float, float, float, float]:
        if self.kind == "circle" and self.circle is not None:
            cx, cy, r = self.circle
            return (cx - r, cy - r, cx + r, cy + r)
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
    # убрать повтор первой точки, если он встретился внутри из-за стыковки
    if len(ring) >= 3 and _dist(ring[0], ring[-1]) <= close_tol:
        ring = ring[:-1]
    if len(ring) < 3:
        return None
    # площадь кольца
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
    """Развернуть сущность в ломаную с заданным допуском (мм)."""
    p = ezdxf_path.make_path(entity)
    pts = _to_2d(p.flattening(tolerance, segments=4))
    return _dedupe_consecutive(pts)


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


def _chain_open_paths(
    paths: Sequence[RawOpenPath], tolerance: float
) -> Tuple[List[RawClosedContour], List[RawOpenPath]]:
    """Склеить одиночные LINE/ARC/SPLINE в замкнутые контуры или длинные цепочки."""
    work = [RawOpenPath(list(p.points), p.source) for p in paths if len(p.points) >= 2]
    used = [False] * len(work)
    closed: List[RawClosedContour] = []
    open_result: List[RawOpenPath] = []

    for i in range(len(work)):
        if used[i]:
            continue
        used[i] = True
        chain: List[Point2D] = list(work[i].points)
        source = work[i].source
        changed = True
        while changed:
            changed = False
            for j in range(len(work)):
                if used[j]:
                    continue
                pts = work[j].points
                if _dist(chain[-1], pts[0]) <= tolerance:
                    chain.extend(pts[1:])
                    used[j] = True
                    changed = True
                elif _dist(chain[-1], pts[-1]) <= tolerance:
                    chain.extend(reversed(pts[:-1]))
                    used[j] = True
                    changed = True
                elif _dist(chain[0], pts[-1]) <= tolerance:
                    chain = list(pts[:-1]) + chain
                    used[j] = True
                    changed = True
                elif _dist(chain[0], pts[0]) <= tolerance:
                    chain = list(reversed(pts))[:-1] + chain
                    used[j] = True
                    changed = True
                if changed:
                    break

        # повторная зачистка после склейки
        chain = _dedupe_consecutive(chain)
        is_closed = (
            len(chain) >= 3
            and _dist(chain[0], chain[-1]) <= tolerance
        )
        if is_closed:
            ring = _normalize_ring(chain, close_tol=max(tolerance, 1e-6))
            if ring is not None:
                closed.append(RawClosedContour(ring, source))
            else:
                open_result.append(RawOpenPath(chain, source))
        else:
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
    points: List[Point2D],
    source: str,
    closed: bool,
    chain_tol: float,
) -> None:
    if len(points) < 2:
        layer_geom.warnings.append(
            f"Слой '{layer_geom.name}': вырожденная сущность {source} пропущена"
        )
        return
    if closed or (len(points) >= 3 and _dist(points[0], points[-1]) <= chain_tol):
        ring = _normalize_ring(points, close_tol=max(chain_tol, 1e-6))
        if ring is None:
            layer_geom.warnings.append(
                f"Слой '{layer_geom.name}': вырожденный замкнутый контур {source} пропущен"
            )
        else:
            layer_geom.contours.append(RawClosedContour(ring, source))
    else:
        layer_geom.open_paths.append(RawOpenPath(points, source))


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
            layer_geom.circles.append(RawCircle(float(center.x), float(center.y), radius, "CIRCLE"))
            return

        if etype == "LWPOLYLINE":
            pts = _flatten_entity(entity, flatten_tol)
            closed = bool(entity.closed)
            _add_closed_or_open(layer_geom, pts, "LWPOLYLINE", closed, chain_tol)
            return

        if etype == "POLYLINE":
            pts = _flatten_entity(entity, flatten_tol)
            closed = bool(entity.is_closed)
            _add_closed_or_open(layer_geom, pts, "POLYLINE", closed, chain_tol)
            return

        if etype == "SPLINE":
            pts = _flatten_entity(entity, flatten_tol)
            closed = bool(getattr(entity, "closed", False))
            _add_closed_or_open(layer_geom, pts, "SPLINE", closed, chain_tol)
            return

        if etype == "ELLIPSE":
            pts = _flatten_entity(entity, flatten_tol)
            start = float(entity.dxf.start_param)
            end = float(entity.dxf.end_param)
            full = abs((end - start) % (2.0 * math.pi)) < 1e-6
            _add_closed_or_open(layer_geom, pts, "ELLIPSE", full, chain_tol)
            return

        if etype in ("LINE", "ARC"):
            pts = _flatten_entity(entity, flatten_tol)
            _add_closed_or_open(layer_geom, pts, etype, False, chain_tol)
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
            closed, remaining = _chain_open_paths(geom.open_paths, chain_tol)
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
            raw_points.append(_ring_centroid(cont.points))
        for op in layer_geom.open_paths:
            raw_points.append(_path_midpoint(op.points))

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
                    layer=name, kind="circle", circle=(rc.cx, rc.cy, rc.r), source=rc.source
                )
            )
        for cont in layer_geom.contours:
            contours.append(
                ContourFeature(
                    layer=name,
                    kind="polyline",
                    points=list(cont.points),
                    source=cont.source,
                )
            )
        for op in layer_geom.open_paths:
            warnings.append(
                f"Слой '{name}': незамкнутый контур ({op.source}, {len(op.points)} точек) пропущен"
            )
        return points, contours, warnings

    warnings.append(f"Слой '{name}': неизвестная роль {role!r} — слой пропущен")
    return points, contours, warnings
