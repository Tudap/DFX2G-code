"""Модель контура из прямых участков и дуг.

Зачем нужен отдельный модуль: чтобы дуги DXF (``ARC``, ``CIRCLE``, скругления
``LWPOLYLINE``/``POLYLINE`` через ``bulge``) не превращались в ломаную
``G01``, контур хранится как список сегментов :class:`Line` и :class:`Arc`.
Это позволяет:

* выполнять смещение на ``kerf / 2`` **аналитически** — отрезки переносятся
  по нормали, радиус дуги меняется на ``±kerf/2`` при сохранении центра,
  а на выпуклых стыках вставляется дуга-скругление радиуса ``kerf/2``
  (аналог ``join_style="round"`` в shapely, но без потери дуг);
* выводить дуги в G-код командами ``G02``/``G03`` с параметрами ``I``/``J``;
* менять направление обхода (``Внутрь`` — по часовой стрелке, ``Наружу`` —
  против часовой) и начинать траекторию в произвольной точке контура.

Соглашения:

* :class:`Arc` всегда хранит ``start_angle`` и **знаковый** ``sweep``
  (положительный — против часовой стрелки, отрицательный — по часовой).
  Полная окружность — ``|sweep| == 2π``.
* Прямые участки не имеют собственного направления: оно вычисляется из
  ``start``/``end``.
* :class:`Loop` — замкнутый контур; сегменты идут в порядке обхода, конец
  каждого совпадает с началом следующего.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Iterator, List, Optional, Tuple, Union

Point2D = Tuple[float, float]

TAU = 2.0 * math.pi
EPS = 1e-9
JOIN_TOL = 1e-7

#: Максимальное удаление точки подрезки от вершины, в долях от смещения.
TRIM_DISTANCE_FACTOR = 25.0


# ---------------------------------------------------------------------------
# Векторная математика
# ---------------------------------------------------------------------------

def _sub(a: Point2D, b: Point2D) -> Point2D:
    return (a[0] - b[0], a[1] - b[1])


def _add(a: Point2D, b: Point2D, k: float = 1.0) -> Point2D:
    return (a[0] + b[0] * k, a[1] + b[1] * k)


def _dot(a: Point2D, b: Point2D) -> float:
    return a[0] * b[0] + a[1] * b[1]


def _cross(a: Point2D, b: Point2D) -> float:
    return a[0] * b[1] - a[1] * b[0]


def _norm(a: Point2D) -> float:
    return math.hypot(a[0], a[1])


def _unit(a: Point2D) -> Point2D:
    length = _norm(a)
    if length <= 1e-15:
        return (0.0, 0.0)
    return (a[0] / length, a[1] / length)


def _rot_cw(v: Point2D) -> Point2D:
    """Поворот на 90° по часовой стрелке (нормаль вправо по ходу)."""
    return (v[1], -v[0])


def _rot_ccw(v: Point2D) -> Point2D:
    """Поворот на 90° против часовой стрелки (нормаль влево по ходу)."""
    return (-v[1], v[0])


def _angle_of(v: Point2D) -> float:
    return math.atan2(v[1], v[0])


def _dist(a: Point2D, b: Point2D) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


# ---------------------------------------------------------------------------
# Сегменты
# ---------------------------------------------------------------------------

@dataclass
class Line:
    """Прямой участок контура."""

    start: Point2D
    end: Point2D
    kind: str = field(default="line", init=False)

    @property
    def length(self) -> float:
        return _dist(self.start, self.end)

    def point_at(self, t: float) -> Point2D:
        return _add(self.start, _sub(self.end, self.start), float(t))

    def tangent_start(self) -> Point2D:
        return _unit(_sub(self.end, self.start))

    def tangent_end(self) -> Point2D:
        return _unit(_sub(self.end, self.start))

    def mirrored(self) -> "Line":
        return Line(self.end, self.start)

    def translated(self, dx: float, dy: float) -> "Line":
        return Line(
            (self.start[0] + dx, self.start[1] + dy),
            (self.end[0] + dx, self.end[1] + dy),
        )

    def bbox(self) -> Tuple[float, float, float, float]:
        return (
            min(self.start[0], self.end[0]),
            min(self.start[1], self.end[1]),
            max(self.start[0], self.end[0]),
            max(self.start[1], self.end[1]),
        )


@dataclass
class Arc:
    """Дуга окружности.

    ``sweep > 0`` — обход против часовой стрелки, ``sweep < 0`` — по часовой.
    ``|sweep| == 2π`` — полная окружность.
    """

    center: Point2D
    radius: float
    start_angle: float
    sweep: float
    kind: str = field(default="arc", init=False)

    # -- основные свойства -------------------------------------------------

    @property
    def end_angle(self) -> float:
        return self.start_angle + self.sweep

    @property
    def is_full(self) -> bool:
        return abs(abs(self.sweep) - TAU) <= 1e-9

    @property
    def ccw(self) -> bool:
        return self.sweep > 0

    @property
    def length(self) -> float:
        return abs(self.sweep) * self.radius

    def point_at_angle(self, angle: float) -> Point2D:
        return (
            self.center[0] + self.radius * math.cos(angle),
            self.center[1] + self.radius * math.sin(angle),
        )

    def start_point(self) -> Point2D:
        return self.point_at_angle(self.start_angle)

    def end_point(self) -> Point2D:
        return self.point_at_angle(self.end_angle)

    def point_at(self, t: float) -> Point2D:
        return self.point_at_angle(self.start_angle + self.sweep * float(t))

    def tangents(self, angle: float) -> Point2D:
        """Единичный вектор движения в точке с углом ``angle``."""
        if self.sweep > 0:
            return (-math.sin(angle), math.cos(angle))
        return (math.sin(angle), -math.cos(angle))

    def tangent_start(self) -> Point2D:
        return self.tangents(self.start_angle)

    def tangent_end(self) -> Point2D:
        return self.tangents(self.end_angle)

    def contains_angle(self, angle: float, tol: float = 1e-9) -> bool:
        if self.is_full:
            return True
        if self.sweep > 0:
            return ((angle - self.start_angle) % TAU) <= self.sweep + tol
        return ((self.start_angle - angle) % TAU) <= -self.sweep + tol

    # -- преобразования ----------------------------------------------------

    def mirrored(self) -> "Arc":
        return Arc(self.center, self.radius, self.end_angle, -self.sweep)

    def translated(self, dx: float, dy: float) -> "Arc":
        return Arc(
            (self.center[0] + dx, self.center[1] + dy),
            self.radius,
            self.start_angle,
            self.sweep,
        )

    def with_start(self, point: Point2D) -> "Arc":
        """Дуга с тем же концом и центром, но начинающаяся в ``point``."""
        angle = _angle_of(_sub(point, self.center))
        end = self.end_angle
        if self.sweep > 0:
            sweep = (end - angle) % TAU
        else:
            sweep = -((angle - end) % TAU)
        if abs(sweep) < EPS:
            sweep = TAU if self.sweep > 0 else -TAU
        return Arc(self.center, self.radius, angle, sweep)

    def with_end(self, point: Point2D) -> "Arc":
        """Дуга с тем же началом и центром, но заканчивающаяся в ``point``."""
        angle = _angle_of(_sub(point, self.center))
        if self.sweep > 0:
            sweep = (angle - self.start_angle) % TAU
        else:
            sweep = -((self.start_angle - angle) % TAU)
        if abs(sweep) < EPS:
            sweep = TAU if self.sweep > 0 else -TAU
        return Arc(self.center, self.radius, self.start_angle, sweep)

    def bbox(self) -> Tuple[float, float, float, float]:
        points = [self.start_point(), self.end_point()]
        for angle in (0.0, math.pi / 2.0, math.pi, 3.0 * math.pi / 2.0):
            if self.contains_angle(angle):
                points.append(self.point_at_angle(angle))
        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        return (min(xs), min(ys), max(xs), max(ys))


Segment = Union[Line, Arc]


# ---------------------------------------------------------------------------
# Общие операции над сегментами
# ---------------------------------------------------------------------------

def seg_start(segment: Segment) -> Point2D:
    return segment.start_point() if isinstance(segment, Arc) else segment.start


def seg_end(segment: Segment) -> Point2D:
    return segment.end_point() if isinstance(segment, Arc) else segment.end


def seg_tangent_start(segment: Segment) -> Point2D:
    return segment.tangent_start()


def seg_tangent_end(segment: Segment) -> Point2D:
    return segment.tangent_end()


def seg_reverse(segment: Segment) -> Segment:
    return segment.mirrored()


def seg_length(segment: Segment) -> float:
    return segment.length


def replace_end(segment: Segment, point: Point2D) -> Segment:
    if isinstance(segment, Arc):
        return segment.with_end(point)
    return Line(segment.start, point)


def replace_start(segment: Segment, point: Point2D) -> Segment:
    if isinstance(segment, Arc):
        return segment.with_start(point)
    return Line(point, segment.end)


def seg_bbox(segment: Segment) -> Tuple[float, float, float, float]:
    return segment.bbox()


# ---------------------------------------------------------------------------
# Замкнутый контур
# ---------------------------------------------------------------------------

@dataclass
class Loop:
    """Замкнутый контур из сегментов (порядок = порядок обхода)."""

    segments: List[Segment] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.segments)

    def __len__(self) -> int:
        return len(self.segments)

    def __iter__(self) -> Iterator[Segment]:
        return iter(self.segments)

    def copy(self) -> "Loop":
        return Loop(list(self.segments))

    def start_point(self) -> Point2D:
        return seg_start(self.segments[0])

    def end_point(self) -> Point2D:
        return seg_end(self.segments[-1])

    def reversed(self) -> "Loop":
        return Loop([seg_reverse(s) for s in reversed(self.segments)])

    def translated(self, dx: float, dy: float) -> "Loop":
        return Loop([s.translated(dx, dy) for s in self.segments])


# ---------------------------------------------------------------------------
# Свойства контура
# ---------------------------------------------------------------------------

def loop_signed_area(loop: Loop) -> float:
    """Точная площадь контура по формуле Грина (положительная — против часовой)."""
    total = 0.0
    for segment in loop.segments:
        if isinstance(segment, Line):
            total += 0.5 * (
                segment.start[0] * segment.end[1] - segment.end[0] * segment.start[1]
            )
        else:
            a0 = segment.start_angle
            a1 = segment.start_angle + segment.sweep
            cx, cy = segment.center
            r = segment.radius
            total += 0.5 * (
                r * r * segment.sweep
                + r * (cx * (math.sin(a1) - math.sin(a0))
                       - cy * (math.cos(a1) - math.cos(a0)))
            )
    return total


def loop_area(loop: Loop) -> float:
    return abs(loop_signed_area(loop))


def loop_is_ccw(loop: Loop) -> bool:
    return loop_signed_area(loop) > 0.0


def loop_oriented(loop: Loop, ccw: bool) -> Loop:
    if loop_is_ccw(loop) == bool(ccw):
        return loop.copy()
    return loop.reversed()


def loop_length(loop: Loop) -> float:
    return sum(seg_length(s) for s in loop.segments)


def loop_bbox(loop: Loop) -> Tuple[float, float, float, float]:
    if not loop.segments:
        return (0.0, 0.0, 0.0, 0.0)
    boxes = [seg_bbox(s) for s in loop.segments]
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )


def loop_tangent_start(loop: Loop) -> Point2D:
    return seg_tangent_start(loop.segments[0])


def loop_tangent_end(loop: Loop) -> Point2D:
    return seg_tangent_end(loop.segments[-1])


def loop_start(loop: Loop) -> Point2D:
    return loop.start_point()


def loop_end(loop: Loop) -> Point2D:
    return loop.end_point()


def _arc_steps(radius: float, sweep: float, tolerance: float) -> int:
    if radius <= 0.0:
        return 1
    if tolerance <= 0.0 or tolerance >= radius:
        step = math.pi / 2.0
    else:
        step = 2.0 * math.acos(max(-1.0, 1.0 - tolerance / radius))
        if step <= 1e-6:
            step = math.pi / 2.0
    return max(1, int(math.ceil(abs(sweep) / step)))


def sample_segment(
    segment: Segment, tolerance: float = 0.05, skip_first: bool = False
) -> List[Point2D]:
    """Точки на сегменте с заданным допуском (для предпросмотра и проверок)."""
    if isinstance(segment, Line):
        points = [segment.start, segment.end]
    else:
        steps = _arc_steps(segment.radius, segment.sweep, tolerance)
        points = [
            segment.point_at(k / steps) for k in range(steps + 1)
        ]
    if skip_first:
        return points[1:]
    return points


def sample_loop(loop: Loop, tolerance: float = 0.05) -> List[Point2D]:
    """Замкнутый контур в виде ломаной (первая точка не повторяется)."""
    points: List[Point2D] = []
    for segment in loop.segments:
        points.extend(sample_segment(segment, tolerance, skip_first=bool(points)))
    if len(points) >= 2 and _dist(points[0], points[-1]) <= JOIN_TOL:
        points.pop()
    return points


def close_loop(loop: Loop, tolerance: float = 1e-6) -> Optional[Loop]:
    """Дополнить контур прямыми, если стыки не совпадают."""
    segments: List[Segment] = []
    for segment in loop.segments:
        if seg_length(segment) <= 1e-12 and not isinstance(segment, Arc):
            continue
        if segments:
            previous_end = seg_end(segments[-1])
            current_start = seg_start(segment)
            if _dist(previous_end, current_start) > tolerance:
                segments.append(Line(previous_end, current_start))
        segments.append(segment)
    if len(segments) >= 2:
        gap = _dist(seg_end(segments[-1]), seg_start(segments[0]))
        if gap > tolerance:
            segments.append(Line(seg_end(segments[-1]), seg_start(segments[0])))
    if len(segments) < 2:
        return None
    return Loop(segments)


def loop_is_simple(loop: Loop, tolerance: float = 0.05) -> bool:
    """Проверить, что контур не самопересекается (по сэмплированной ломаной)."""
    points = sample_loop(loop, tolerance)
    if len(points) < 3:
        return False
    try:
        from shapely.geometry import LinearRing

        return bool(LinearRing(points + [points[0]]).is_simple)
    except Exception:
        return True


# ---------------------------------------------------------------------------
# Поиск точки на контуре и обрыв контура в выбранной точке
# ---------------------------------------------------------------------------

def param_on_segment(segment: Segment, point: Point2D, tol: float = 1e-6) -> Optional[float]:
    """Параметр ``t ∈ [0, 1]`` точки на сегменте или ``None``."""
    if isinstance(segment, Line):
        direction = _sub(segment.end, segment.start)
        length = _norm(direction)
        if length <= 1e-12:
            return None
        unit = (direction[0] / length, direction[1] / length)
        rel = _sub(point, segment.start)
        along = _dot(rel, unit)
        if abs(_cross(unit, rel)) > tol:
            return None
        t = along / length
        if t < -1e-6 or t > 1.0 + 1e-6:
            return None
        return min(1.0, max(0.0, t))
    radius_error = abs(_dist(point, segment.center) - segment.radius)
    if radius_error > tol:
        return None
    angle = _angle_of(_sub(point, segment.center))
    if not segment.contains_angle(angle, tol=1e-6):
        return None
    if segment.is_full:
        if segment.sweep > 0:
            t = ((angle - segment.start_angle) % TAU) / abs(segment.sweep)
        else:
            t = ((segment.start_angle - angle) % TAU) / abs(segment.sweep)
        return min(1.0, max(0.0, t))
    if segment.sweep > 0:
        t = ((angle - segment.start_angle) % TAU) / segment.sweep
    else:
        t = ((segment.start_angle - angle) % TAU) / (-segment.sweep)
    return min(1.0, max(0.0, t))


def split_segment(segment: Segment, point: Point2D) -> Tuple[Segment, Segment]:
    if isinstance(segment, Line):
        return Line(segment.start, point), Line(point, segment.end)
    return segment.with_end(point), segment.with_start(point)


def nearest_point_on_segment(
    segment: Segment, point: Point2D
) -> Tuple[Point2D, float, float]:
    """Ближайшая точка сегмента: ``(точка, параметр t∈[0,1], расстояние)``."""
    if isinstance(segment, Line):
        direction = _sub(segment.end, segment.start)
        length = _norm(direction)
        if length <= 1e-12:
            return segment.start, 0.0, _dist(point, segment.start)
        unit = _unit(direction)
        t = max(0.0, min(1.0, _dot(_sub(point, segment.start), unit) / length))
        candidate = segment.point_at(t)
        return candidate, t, _dist(point, candidate)

    angle = _angle_of(_sub(point, segment.center))
    if segment.contains_angle(angle, tol=1e-9):
        candidate = segment.point_at_angle(angle)
        if segment.is_full:
            if segment.sweep > 0:
                delta = (angle - segment.start_angle) % TAU
            else:
                delta = (segment.start_angle - angle) % TAU
        elif segment.sweep > 0:
            delta = (angle - segment.start_angle) % TAU
        else:
            delta = (segment.start_angle - angle) % TAU
        t = max(0.0, min(1.0, delta / abs(segment.sweep)))
        return candidate, t, _dist(point, candidate)

    start, end = segment.start_point(), segment.end_point()
    start_distance = _dist(point, start)
    end_distance = _dist(point, end)
    if start_distance <= end_distance:
        return start, 0.0, start_distance
    return end, 1.0, end_distance


def loop_nearest_point(loop: Loop, point: Point2D) -> Tuple[Point2D, float, float]:
    """Ближайшая точка замкнутого контура.

    Возвращает ``(точка, доля длины от начала контура [0,1), расстояние)``.
    Доля длины используется для запоминания выбранной оператором точки
    врезки: она не зависит от сдвига координат и пересчёта смещения.
    """
    total = loop_length(loop)
    if total <= 1e-15 or not loop.segments:
        start = loop.start_point() if loop.segments else (0.0, 0.0)
        return start, 0.0, _dist(point, start)

    accumulated = 0.0
    best_point = loop.start_point()
    best_fraction = 0.0
    best_distance = float("inf")
    for segment in loop.segments:
        candidate, t, distance = nearest_point_on_segment(segment, point)
        if distance < best_distance:
            best_point = candidate
            best_distance = distance
            best_fraction = (accumulated + t * segment.length) / total
        accumulated += segment.length
    return best_point, best_fraction % 1.0, best_distance


def loop_point_at_fraction(loop: Loop, fraction: float) -> Point2D:
    """Точка контура на заданной доле длины (``fraction`` по модулю 1)."""
    if not loop.segments:
        return (0.0, 0.0)
    total = loop_length(loop)
    if total <= 1e-15:
        return loop.start_point()
    target = (float(fraction) % 1.0) * total
    accumulated = 0.0
    for segment in loop.segments:
        length = segment.length
        if length <= 1e-15:
            continue
        if target <= accumulated + length + 1e-12:
            t = max(0.0, min(1.0, (target - accumulated) / length))
            return segment.point_at(t)
        accumulated += length
    return loop.start_point()


def loop_split_at_point(loop: Loop, point: Point2D, tol: float = 1e-6) -> Optional[Loop]:
    """Перестроить контур так, чтобы он начинался в точке ``point``."""
    segments = loop.segments
    count = len(segments)
    for index, segment in enumerate(segments):
        t = param_on_segment(segment, point, tol=max(tol, 1e-9))
        if t is None:
            continue
        if t <= 1e-9:
            return Loop(segments[index:] + segments[:index])
        if t >= 1.0 - 1e-9:
            nxt = (index + 1) % count
            return Loop(segments[nxt:] + segments[:nxt])
        head, tail = split_segment(segment, point)
        return Loop([tail] + segments[index + 1:] + segments[:index] + [head])
    return None


# ---------------------------------------------------------------------------
# Пересечение примитивов (для подрезки стыков при смещении)
# ---------------------------------------------------------------------------

def _line_line(a: Line, b: Line) -> List[Point2D]:
    p = a.start
    u = _unit(_sub(a.end, a.start))
    q = b.start
    v = _unit(_sub(b.end, b.start))
    denominator = _cross(u, v)
    if abs(denominator) <= 1e-12:
        return []
    t = _cross(_sub(q, p), v) / denominator
    return [_add(p, u, t)]


def _line_circle(line: Line, centre: Point2D, radius: float) -> List[Point2D]:
    p = line.start
    u = _unit(_sub(line.end, line.start))
    f = _sub(p, centre)
    b = 2.0 * _dot(f, u)
    c = _dot(f, f) - radius * radius
    discriminant = b * b - 4.0 * c
    if discriminant < -1e-12:
        return []
    discriminant = max(0.0, discriminant)
    root = math.sqrt(discriminant)
    return [_add(p, u, (-b - root) / 2.0), _add(p, u, (-b + root) / 2.0)]


def _circle_circle(c1: Point2D, r1: float, c2: Point2D, r2: float) -> List[Point2D]:
    d = _dist(c1, c2)
    if d <= 1e-12 or d > r1 + r2 + 1e-12 or d < abs(r1 - r2) - 1e-12:
        return []
    a = (r1 * r1 - r2 * r2 + d * d) / (2.0 * d)
    h_sq = r1 * r1 - a * a
    h = math.sqrt(max(0.0, h_sq))
    base = _add(c1, _unit(_sub(c2, c1)), a)
    perpendicular = _rot_ccw(_unit(_sub(c2, c1)))
    return [_add(base, perpendicular, h), _add(base, perpendicular, -h)]


def primitives_intersections(a: Segment, b: Segment) -> List[Point2D]:
    if isinstance(a, Line) and isinstance(b, Line):
        return _line_line(a, b)
    if isinstance(a, Line) and isinstance(b, Arc):
        return _line_circle(a, b.center, b.radius)
    if isinstance(a, Arc) and isinstance(b, Line):
        return _line_circle(b, a.center, a.radius)
    return _circle_circle(a.center, a.radius, b.center, b.radius)  # type: ignore[union-attr]


# ---------------------------------------------------------------------------
# Смещение контура на kerf / 2
# ---------------------------------------------------------------------------

def offset_loop(
    loop: Loop,
    distance: float,
    min_radius: float = 1e-6,
    trim_factor: float = TRIM_DISTANCE_FACTOR,
) -> Optional[Loop]:
    """Аналитически сместить контур, обходимый **против часовой стрелки**.

    ``distance > 0`` увеличивает ограниченную контуром область (наружный
    контур), ``distance < 0`` — уменьшает (отверстие). Возвращает ``None``,
    если корректное смещение построить не удалось — вызывающий код обязан
    подставить запасной вариант.
    """
    segments = list(loop.segments)
    if not segments:
        return None
    if not loop_is_ccw(loop):
        segments = list(loop.reversed().segments)
        loop = Loop(segments)

    if abs(distance) <= EPS:
        return loop.copy()

    # Окружность (единственный сегмент) смещается простым изменением радиуса.
    if len(segments) == 1 and isinstance(segments[0], Arc) and segments[0].is_full:
        arc = segments[0]
        radius = arc.radius + (distance if arc.sweep > 0 else -distance)
        if radius <= min_radius:
            return None
        return Loop([Arc(arc.center, radius, arc.start_angle, arc.sweep)])

    shifted: List[Segment] = []
    for segment in segments:
        if isinstance(segment, Line):
            unit = _unit(_sub(segment.end, segment.start))
            normal = _rot_cw(unit)  # для обхода против часовой — наружу
            shifted.append(
                Line(_add(segment.start, normal, distance), _add(segment.end, normal, distance))
            )
        else:
            radius = segment.radius + (distance if segment.sweep > 0 else -distance)
            if radius <= min_radius:
                return None
            shifted.append(Arc(segment.center, radius, segment.start_angle, segment.sweep))

    count = len(segments)
    joins: List[List[Segment]] = [[] for _ in range(count)]
    max_trim = max(abs(distance) * trim_factor, abs(distance) + 1.0)

    for index in range(count):
        nxt = (index + 1) % count
        current, following = shifted[index], shifted[nxt]
        vertex = seg_end(segments[index])
        tangent_in = seg_tangent_end(segments[index])
        tangent_out = seg_tangent_start(segments[nxt])
        turn = math.atan2(_cross(tangent_in, tangent_out), _dot(tangent_in, tangent_out))
        end_point = seg_end(current)
        start_point = seg_start(following)
        gap = _dist(end_point, start_point)
        if gap <= JOIN_TOL:
            continue

        if abs(turn) <= 1e-9:
            # Касательный стык: смещённые сегменты должны совпадать,
            # разрыв означает лишь накопленную погрешность.
            joins[index].append(Line(end_point, start_point))
            continue

        if (turn > 0.0) == (distance > 0.0):
            # Стык «расходится» — вставляем дугу-скругление радиуса |distance|.
            joins[index].append(
                Arc(vertex, abs(distance), _angle_of(_sub(end_point, vertex)), turn)
            )
            continue

        # Стык «сходится» — подрезаем соседние сегменты до точки пересечения.
        candidates = primitives_intersections(current, following)
        if not candidates:
            joins[index].append(Line(end_point, start_point))
            continue
        best = min(candidates, key=lambda p: _dist(p, vertex))
        if _dist(best, vertex) > max_trim:
            joins[index].append(Line(end_point, start_point))
            continue
        trimmed = replace_end(current, best)
        if isinstance(trimmed, Arc) and abs(trimmed.sweep) > abs(current.sweep) + math.pi / 2.0:
            joins[index].append(Line(end_point, start_point))
            continue
        shifted[index] = trimmed
        shifted[nxt] = replace_start(following, best)

    pieces: List[Segment] = []
    for index in range(count):
        pieces.append(shifted[index])
        pieces.extend(joins[index])

    result = Loop(pieces)
    for position, segment in enumerate(pieces):
        following_segment = pieces[(position + 1) % len(pieces)]
        if _dist(seg_end(segment), seg_start(following_segment)) > 1e-6:
            return None
        if isinstance(segment, Arc) and (
            segment.radius <= min_radius or abs(segment.sweep) < 1e-12
        ):
            return None
        if isinstance(segment, Line) and segment.length < 1e-12:
            return None

    if abs(loop_signed_area(result)) <= 1e-12:
        return None
    if not loop_is_simple(result):
        return None
    return result

# ---------------------------------------------------------------------------
# Публичные удобные обёртки (чтобы внешний код не зависел от имён с «_»)
# ---------------------------------------------------------------------------

def rot_cw(v: Point2D) -> Point2D:
    """Нормаль вправо по направлению движения."""
    return _rot_cw(v)


def rot_ccw(v: Point2D) -> Point2D:
    """Нормаль влево по направлению движения."""
    return _rot_ccw(v)


def unit(v: Point2D) -> Point2D:
    return _unit(v)


def move_point(origin: Point2D, direction: Point2D, k: float = 1.0) -> Point2D:
    return _add(origin, direction, k)


def distance(a: Point2D, b: Point2D) -> float:
    return _dist(a, b)


def right_normal(tangent: Point2D) -> Point2D:
    """Скрап-сторона: для обхода Внутрь (CW) и Наружу (CCW) она всегда справа."""
    return _rot_cw(tangent)
