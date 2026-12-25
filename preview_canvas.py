"""Интерактивный 2D-холст предпросмотра DFX2G-code.

Возможности:
* колесо мыши — масштабирование относительно курсора;
* перетаскивание (левой, средней или правой кнопкой) — панорамирование;
* «Вписать в экран» — показать всю деталь, траектории и начало координат;
* клик по маркеру/контуру — выбор контура, повторный клик по выбранному
  контуру — перенос точки врезки в ближайшую точку периметра.
"""

from __future__ import annotations

import math
import tkinter as tk
import tkinter.font as tkfont
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import path_model as pm
from preview_scene import LeadMarker, PreviewScene, ScenePath

Point2D = Tuple[float, float]
BBox = Tuple[float, float, float, float]
MIN_SCALE = 1e-6
MAX_SCALE = 1e6

COLORS = {
    "canvas": "#0b1220",
    "grid": "#1e293b",
    "axis_x": "#ef4444",
    "axis_y": "#22c55e",
    "origin": "#f8fafc",
    "original": "#64748b",
    "original_point": "#64748b",
    "rapid": "#60a5fa",
    "cut_outer": "#34d399",
    "cut_inner": "#38bdf8",
    "cut_other": "#e2e8f0",
    "lead_in": "#f59e0b",
    "lead_out": "#f472b6",
    "drill": "#fb7185",
    "marker": "#facc15",
    "marker_outline": "#7c2d12",
    "selected": "#fef3c7",
    "marker_text": "#fde68a",
}


class ViewTransform:
    """Преобразование мировых координат (мм) в пиксели Canvas.

    Хранит центр обзора и масштаб, поэтому при изменении размера окна
    положение детали сохраняется.
    """

    def __init__(self, width: int = 1, height: int = 1) -> None:
        self.width = max(1, int(width))
        self.height = max(1, int(height))
        self.center_x = 0.0
        self.center_y = 0.0
        self.scale = 10.0  # пикселей на миллиметр
        self.initialized = False

    def world_to_screen(self, point: Point2D) -> Point2D:
        x, y = point
        return (
            self.width / 2.0 + (x - self.center_x) * self.scale,
            self.height / 2.0 - (y - self.center_y) * self.scale,
        )

    def screen_to_world(self, point: Point2D) -> Point2D:
        x, y = point
        return (
            self.center_x + (x - self.width / 2.0) / self.scale,
            self.center_y - (y - self.height / 2.0) / self.scale,
        )

    def fit(
        self,
        bbox: Optional[BBox],
        width: Optional[int] = None,
        height: Optional[int] = None,
        margin: float = 46.0,
    ) -> None:
        if width is not None:
            self.width = max(1, int(width))
        if height is not None:
            self.height = max(1, int(height))
        if bbox is None:
            bbox = (0.0, 0.0, 0.0, 0.0)
        x0, y0, x1, y1 = (float(v) for v in bbox)
        if x1 < x0:
            x0, x1 = x1, x0
        if y1 < y0:
            y0, y1 = y1, y0
        span_x = x1 - x0
        span_y = y1 - y0
        available_w = max(20.0, self.width - 2.0 * margin)
        available_h = max(20.0, self.height - 2.0 * margin)
        if span_x <= 1e-12 and span_y <= 1e-12:
            scale = 20.0
        elif span_x <= 1e-12:
            scale = available_h / span_y
        elif span_y <= 1e-12:
            scale = available_w / span_x
        else:
            scale = min(available_w / span_x, available_h / span_y)
        self.scale = max(MIN_SCALE, min(MAX_SCALE, scale))
        self.center_x = (x0 + x1) / 2.0
        self.center_y = (y0 + y1) / 2.0
        self.initialized = True

    def zoom_at(self, screen_x: float, screen_y: float, factor: float) -> None:
        before = self.screen_to_world((screen_x, screen_y))
        self.scale = max(MIN_SCALE, min(MAX_SCALE, self.scale * factor))
        self.center_x = before[0] - (screen_x - self.width / 2.0) / self.scale
        self.center_y = before[1] + (screen_y - self.height / 2.0) / self.scale

    def pan_pixels(self, dx: float, dy: float) -> None:
        self.center_x -= dx / self.scale
        self.center_y += dy / self.scale


def nice_grid_step(raw: float) -> float:
    """Ближайший «круглый» шаг сетки (1, 2, 5 × 10^n)."""
    if raw <= 0:
        return 1.0
    exponent = math.floor(math.log10(raw))
    base = 10.0 ** exponent
    for multiplier in (1.0, 2.0, 5.0, 10.0):
        if multiplier * base >= raw:
            return multiplier * base
    return 10.0 * base


class PreviewCanvas(tk.Canvas):
    """Холст детали, траекторий и интерактивных маркеров врезки."""

    def __init__(
        self,
        master: Any,
        on_lead_move: Optional[Callable[[str, float], None]] = None,
        on_selection_change: Optional[Callable[[Optional[str]], None]] = None,
        **kwargs: Any,
    ) -> None:
        kwargs.setdefault("background", COLORS["canvas"])
        kwargs.setdefault("highlightthickness", 0)
        kwargs.setdefault("takefocus", 1)
        super().__init__(master, **kwargs)
        self.on_lead_move = on_lead_move
        self.on_selection_change = on_selection_change

        self.view = ViewTransform()
        self._scene: Optional[PreviewScene] = None
        self._toolpaths: List[Any] = []
        self._by_key: Dict[str, Any] = {}
        self.selected_key: Optional[str] = None
        self._pending_fit = True
        self._drag_start: Optional[Tuple[int, int]] = None
        self._drag_origin: Tuple[float, float] = (0.0, 0.0)
        self._drag_moved = False
        self._pan_start: Optional[Tuple[int, int]] = None
        self._pan_origin: Tuple[float, float] = (0.0, 0.0)

        try:
            self._marker_font = tkfont.nametofont("TkDefaultFont").copy()
            self._marker_font.configure(size=9, weight="bold")
            self._axis_font = tkfont.nametofont("TkDefaultFont").copy()
            self._axis_font.configure(size=10, weight="bold")
        except Exception:  # pragma: no cover - экзотическая сборка Tk
            self._marker_font = ("TkDefaultFont", 9, "bold")
            self._axis_font = ("TkDefaultFont", 10, "bold")

        self.bind("<Configure>", self._on_configure)
        self.bind("<ButtonPress-1>", self._on_left_press)
        self.bind("<B1-Motion>", self._on_left_drag)
        self.bind("<ButtonRelease-1>", self._on_left_release)
        self.bind("<ButtonPress-2>", self._on_pan_press)
        self.bind("<B2-Motion>", self._on_pan_drag)
        self.bind("<ButtonRelease-2>", self._on_pan_release)
        self.bind("<ButtonPress-3>", self._on_pan_press)
        self.bind("<B3-Motion>", self._on_pan_drag)
        self.bind("<ButtonRelease-3>", self._on_pan_release)
        # На Windows событие колеса приходит виджету с фокусом, а не под
        # курсором, поэтому на время наведения временно включаем bind_all.
        self.bind("<Enter>", self._on_pointer_enter)
        self.bind("<Leave>", self._on_pointer_leave)
        self.bind("<Button-4>", lambda event: self._zoom_and_break(event.x, event.y, 1.2))
        self.bind("<Button-5>", lambda event: self._zoom_and_break(event.x, event.y, 1.0 / 1.2))
        self.after_idle(self._try_initial_fit)

    # ------------------------------------------------------------------
    # Сцена и выбор
    # ------------------------------------------------------------------
    def set_scene(
        self,
        scene: Optional[PreviewScene],
        toolpaths: Optional[Sequence[Any]] = None,
        selected_key: Optional[str] = None,
        fit: bool = False,
    ) -> None:
        self._scene = scene
        self._toolpaths = list(toolpaths or [])
        self._by_key = {toolpath.key: toolpath for toolpath in self._toolpaths}
        self.selected_key = selected_key if selected_key in self._by_key else None
        if fit or not self.view.initialized:
            self._pending_fit = True
            self.fit_to_screen()
        else:
            self._redraw()

    def set_selected(self, key: Optional[str], notify: bool = True) -> None:
        key = key if key in self._by_key else None
        changed = key != self.selected_key
        self.selected_key = key
        self._redraw()
        if changed and notify and self.on_selection_change is not None:
            self.on_selection_change(key)

    def fit_to_screen(self) -> None:
        self._pending_fit = True
        width, height = self.winfo_width(), self.winfo_height()
        if width > 10 and height > 10:
            self._apply_fit(width, height)
        else:
            self.after_idle(self._try_initial_fit)

    def _apply_fit(self, width: int, height: int) -> None:
        bbox = self._scene.bbox if self._scene is not None else None
        self.view.fit(bbox, width, height, margin=46.0)
        self._pending_fit = False
        self._redraw()

    def _try_initial_fit(self) -> None:
        if not self.winfo_exists():
            return
        width, height = self.winfo_width(), self.winfo_height()
        if self._pending_fit and width > 10 and height > 10:
            self._apply_fit(width, height)

    # ------------------------------------------------------------------
    # Отрисовка
    # ------------------------------------------------------------------
    def _on_configure(self, event: Any) -> None:
        self.view.width = max(1, int(event.width))
        self.view.height = max(1, int(event.height))
        if self._pending_fit and event.width > 10 and event.height > 10:
            self._apply_fit(event.width, event.height)
        else:
            self._redraw()

    def _redraw(self) -> None:
        if not self.winfo_exists():
            return
        self.delete("all")
        width, height = max(1, self.winfo_width()), max(1, self.winfo_height())
        self.view.width, self.view.height = width, height
        self._draw_grid(width, height)
        self._draw_axes(width, height)
        if self._scene is None:
            self._draw_origin(width, height)
            return

        selected_path = None
        for toolpath in self._toolpaths:
            if toolpath.key == self.selected_key and toolpath.base_loop is not None:
                selected_path = pm.sample_loop(toolpath.base_loop, 0.05)
                break
        if selected_path:
            self._draw_polyline(selected_path, COLORS["selected"], 5.0)

        for point in self._scene.source_points:
            sx, sy = self.view.world_to_screen(point)
            if -5 <= sx <= width + 5 and -5 <= sy <= height + 5:
                self.create_oval(
                    sx - 1.5, sy - 1.5, sx + 1.5, sy + 1.5,
                    fill=COLORS["original_point"], outline="",
                )

        # Исходный DXF рисуем под траекториями; порядок остальных слоёв
        # задаёт визуальную иерархию: G00 → резы → подвод/отвод.
        for kind in ("original", "rapid", "cut", "lead_in", "lead_out"):
            for path in self._scene.paths:
                if path.kind == kind:
                    self._draw_scene_path(path)

        for point in self._scene.drill_points:
            self._draw_drill(point)
        for marker in self._scene.markers:
            self._draw_marker(marker)
        self._draw_origin(width, height)

    def _draw_grid(self, width: int, height: int) -> None:
        if self.view.scale <= 0:
            return
        step = nice_grid_step(82.0 / self.view.scale)
        left, bottom = self.view.screen_to_world((0, height))
        right, top = self.view.screen_to_world((width, 0))
        start_x = math.floor(left / step) * step
        start_y = math.floor(bottom / step) * step
        count_x = int((right - start_x) / step) + 1
        count_y = int((top - start_y) / step) + 1
        if count_x > 300 or count_y > 300:
            return
        for index in range(count_x + 1):
            x_value = start_x + index * step
            sx, _sy = self.view.world_to_screen((x_value, 0.0))
            if abs(x_value) > 1e-12:
                self.create_line(sx, 0, sx, height, fill=COLORS["grid"], width=1)
        for index in range(count_y + 1):
            y_value = start_y + index * step
            _sx, sy = self.view.world_to_screen((0.0, y_value))
            if abs(y_value) > 1e-12:
                self.create_line(0, sy, width, sy, fill=COLORS["grid"], width=1)

    def _draw_axes(self, width: int, height: int) -> None:
        ox, oy = self.view.world_to_screen((0.0, 0.0))
        if -1 <= oy <= height + 1:
            self.create_line(0, oy, width, oy, fill="#7f1d1d", width=1)
            self.create_polygon(
                width - 1, oy, width - 11, oy - 5, width - 11, oy + 5,
                fill=COLORS["axis_x"], outline="",
            )
            self.create_text(
                width - 18, oy - 14, text="X", fill=COLORS["axis_x"],
                font=self._axis_font, anchor="se",
            )
        if -1 <= ox <= width + 1:
            self.create_line(ox, 0, ox, height, fill="#14532d", width=1)
            self.create_polygon(
                ox, 1, ox - 5, 11, ox + 5, 11,
                fill=COLORS["axis_y"], outline="",
            )
            self.create_text(
                ox + 12, 13, text="Y", fill=COLORS["axis_y"],
                font=self._axis_font, anchor="nw",
            )

    def _draw_origin(self, width: int, height: int) -> None:
        ox, oy = self.view.world_to_screen((0.0, 0.0))
        if not (-15 <= ox <= width + 15 and -15 <= oy <= height + 15):
            return
        self.create_line(
            ox - 8, oy, ox + 8, oy, fill=COLORS["origin"], width=1.5,
        )
        self.create_line(
            ox, oy - 8, ox, oy + 8, fill=COLORS["origin"], width=1.5,
        )
        self.create_oval(
            ox - 4, oy - 4, ox + 4, oy + 4,
            fill=COLORS["canvas"], outline="#f97316", width=2,
        )
        self.create_text(
            ox + 9, oy + 10, text="0,0", fill=COLORS["origin"],
            font=self._marker_font, anchor="nw",
        )

    def _draw_scene_path(self, path: ScenePath) -> None:
        points = path.points
        if len(points) < 2:
            return
        if path.kind == "original":
            self._draw_polyline(
                points, COLORS["original"], 1.0, dash=(4, 3),
            )
        elif path.kind == "rapid":
            self._draw_polyline(
                points, COLORS["rapid"], 1.5, dash=(6, 4),
            )
            self._draw_arrow(points, COLORS["rapid"], 0.72, 7.0)
        elif path.kind == "cut":
            color = {
                "outer": COLORS["cut_outer"],
                "inner": COLORS["cut_inner"],
            }.get(path.role, COLORS["cut_other"])
            width = 2.6 if path.key == self.selected_key else 2.0
            self._draw_polyline(points, color, width)
            self._draw_arrow(points, color, 0.42, 6.5)
        elif path.kind in ("lead_in", "lead_out"):
            color = COLORS["lead_in"] if path.kind == "lead_in" else COLORS["lead_out"]
            self._draw_polyline(points, color, 2.0)
            self._draw_arrow(points, color, 0.62, 8.0)

    def _draw_polyline(
        self,
        points: Sequence[Point2D],
        color: str,
        width: float,
        dash: Optional[Tuple[int, ...]] = None,
    ) -> None:
        screen: List[float] = []
        for point in points:
            sx, sy = self.view.world_to_screen(point)
            screen.extend((sx, sy))
        if len(screen) < 4:
            return
        options: Dict[str, Any] = {
            "fill": color,
            "width": width,
            "capstyle": "round",
            "joinstyle": "round",
        }
        if dash is not None:
            options["dash"] = dash
        self.create_line(*screen, **options)

    def _draw_arrow(
        self,
        points: Sequence[Point2D],
        color: str,
        fraction: float = 0.7,
        size: float = 7.0,
    ) -> None:
        screen = [self.view.world_to_screen(point) for point in points]
        if len(screen) < 2:
            return
        lengths: List[float] = []
        total = 0.0
        for index in range(len(screen) - 1):
            dx = screen[index + 1][0] - screen[index][0]
            dy = screen[index + 1][1] - screen[index][1]
            length = math.hypot(dx, dy)
            lengths.append(length)
            total += length
        if total <= 1e-9:
            return
        target = total * max(0.05, min(0.95, fraction))
        accumulated = 0.0
        for index, length in enumerate(lengths):
            if length <= 1e-9:
                continue
            if accumulated + length >= target or index == len(lengths) - 1:
                t = max(0.0, min(1.0, (target - accumulated) / length))
                x0, y0 = screen[index]
                x1, y1 = screen[index + 1]
                ux, uy = (x1 - x0) / length, (y1 - y0) / length
                tip_x, tip_y = x0 + (x1 - x0) * t, y0 + (y1 - y0) * t
                base_x, base_y = tip_x - ux * size, tip_y - uy * size
                perp_x, perp_y = -uy * size * 0.46, ux * size * 0.46
                self.create_polygon(
                    tip_x, tip_y,
                    base_x + perp_x, base_y + perp_y,
                    base_x - perp_x, base_y - perp_y,
                    fill=color, outline=color,
                )
                return
            accumulated += length

    def _draw_drill(self, point: Point2D) -> None:
        sx, sy = self.view.world_to_screen(point)
        color = COLORS["drill"]
        self.create_oval(
            sx - 4.5, sy - 4.5, sx + 4.5, sy + 4.5,
            outline=color, width=1.5,
        )
        self.create_line(sx - 6.5, sy, sx + 6.5, sy, fill=color, width=1.0)
        self.create_line(sx, sy - 6.5, sx, sy + 6.5, fill=color, width=1.0)
        self.create_oval(sx - 1.2, sy - 1.2, sx + 1.2, sy + 1.2, fill=color, outline="")

    def _draw_marker(self, marker: LeadMarker) -> None:
        sx, sy = self.view.world_to_screen(marker.point)
        selected = marker.key == self.selected_key
        if selected:
            self.create_oval(
                sx - 11, sy - 11, sx + 11, sy + 11,
                outline=COLORS["selected"], width=2,
            )
        radius = 7.0 if selected else 6.0
        self.create_oval(
            sx - radius, sy - radius, sx + radius, sy + radius,
            fill=COLORS["marker"], outline=COLORS["marker_outline"], width=1.5,
        )
        self.create_oval(
            sx - 1.5, sy - 1.5, sx + 1.5, sy + 1.5,
            fill=COLORS["marker_outline"], outline="",
        )
        self.create_text(
            sx + radius + 3, sy - radius - 2,
            text=f"№{marker.number}",
            fill=COLORS["selected"] if selected else COLORS["marker_text"],
            font=self._marker_font, anchor="sw",
        )

    # ------------------------------------------------------------------
    # Взаимодействие
    # ------------------------------------------------------------------
    def _on_left_press(self, event: Any) -> None:
        self.focus_set()
        self._drag_start = (int(event.x), int(event.y))
        self._drag_origin = (self.view.center_x, self.view.center_y)
        self._drag_moved = False

    def _on_left_drag(self, event: Any) -> None:
        if self._drag_start is None:
            return
        dx = event.x - self._drag_start[0]
        dy = event.y - self._drag_start[1]
        if not self._drag_moved and math.hypot(dx, dy) < 4:
            return
        self._drag_moved = True
        self.configure(cursor="fleur")
        self.view.center_x = self._drag_origin[0] - dx / self.view.scale
        self.view.center_y = self._drag_origin[1] + dy / self.view.scale
        self._redraw()

    def _on_left_release(self, event: Any) -> None:
        moved = self._drag_moved
        self._drag_start = None
        self._drag_moved = False
        try:
            self.configure(cursor="")
        except Exception:  # pragma: no cover
            pass
        if not moved:
            self._handle_click(int(event.x), int(event.y), bool(event.state & 0x0001))

    def _on_pan_press(self, event: Any) -> None:
        self.focus_set()
        self._pan_start = (int(event.x), int(event.y))
        self._pan_origin = (self.view.center_x, self.view.center_y)

    def _on_pan_drag(self, event: Any) -> None:
        if self._pan_start is None:
            return
        dx = event.x - self._pan_start[0]
        dy = event.y - self._pan_start[1]
        self.view.center_x = self._pan_origin[0] - dx / self.view.scale
        self.view.center_y = self._pan_origin[1] + dy / self.view.scale
        self._redraw()

    def _on_pan_release(self, _event: Any) -> None:
        self._pan_start = None

    def _on_mousewheel(self, event: Any) -> str:
        delta = int(getattr(event, "delta", 0) or 0)
        if delta == 0:
            return "break"
        if abs(delta) >= 120:
            factor = 1.25 ** (delta / 120.0)
        else:
            factor = 1.06 if delta > 0 else 1.0 / 1.06
        self._zoom_at(event.x, event.y, factor)
        return "break"

    def _on_pointer_enter(self, _event: Any) -> None:
        self.bind_all("<MouseWheel>", self._on_mousewheel)

    def _on_pointer_leave(self, _event: Any) -> None:
        self.unbind_all("<MouseWheel>")

    def _zoom_and_break(self, x: float, y: float, factor: float) -> str:
        self._zoom_at(x, y, factor)
        return "break"

    def _zoom_at(self, x: float, y: float, factor: float) -> None:
        self.view.zoom_at(float(x), float(y), factor)
        self._redraw()

    def _hit_test(self, x: int, y: int) -> Optional[Tuple[str, str, float]]:
        """Вернуть ``('marker'|'contour', key, fraction)`` для точки клика."""
        if self._scene is None or not self._by_key:
            return None
        best_marker: Optional[Tuple[float, LeadMarker]] = None
        for marker in self._scene.markers:
            sx, sy = self.view.world_to_screen(marker.point)
            distance = math.hypot(sx - x, sy - y)
            if distance <= 13.0 and (best_marker is None or distance < best_marker[0]):
                best_marker = (distance, marker)
        if best_marker is not None:
            return ("marker", best_marker[1].key, 0.0)

        world = self.view.screen_to_world((float(x), float(y)))
        best_contour: Optional[Tuple[float, str, float]] = None
        for toolpath in self._toolpaths:
            if toolpath.base_loop is None:
                continue
            _nearest, fraction, distance = pm.loop_nearest_point(toolpath.base_loop, world)
            screen_distance = distance * self.view.scale
            if screen_distance <= 10.0 and (
                best_contour is None or screen_distance < best_contour[0]
            ):
                best_contour = (screen_distance, toolpath.key, fraction)
        if best_contour is not None:
            return ("contour", best_contour[1], best_contour[2])
        return None

    def _handle_click(self, x: int, y: int, force_move: bool = False) -> None:
        hit = self._hit_test(x, y)
        if hit is None:
            self.set_selected(None)
            return
        kind, key, fraction = hit
        if kind == "marker":
            self.set_selected(key)
            return
        if force_move or self.selected_key == key:
            if self.on_lead_move is not None:
                self.on_lead_move(key, fraction)
        else:
            self.set_selected(key)
