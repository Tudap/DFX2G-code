"""Графический интерфейс оператора DFX2G-code (tkinter).

Окно позволяет выбрать DXF, толщину металла, привязку 0,0, назначить роли
слоям, увидеть интерактивный 2D-предпросмотр детали и траектории, перенести
точки врезки и сформировать управляющую программу .tap.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import converter
import dxf_parser
import geometry_engine
import settings
import version
from dxf_parser import ParsedDxf
from preview_scene import PreviewScene, build_preview_scene

try:  # tkinter может отсутствовать в сборке Python без Tk
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    TK_AVAILABLE = True
except Exception:  # pragma: no cover - зависит от окружения
    tk = None  # type: ignore
    ttk = None  # type: ignore
    TK_AVAILABLE = False


ORIGIN_LABELS = {
    "bottom-left": "Левый нижний угол (0, 0)",
    "center": "Центр детали (0, 0)",
    "dxf": "Как в DXF",
}



BASE_WINDOW_SIZE = (1320, 880)
BASE_MIN_SIZE = (1060, 700)


def initial_window_metrics(
    dpi_scale: float = 1.0, screen_width: int = 0, screen_height: int = 0
) -> tuple[int, int, int, int]:
    """Размеры окна (ширина, высота, мин. ширина, мин. высота) с учётом DPI.

    Tk масштабирует шрифты по системному DPI Windows, а ``geometry()`` и
    ``minsize()`` задаются в физических пикселях. Поэтому на 150–200% базовый
    размер умножается на DPI-фактор, а результат ограничивается экраном.
    """
    scale = max(1.0, float(dpi_scale or 1.0))
    width = int(round(BASE_WINDOW_SIZE[0] * scale))
    height = int(round(BASE_WINDOW_SIZE[1] * scale))
    min_width = int(round(BASE_MIN_SIZE[0] * scale))
    min_height = int(round(BASE_MIN_SIZE[1] * scale))
    if screen_width > 0:
        width = min(width, max(640, screen_width - 40))
    if screen_height > 0:
        height = min(height, max(480, screen_height - 100))
    min_width = min(min_width, width)
    min_height = min(min_height, height)
    return width, height, min_width, min_height


if TK_AVAILABLE:
    from preview_canvas import PreviewCanvas

    class OperatorGUI(tk.Tk):
        """Главное окно оператора."""

        def __init__(self, config_path: Optional[str] = None):
            super().__init__()
            self._ui_scale = self._detect_ui_scale()
            self.title(
                f"DFX2G-code {version.APP_VERSION} — "
                "управляющая программа для плазменного станка"
            )
            self._set_window_icon()
            self._apply_initial_geometry()

            self.config_path = config_path
            self.config: Dict[str, Any] = settings.load_config(config_path)
            self.role_labels = settings.role_labels(self.config)
            self.role_label_to_code = {v: k for k, v in self.role_labels.items()}
            self.parsed: Optional[ParsedDxf] = None
            self.dxf_path: Optional[Path] = None
            self.layer_rows: List[Dict[str, Any]] = []
            self.plan: Optional[converter.ConversionPlan] = None
            self.preview_scene: Optional[PreviewScene] = None
            self.lead_overrides: Dict[str, float] = {}
            self.selected_toolpath_key: Optional[str] = None
            self._last_generated_path: Optional[Path] = None

            self.dxf_var = tk.StringVar(value="Файл не выбран")
            self.thickness_var = tk.StringVar()
            self.origin_var = tk.StringVar()
            self.offset_x_var = tk.StringVar(value="0")
            self.offset_y_var = tk.StringVar(value="0")
            self.output_dir_var = tk.StringVar(value="")
            self.status_var = tk.StringVar(value="Выберите DXF-файл и настройте параметры.")
            self.preview_hint_var = tk.StringVar(
                value=(
                    "Загрузите DXF-файл — здесь появится деталь, траектория реза, "
                    "G00, кернение и маркеры врезки."
                )
            )

            self._build_ui()
            self._init_defaults()

        def _detect_ui_scale(self) -> float:
            """Во сколько раз Windows масштабирует интерфейс (1.0 = 96 DPI)."""
            if sys.platform != "win32":
                return 1.0
            try:
                return max(1.0, float(self.winfo_fpixels("1i")) / 96.0)
            except Exception:  # pragma: no cover - не критично для работы
                return 1.0

        def _px(self, value: float) -> int:
            """Пиксельный размер с учётом масштаба DPI Windows."""
            return int(round(value * self._ui_scale))

        def _screen_size_px(self) -> tuple[int, int]:
            """Физический размер экрана в пикселях.

            На Windows Tk после включения DPI-awareness может сообщать
            winfo_screenwidth() в масштабированных единицах, поэтому берём
            реальные пиксели напрямую из GetSystemMetrics.
            """
            if sys.platform == "win32":
                try:
                    import ctypes

                    width = int(ctypes.windll.user32.GetSystemMetrics(0))
                    height = int(ctypes.windll.user32.GetSystemMetrics(1))
                    if width > 0 and height > 0:
                        return width, height
                except Exception:  # pragma: no cover - не критично
                    pass
            return self.winfo_screenwidth(), self.winfo_screenheight()

        def _apply_initial_geometry(self) -> None:
            screen_width, screen_height = self._screen_size_px()
            width, height, min_width, min_height = initial_window_metrics(
                self._ui_scale, screen_width, screen_height
            )
            x = max(0, (screen_width - width) // 2)
            y = max(0, (screen_height - height) // 3)
            self.geometry(f"{width}x{height}+{x}+{y}")
            self.minsize(min_width, min_height)

        def _set_window_icon(self) -> None:
            """Иконка окна/панели задач из ресурсов сборки (если файл есть)."""
            try:
                icon_path = settings.bundled_resource_dir() / "icon-1024.png"
                if not icon_path.exists():
                    return
                self._window_icon = tk.PhotoImage(file=str(icon_path))
                self.iconphoto(True, self._window_icon)
            except Exception:  # pragma: no cover - иконка не критична
                pass

        # ------------------------------------------------------------------
        # Построение интерфейса
        # ------------------------------------------------------------------
        def _build_ui(self) -> None:
            outer = ttk.Frame(self)
            outer.pack(fill="both", expand=True, padx=8, pady=8)
            outer.columnconfigure(1, weight=1)
            outer.rowconfigure(0, weight=1)

            left = ttk.Frame(outer)
            left.grid(row=0, column=0, sticky="nsew", padx=(0, 8))

            # 1. Выбор DXF
            file_frame = ttk.LabelFrame(left, text="1. Чертёж DXF")
            file_frame.pack(fill="x", pady=(0, 6))
            self.dxf_entry = ttk.Entry(file_frame, textvariable=self.dxf_var, state="readonly")
            self.dxf_entry.pack(side="left", fill="x", expand=True, padx=8, pady=8)
            ttk.Button(file_frame, text="Выбрать DXF...", command=self.choose_dxf).pack(
                side="right", padx=8, pady=8
            )

            # 2. Толщина металла
            thickness_frame = ttk.LabelFrame(left, text="2. Толщина металла, мм")
            thickness_frame.pack(fill="x", pady=(0, 6))
            thicknesses = sorted(
                self.config.get("thicknesses", {}).keys(), key=lambda k: float(k)
            )
            default_thickness = "3" if "3" in thicknesses else (thicknesses[-1] if thicknesses else "")
            self.thickness_var.set(default_thickness)
            for key in thicknesses:
                ttk.Radiobutton(
                    thickness_frame,
                    text=f"{key} мм",
                    value=key,
                    variable=self.thickness_var,
                    command=self._on_parameters_changed,
                ).pack(side="left", padx=6, pady=5)

            # 3. Привязка 0,0 и сдвиг
            origin_frame = ttk.LabelFrame(left, text="3. Привязка X=0, Y=0")
            origin_frame.pack(fill="x", pady=(0, 6))
            for code in ("bottom-left", "center", "dxf"):
                ttk.Radiobutton(
                    origin_frame,
                    text=ORIGIN_LABELS[code],
                    value=code,
                    variable=self.origin_var,
                    command=self._on_parameters_changed,
                ).pack(anchor="w", padx=8, pady=1)
            offset_frame = ttk.Frame(origin_frame)
            offset_frame.pack(fill="x", padx=8, pady=(2, 6))
            ttk.Label(offset_frame, text="Сдвиг X, мм:").grid(row=0, column=0, sticky="e", pady=2)
            offset_x_entry = ttk.Entry(offset_frame, textvariable=self.offset_x_var, width=8)
            offset_x_entry.grid(row=0, column=1, sticky="w", padx=(4, 12), pady=2)
            ttk.Label(offset_frame, text="Сдвиг Y, мм:").grid(row=0, column=2, sticky="e", pady=2)
            offset_y_entry = ttk.Entry(offset_frame, textvariable=self.offset_y_var, width=8)
            offset_y_entry.grid(row=0, column=3, sticky="w", padx=(4, 0), pady=2)
            for entry in (offset_x_entry, offset_y_entry):
                entry.bind("<Return>", self._on_offset_changed)
                entry.bind("<FocusOut>", self._on_offset_changed)

            # 4. Слои
            layers_frame = ttk.LabelFrame(left, text="4. Слои DXF и роли")
            layers_frame.pack(fill="both", expand=True, pady=(0, 6))

            header = ttk.Frame(layers_frame)
            header.pack(fill="x", padx=8, pady=(6, 2))
            ttk.Label(header, text="Слой", width=29).pack(side="left")
            ttk.Label(header, text="Объектов", width=10).pack(side="left")
            ttk.Label(header, text="Роль").pack(side="left")

            canvas_wrap = ttk.Frame(layers_frame)
            canvas_wrap.pack(fill="both", expand=True, padx=8, pady=(0, 6))
            self.layers_canvas = tk.Canvas(canvas_wrap, highlightthickness=0, height=self._px(135))
            scrollbar = ttk.Scrollbar(canvas_wrap, orient="vertical", command=self.layers_canvas.yview)
            self.layers_canvas.configure(yscrollcommand=scrollbar.set)
            self.layers_canvas.pack(side="left", fill="both", expand=True)
            scrollbar.pack(side="right", fill="y")
            self.layers_inner = ttk.Frame(self.layers_canvas)
            self.layers_window = self.layers_canvas.create_window(
                (0, 0), window=self.layers_inner, anchor="nw"
            )
            self.layers_inner.bind(
                "<Configure>",
                lambda _e: self.layers_canvas.configure(
                    scrollregion=self.layers_canvas.bbox("all")
                ),
            )
            self.layers_placeholder = ttk.Label(
                self.layers_inner,
                text="Загрузите DXF-файл — здесь появятся слои и количество объектов.",
            )
            self.layers_placeholder.pack(anchor="w", padx=4, pady=8)

            # 5. Папка сохранения
            out_frame = ttk.Frame(left)
            out_frame.pack(fill="x", pady=(0, 4))
            ttk.Label(out_frame, text="Папка сохранения .tap (необязательно):").pack(
                anchor="w", pady=(0, 2)
            )
            out_row = ttk.Frame(out_frame)
            out_row.pack(fill="x")
            ttk.Entry(out_row, textvariable=self.output_dir_var).pack(
                side="left", fill="x", expand=True, padx=(0, 6)
            )
            ttk.Button(out_row, text="Обзор...", command=self.choose_output_dir).pack(side="right")
            ttk.Label(
                left,
                text="Если папка не указана, .tap сохраняется рядом с DXF. "
                "Имя файла: <имя>_<толщина>мм.tap",
                foreground="#555555",
                wraplength=self._px(390),
                justify="left",
            ).pack(anchor="w", pady=(0, 6))

            # 6. Кнопка запуска и статус
            action_frame = ttk.Frame(left)
            action_frame.pack(fill="x", pady=(0, 4))
            self.generate_button = ttk.Button(
                action_frame, text="Сформировать .tap", command=self.generate
            )
            self.generate_button.pack(side="left")
            self.status_label = ttk.Label(
                left,
                textvariable=self.status_var,
                foreground="#0B5CAD",
                wraplength=self._px(390),
                justify="left",
            )
            self.status_label.pack(fill="x", pady=(2, 0))

            # Правая часть: предпросмотр и журнал
            right = ttk.Frame(outer)
            right.grid(row=0, column=1, sticky="nsew")
            right.columnconfigure(0, weight=1)
            right.rowconfigure(0, weight=1)

            preview_frame = ttk.LabelFrame(
                right, text="5. Визуальный просмотр детали и траектории"
            )
            preview_frame.grid(row=0, column=0, sticky="nsew", pady=(0, 6))
            preview_frame.columnconfigure(0, weight=1)
            preview_frame.rowconfigure(2, weight=1)

            toolbar = ttk.Frame(preview_frame)
            toolbar.grid(row=0, column=0, sticky="ew", padx=8, pady=(8, 4))
            self.fit_button = ttk.Button(
                toolbar, text="Вписать в экран", command=self.fit_preview
            )
            self.fit_button.pack(side="left")
            self.reset_leads_button = ttk.Button(
                toolbar, text="Сбросить врезки", command=self.reset_leads
            )
            self.reset_leads_button.pack(side="left", padx=(6, 0))
            self.refresh_preview_button = ttk.Button(
                toolbar, text="Обновить", command=self.refresh_preview_from_button
            )
            self.refresh_preview_button.pack(side="left", padx=(6, 0))

            legend = ttk.Frame(preview_frame)
            legend.grid(row=1, column=0, sticky="w", padx=8, pady=(0, 4))
            for text, color in (
                ("исходный DXF", "#64748b"),
                ("резы: внутрь", "#0284c7"),
                ("наружу", "#059669"),
                ("G00", "#2563eb"),
                ("lead-in", "#d97706"),
                ("lead-out", "#db2777"),
                ("врезка", "#a16207"),
                ("кернение", "#e11d48"),
            ):
                ttk.Label(legend, text=text, foreground=color).pack(side="left", padx=(0, 10))

            self.preview = PreviewCanvas(
                preview_frame,
                on_lead_move=self._on_lead_move_request,
                on_selection_change=self._on_preview_selection,
            )
            self.preview.grid(row=2, column=0, sticky="nsew", padx=8, pady=(0, 4))
            self.preview_hint_label = ttk.Label(
                preview_frame,
                textvariable=self.preview_hint_var,
                wraplength=self._px(760),
                justify="left",
            )
            self.preview_hint_label.grid(row=3, column=0, sticky="ew", padx=8, pady=(0, 6))

            # 7. Журнал
            log_frame = ttk.LabelFrame(right, text="Журнал")
            log_frame.grid(row=1, column=0, sticky="ew")
            self.log_text = tk.Text(log_frame, height=6, state="disabled", wrap="word")
            log_scroll = ttk.Scrollbar(log_frame, orient="vertical", command=self.log_text.yview)
            self.log_text.configure(yscrollcommand=log_scroll.set)
            self.log_text.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=6)
            log_scroll.pack(side="right", fill="y", padx=(0, 8), pady=6)

            self._configure_canvas_scroll()

        def _configure_canvas_scroll(self) -> None:
            def _on_mousewheel(event):
                delta = int(getattr(event, "delta", 0) or 0)
                if abs(delta) >= 120:
                    units = int(-delta / 120)
                else:
                    units = -1 if delta > 0 else 1
                self.layers_canvas.yview_scroll(units, "units")
                return "break"

            self.layers_canvas.bind(
                "<Enter>",
                lambda _e: self.layers_canvas.bind_all("<MouseWheel>", _on_mousewheel),
            )
            self.layers_canvas.bind(
                "<Leave>",
                lambda _e: self.layers_canvas.unbind_all("<MouseWheel>"),
            )
            self.layers_canvas.bind(
                "<Button-4>", lambda _e: self.layers_canvas.yview_scroll(-1, "units")
            )
            self.layers_canvas.bind(
                "<Button-5>", lambda _e: self.layers_canvas.yview_scroll(1, "units")
            )

        def _init_defaults(self) -> None:
            mode = self.config.get("origin", {}).get("default", "bottom-left")
            try:
                canonical = geometry_engine.normalize_origin_mode(mode)
            except Exception:
                canonical = "bottom-left"
            self.origin_var.set(canonical)
            self.offset_x_var.set(str(self.config.get("origin", {}).get("offset_x", 0)))
            self.offset_y_var.set(str(self.config.get("origin", {}).get("offset_y", 0)))
            self.log(
                "DFX2G-code готов к работе. Постпроцессор: "
                + str(self.config.get("post_processor", ""))
            )

        # ------------------------------------------------------------------
        # Журнал
        # ------------------------------------------------------------------
        def log(self, message: str) -> None:
            self.log_text.configure(state="normal")
            self.log_text.insert("end", message.rstrip() + "\n")
            self.log_text.see("end")
            self.log_text.configure(state="disabled")

        # ------------------------------------------------------------------
        # Действия оператора
        # ------------------------------------------------------------------
        def choose_dxf(self) -> None:
            path = filedialog.askopenfilename(
                title="Выберите DXF-файл",
                filetypes=[("DXF-чертежи", "*.dxf *.DXF"), ("Все файлы", "*.*")],
            )
            if not path:
                return
            self.load_dxf(Path(path))

        def load_dxf(self, path: Path) -> None:
            try:
                parsed = dxf_parser.load_dxf(path, self.config)
            except Exception as exc:
                self.log(f"ОШИБКА загрузки DXF: {exc}")
                messagebox.showerror("Ошибка DXF", str(exc))
                return
            self.parsed = parsed
            self.dxf_path = path
            self.plan = None
            self.preview_scene = None
            self.lead_overrides.clear()
            self.selected_toolpath_key = None
            self._last_generated_path = None
            self.dxf_var.set(str(path))
            self._rebuild_layers()
            self.status_var.set(
                f"DXF загружен: слоёв {len(parsed.layers)}. Проверьте роли слоёв."
            )
            self.log(f"Загружен DXF: {path}")
            for warning in parsed.warnings:
                self.log(f"Предупреждение: {warning}")
            self.refresh_preview(fit=True)

        def _clear_layers(self) -> None:
            for child in self.layers_inner.winfo_children():
                child.destroy()
            self.layer_rows = []

        def _rebuild_layers(self) -> None:
            self._clear_layers()
            if self.parsed is None:
                self.layers_placeholder = ttk.Label(
                    self.layers_inner,
                    text="Загрузите DXF-файл — здесь появятся слои и количество объектов.",
                )
                self.layers_placeholder.pack(anchor="w", padx=4, pady=8)
                return
            values = [
                self.role_labels["outer"],
                self.role_labels["inner"],
                self.role_labels["drill"],
                self.role_labels["none"],
            ]
            active_layers = [l for l in self.parsed.layers if l.entity_count > 0]
            single_active = len(active_layers) == 1
            if single_active:
                self.log(
                    "В DXF один активный слой — выберите его роль вручную "
                    "(Наружу / Внутрь / Кернение / Не резать)."
                )
            for layer in self.parsed.layers:
                if single_active and layer.entity_count > 0:
                    # Для единственного слоя не подставляем наружу/внутрь автоматически,
                    # чтобы исключить путаницу между отверстием и внешним контуром.
                    suggested = "none"
                else:
                    suggested = settings.suggest_role(layer.name, self.config)
                var = tk.StringVar(value=self.role_labels.get(suggested, self.role_labels["none"]))
                row = ttk.Frame(self.layers_inner)
                row.pack(fill="x", pady=1)
                ttk.Label(row, text=layer.name, width=29).pack(side="left")
                ttk.Label(row, text=str(layer.entity_count), width=10).pack(side="left")
                combo = ttk.Combobox(
                    row, textvariable=var, values=values, state="readonly", width=16
                )
                combo.pack(side="left")
                combo.bind("<<ComboboxSelected>>", self._on_layer_role_changed)
                self.layer_rows.append(
                    {"name": layer.name, "count": layer.entity_count, "var": var, "combo": combo}
                )
                if layer.entity_count == 0:
                    self.log(f"Слой '{layer.name}' пуст")
            self.layers_canvas.update_idletasks()
            self.layers_canvas.configure(scrollregion=self.layers_canvas.bbox("all"))

        def choose_output_dir(self) -> None:
            directory = filedialog.askdirectory(title="Выберите папку для сохранения .tap")
            if directory:
                self.output_dir_var.set(directory)
                self._last_generated_path = None

        def _parse_offset(self, var: tk.StringVar, label: str) -> float:
            raw = var.get().strip().replace(",", ".")
            if not raw:
                return 0.0
            try:
                return float(raw)
            except ValueError:
                raise ValueError(f"Некорректное значение сдвига {label}: {var.get()!r}")

        def _current_roles(self) -> Dict[str, str]:
            roles: Dict[str, str] = {}
            for row in self.layer_rows:
                label = row["var"].get()
                roles[row["name"]] = self.role_label_to_code.get(label, "none")
            return roles

        def _prune_overrides(self, plan: converter.ConversionPlan) -> None:
            """Убрать переопределения несуществующих контуров и синхронизировать план."""
            valid_keys = {toolpath.key for toolpath in plan.all_toolpaths()}
            pruned = {key: value for key, value in self.lead_overrides.items() if key in valid_keys}
            self.lead_overrides = pruned
            if plan.lead_overrides != pruned:
                plan.lead_overrides = dict(pruned)
                plan.rebuild()

        def refresh_preview(self, fit: bool = False) -> None:
            """Пересобрать план и холст по текущим параметрам интерфейса."""
            if self.dxf_path is None or self.parsed is None:
                self.plan = None
                self.preview_scene = None
                self.preview.set_scene(None, fit=True)
                self.preview_hint_var.set(
                    "Загрузите DXF-файл — здесь появится деталь, траектория реза, "
                    "G00, кернение и маркеры врезки."
                )
                return
            try:
                offset_x = self._parse_offset(self.offset_x_var, "X")
                offset_y = self._parse_offset(self.offset_y_var, "Y")
            except ValueError as exc:
                self.preview_hint_var.set(str(exc))
                return
            try:
                plan = converter.build_plan(
                    self.dxf_path,
                    self.thickness_var.get(),
                    roles=self._current_roles(),
                    origin=self.origin_var.get(),
                    output_dir=self.output_dir_var.get().strip() or None,
                    offset_x=offset_x,
                    offset_y=offset_y,
                    config=self.config,
                    lead_overrides=dict(self.lead_overrides),
                    strict=False,
                )
            except Exception as exc:
                self.plan = None
                self.preview_scene = None
                self.selected_toolpath_key = None
                self.preview.set_scene(None, fit=fit)
                self.preview_hint_var.set(f"Предпросмотр недоступен: {exc}")
                return

            self.plan = plan
            self._prune_overrides(plan)
            valid_keys = {toolpath.key for toolpath in plan.all_toolpaths()}
            if self.selected_toolpath_key not in valid_keys:
                self.selected_toolpath_key = None
            self.preview_scene = build_preview_scene(plan)
            self.preview.set_scene(
                self.preview_scene,
                plan.all_toolpaths(),
                selected_key=self.selected_toolpath_key,
                fit=fit,
            )
            self._update_preview_hint()

        def refresh_preview_from_button(self) -> None:
            self._last_generated_path = None
            self.refresh_preview(fit=True)

        def _update_preview_hint(self) -> None:
            if self.plan is None:
                self.preview_hint_var.set(
                    "Загрузите DXF-файл — здесь появится предпросмотр детали и траектории."
                )
                return
            toolpaths = self.plan.all_toolpaths()
            if not self.plan.has_geometry:
                self.preview_hint_var.set(
                    "Активная геометрия не выбрана. Назначьте роли слоёв "
                    "(Наружу / Внутрь / Кернение), чтобы построить траектории."
                )
                return
            base = (
                f"Контуров: {len(toolpaths)} · кернение: {len(self.plan.drill_points)} · "
                f"врезок изменено: {len(self.lead_overrides)}. "
            )
            selected = next(
                (tp for tp in toolpaths if tp.key == self.selected_toolpath_key), None
            )
            if selected is not None:
                number = toolpaths.index(selected) + 1
                role_name = "Внутрь" if selected.role == "inner" else "Наружу"
                self.preview_hint_var.set(
                    base
                    + f"Выбран контур №{number} ({role_name}). Кликните по нужному месту "
                    "его периметра, чтобы перенести врезку. "
                    "Тяните мышью для сдвига, колесо — масштаб."
                )
            else:
                self.preview_hint_var.set(
                    base
                    + "Кликните по контуру или маркеру врезки, затем — по нужному месту "
                    "контура, чтобы перенести врезку. Тяните мышью для сдвига, "
                    "колесо — масштаб."
                )

        def _on_preview_selection(self, key: Optional[str]) -> None:
            self.selected_toolpath_key = key
            self._update_preview_hint()

        def _on_lead_move_request(self, key: str, fraction: float) -> None:
            self.move_lead_to_fraction(key, fraction)

        def move_lead_to_fraction(
            self, key: str, fraction: float, update_file: bool = True
        ) -> Optional[Any]:
            """Перенести врезку контура и обновить холст, lead-in/out и G-код."""
            if self.plan is None:
                return None
            try:
                toolpath = self.plan.set_lead_fraction(key, fraction)
            except (ValueError, KeyError) as exc:
                self.log(f"Не удалось перенести врезку: {exc}")
                return None
            self.lead_overrides = dict(self.plan.lead_overrides)
            self.selected_toolpath_key = key
            self.preview_scene = build_preview_scene(self.plan)
            self.preview.set_scene(
                self.preview_scene,
                self.plan.all_toolpaths(),
                selected_key=key,
                fit=False,
            )
            self._update_preview_hint()
            number = self.plan.all_toolpaths().index(toolpath) + 1
            self.log(
                f"Врезка контура №{number} перенесена; lead-in/lead-out и G-код пересчитаны."
            )
            if (
                update_file
                and self._last_generated_path is not None
                and self._last_generated_path == self.plan.output_path
            ):
                try:
                    self.plan.write()
                    self.log(f"Файл УП обновлён: {self.plan.output_path}")
                except OSError as exc:
                    self.log(f"Не удалось обновить файл УП: {exc}")
            return toolpath

        def reset_leads(self) -> None:
            """Сбросить все точки врезки к автоматическому положению."""
            if self.plan is None:
                return
            changed = bool(self.lead_overrides or self.plan.lead_overrides)
            self.lead_overrides.clear()
            self.plan.reset_leads()
            self.preview_scene = build_preview_scene(self.plan)
            self.preview.set_scene(
                self.preview_scene,
                self.plan.all_toolpaths(),
                selected_key=self.selected_toolpath_key,
                fit=False,
            )
            self._update_preview_hint()
            if changed:
                self.log(
                    "Точки врезки сброшены к автоматическому положению; "
                    "lead-in/lead-out и G-код пересчитаны."
                )
            if (
                changed
                and self._last_generated_path is not None
                and self._last_generated_path == self.plan.output_path
            ):
                try:
                    self.plan.write()
                    self.log(f"Файл УП обновлён: {self.plan.output_path}")
                except OSError as exc:
                    self.log(f"Не удалось обновить файл УП: {exc}")

        def fit_preview(self) -> None:
            self.preview.fit_to_screen()

        def _on_parameters_changed(self, fit: bool = True) -> None:
            self._last_generated_path = None
            self.refresh_preview(fit=fit)

        def _on_offset_changed(self, _event: Any = None) -> None:
            self._on_parameters_changed(fit=True)

        def _on_layer_role_changed(self, _event: Any = None) -> None:
            # Порядок траекторий и ключи контуров зависят от роли слоя, поэтому
            # ручные врезки после смены ролей сбрасываем.
            self.lead_overrides.clear()
            self.selected_toolpath_key = None
            self._last_generated_path = None
            self.refresh_preview(fit=True)

        def generate(self) -> None:
            if self.dxf_path is None or self.parsed is None:
                messagebox.showwarning("Нет DXF", "Сначала выберите DXF-файл.")
                return
            try:
                offset_x = self._parse_offset(self.offset_x_var, "X")
                offset_y = self._parse_offset(self.offset_y_var, "Y")
                output_dir = self.output_dir_var.get().strip() or None
                self.status_var.set("Формирование .tap...")
                self.update_idletasks()
                plan = converter.build_plan(
                    self.dxf_path,
                    self.thickness_var.get(),
                    roles=self._current_roles(),
                    origin=self.origin_var.get(),
                    output_dir=output_dir,
                    offset_x=offset_x,
                    offset_y=offset_y,
                    config=self.config,
                    lead_overrides=dict(self.lead_overrides),
                    strict=True,
                )
                self.plan = plan
                self._prune_overrides(plan)
                self.selected_toolpath_key = (
                    self.selected_toolpath_key
                    if any(tp.key == self.selected_toolpath_key for tp in plan.all_toolpaths())
                    else None
                )
                result = plan.write()
            except Exception as exc:
                self.status_var.set("Ошибка формирования .tap")
                self.log(f"ОШИБКА: {exc}")
                messagebox.showerror("Ошибка формирования .tap", str(exc))
                return

            self._last_generated_path = Path(result.output_path)
            self.preview_scene = build_preview_scene(plan)
            self.preview.set_scene(
                self.preview_scene,
                plan.all_toolpaths(),
                selected_key=self.selected_toolpath_key,
                fit=False,
            )
            self._update_preview_hint()
            self.status_var.set(f"Готово: {result.output_path}")
            self.log("")
            self.log(f"Создан файл УП: {result.output_path}")
            self.log(
                "Статистика: кернение — {drill_points} точек, внутрь — {inner_contours}, "
                "наружу — {outer_contours}".format(**result.stats)
            )
            if result.origin_shift is not None:
                self.log(
                    f"Привязка 0,0: сдвиг X={result.origin_shift.dx:.4f}, "
                    f"Y={result.origin_shift.dy:.4f} мм"
                )
            if result.warnings:
                self.log("Предупреждения:")
                for warning in result.warnings:
                    self.log(f"  - {warning}")
            else:
                self.log("Предупреждений нет.")
            self.log("Готово.")


def _enable_hidpi() -> None:
    """Чёткий шрифт на HiDPI-экранах Windows (иначе Tk рисует «мыльно»)."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # type: ignore[attr-defined]
    except Exception:  # pragma: no cover - старые версии Windows
        pass


def launch_gui(config_path: Optional[str] = None) -> int:
    if not TK_AVAILABLE:
        raise RuntimeError(
            "Модуль tkinter недоступен в текущем Python. "
            "Установите Tk (например: brew install python-tk) или используйте CLI-режим."
        )
    _enable_hidpi()
    try:
        app = OperatorGUI(config_path)
    except Exception as exc:
        raise RuntimeError(f"Не удалось открыть графическое окно: {exc}") from exc
    app.mainloop()
    return 0
