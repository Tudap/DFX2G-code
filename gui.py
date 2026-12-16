"""Графический интерфейс оператора DFX2G-code (tkinter).

Окно позволяет выбрать DXF, толщину металла, привязку 0,0, назначить роли
слоям, и сформировать управляющую программу .tap с отображением статистики
и предупреждений.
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


if TK_AVAILABLE:

    class OperatorGUI(tk.Tk):
        """Главное окно оператора."""

        def __init__(self, config_path: Optional[str] = None):
            super().__init__()
            self.title(
                f"DFX2G-code {version.APP_VERSION} — "
                "управляющая программа для плазменного станка"
            )
            self._set_window_icon()
            self.geometry("980x780")
            self.minsize(860, 660)

            self.config_path = config_path
            self.config: Dict[str, Any] = settings.load_config(config_path)
            self.role_labels = settings.role_labels(self.config)
            self.role_label_to_code = {v: k for k, v in self.role_labels.items()}
            self.parsed: Optional[ParsedDxf] = None
            self.dxf_path: Optional[Path] = None
            self.layer_rows: List[Dict[str, Any]] = []

            self.dxf_var = tk.StringVar(value="Файл не выбран")
            self.thickness_var = tk.StringVar()
            self.origin_var = tk.StringVar()
            self.offset_x_var = tk.StringVar(value="0")
            self.offset_y_var = tk.StringVar(value="0")
            self.output_dir_var = tk.StringVar(value="")
            self.status_var = tk.StringVar(value="Выберите DXF-файл и настройте параметры.")

            self._build_ui()
            self._init_defaults()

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

            # 1. Выбор DXF
            file_frame = ttk.LabelFrame(outer, text="1. Чертёж DXF")
            file_frame.pack(fill="x", pady=(0, 6))
            self.dxf_entry = ttk.Entry(file_frame, textvariable=self.dxf_var, state="readonly")
            self.dxf_entry.pack(side="left", fill="x", expand=True, padx=8, pady=8)
            ttk.Button(file_frame, text="Выбрать DXF...", command=self.choose_dxf).pack(
                side="right", padx=8, pady=8
            )

            # 2. Толщина и привязка 0,0
            params_frame = ttk.Frame(outer)
            params_frame.pack(fill="x", pady=(0, 6))

            thickness_frame = ttk.LabelFrame(params_frame, text="2. Толщина металла, мм")
            thickness_frame.pack(side="left", fill="both", expand=True, padx=(0, 4))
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
                ).pack(side="left", padx=6, pady=6)

            origin_frame = ttk.LabelFrame(params_frame, text="3. Привязка X=0, Y=0")
            origin_frame.pack(side="left", fill="both", expand=True, padx=(4, 0))
            for code in ("bottom-left", "center", "dxf"):
                ttk.Radiobutton(
                    origin_frame,
                    text=ORIGIN_LABELS[code],
                    value=code,
                    variable=self.origin_var,
                ).pack(anchor="w", padx=8, pady=1)

            offset_frame = ttk.Frame(params_frame)
            offset_frame.pack(side="left", fill="y", padx=(8, 0))
            ttk.Label(offset_frame, text="Сдвиг X, мм:").grid(row=0, column=0, sticky="e", pady=2)
            ttk.Entry(offset_frame, textvariable=self.offset_x_var, width=8).grid(
                row=0, column=1, sticky="w", pady=2
            )
            ttk.Label(offset_frame, text="Сдвиг Y, мм:").grid(row=1, column=0, sticky="e", pady=2)
            ttk.Entry(offset_frame, textvariable=self.offset_y_var, width=8).grid(
                row=1, column=1, sticky="w", pady=2
            )

            # 3. Слои
            layers_frame = ttk.LabelFrame(outer, text="4. Слои DXF и роли")
            layers_frame.pack(fill="both", expand=True, pady=(0, 6))

            header = ttk.Frame(layers_frame)
            header.pack(fill="x", padx=8, pady=(6, 2))
            ttk.Label(header, text="Слой", width=32).pack(side="left")
            ttk.Label(header, text="Объектов", width=12).pack(side="left")
            ttk.Label(header, text="Роль").pack(side="left")

            canvas_wrap = ttk.Frame(layers_frame)
            canvas_wrap.pack(fill="both", expand=True, padx=8, pady=(0, 6))
            self.layers_canvas = tk.Canvas(canvas_wrap, highlightthickness=0, height=190)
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

            # 4. Папка сохранения
            out_frame = ttk.Frame(outer)
            out_frame.pack(fill="x", pady=(0, 6))
            ttk.Label(out_frame, text="Папка сохранения .tap (необязательно):").pack(
                side="left", padx=(0, 6)
            )
            ttk.Entry(out_frame, textvariable=self.output_dir_var).pack(
                side="left", fill="x", expand=True, padx=(0, 6)
            )
            ttk.Button(out_frame, text="Обзор...", command=self.choose_output_dir).pack(side="right")
            ttk.Label(
                outer,
                text="Если папка не указана, .tap сохраняется рядом с исходным DXF. "
                "Имя файла: <имя>_<толщина>мм.tap",
                foreground="#555555",
            ).pack(anchor="w", pady=(0, 6))

            # 5. Кнопка запуска
            action_frame = ttk.Frame(outer)
            action_frame.pack(fill="x", pady=(0, 6))
            ttk.Button(
                action_frame, text="Сформировать .tap", command=self.generate
            ).pack(side="left")
            ttk.Label(
                action_frame, textvariable=self.status_var, foreground="#0B5CAD"
            ).pack(side="left", padx=12)

            # 6. Лог
            log_frame = ttk.LabelFrame(outer, text="Журнал")
            log_frame.pack(fill="both", expand=True)
            self.log_text = tk.Text(log_frame, height=9, state="disabled", wrap="word")
            log_scroll = ttk.Scrollbar(log_frame, orient="vertical", command=self.log_text.yview)
            self.log_text.configure(yscrollcommand=log_scroll.set)
            self.log_text.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=8)
            log_scroll.pack(side="right", fill="y", padx=(0, 8), pady=8)

            self._configure_canvas_scroll()

        def _configure_canvas_scroll(self) -> None:
            def _on_mousewheel(event):
                self.layers_canvas.yview_scroll(int(-event.delta / 3), "units")

            self.layers_canvas.bind("<Enter>", lambda _e: self.layers_canvas.bind_all("<MouseWheel>", _on_mousewheel))
            self.layers_canvas.bind("<Leave>", lambda _e: self.layers_canvas.unbind_all("<MouseWheel>"))

        def _init_defaults(self) -> None:
            mode = self.config.get("origin", {}).get("default", "bottom-left")
            try:
                canonical = geometry_engine.normalize_origin_mode(mode)
            except Exception:
                canonical = "bottom-left"
            self.origin_var.set(canonical)
            self.offset_x_var.set(str(self.config.get("origin", {}).get("offset_x", 0)))
            self.offset_y_var.set(str(self.config.get("origin", {}).get("offset_y", 0)))
            self.log("DFX2G-code готов к работе. Постпроцессор: "
                     + str(self.config.get("post_processor", "")))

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
            self.dxf_var.set(str(path))
            self._rebuild_layers()
            self.status_var.set(
                f"DXF загружен: слоёв {len(parsed.layers)}. Проверьте роли слоёв."
            )
            self.log(f"Загружен DXF: {path}")
            for warning in parsed.warnings:
                self.log(f"Предупреждение: {warning}")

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
                ttk.Label(row, text=layer.name, width=32).pack(side="left")
                ttk.Label(row, text=str(layer.entity_count), width=12).pack(side="left")
                combo = ttk.Combobox(
                    row, textvariable=var, values=values, state="readonly", width=18
                )
                combo.pack(side="left")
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

        def _parse_offset(self, var: tk.StringVar, label: str) -> float:
            raw = var.get().strip().replace(",", ".")
            if not raw:
                return 0.0
            try:
                return float(raw)
            except ValueError:
                raise ValueError(f"Некорректное значение сдвига {label}: {var.get()!r}")

        def generate(self) -> None:
            if self.dxf_path is None or self.parsed is None:
                messagebox.showwarning("Нет DXF", "Сначала выберите DXF-файл.")
                return
            roles: Dict[str, str] = {}
            for row in self.layer_rows:
                label = row["var"].get()
                code = self.role_label_to_code.get(label, "none")
                roles[row["name"]] = code
            try:
                offset_x = self._parse_offset(self.offset_x_var, "X")
                offset_y = self._parse_offset(self.offset_y_var, "Y")
                output_dir = self.output_dir_var.get().strip() or None
                self.status_var.set("Формирование .tap...")
                self.update_idletasks()
                result = converter.convert(
                    self.dxf_path,
                    self.thickness_var.get(),
                    roles=roles,
                    origin=self.origin_var.get(),
                    output_dir=output_dir,
                    offset_x=offset_x,
                    offset_y=offset_y,
                    config=self.config,
                )
            except Exception as exc:
                self.status_var.set("Ошибка формирования .tap")
                self.log(f"ОШИБКА: {exc}")
                messagebox.showerror("Ошибка формирования .tap", str(exc))
                return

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
