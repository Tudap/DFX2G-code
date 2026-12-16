"""Точка входа DFX2G-code.

Запуск без аргументов открывает графический интерфейс оператора.
CLI-режим (без открытия окна):

    python main.py --dxf деталь.dxf --thickness 3 --origin bottom-left \
        --layers "DRILL=drill,HOLE=inner,OUTER=outer" --out ./tap

Допустимые значения ``--origin``: bottom-left (левый нижний угол), center
(центр детали), dxf (как в DXF). ``--layers`` можно не указывать — роли слоёв
будут подобраны автоматически по именам.
"""

from __future__ import annotations

import argparse
import io
import os
import sys
import tempfile
from pathlib import Path
from typing import Dict, Optional, Sequence

import converter
import dxf_parser
import geometry_engine
import settings
import version
from converter import ConversionError
from dxf_parser import DxfParseError
from geometry_engine import GeometryError
from settings import ConfigError

# В GUI-сборке PyInstaller (console=False) консоли нет: sys.stdout и sys.stderr
# равны None, поэтому весь вывод уводится в файл журнала, а результат CLI-прогона
# показывается окном сообщения. Наличие консоли фиксируем до _ensure_streams(),
# чтобы обычный запуск из терминала вёл себя как раньше.
_CONSOLE_AVAILABLE = sys.stdout is not None and sys.stderr is not None
_LOG_STREAM: Optional[io.TextIOBase] = None
_LOG_PATH: Optional[Path] = None


def _log_candidates() -> Sequence[Path]:
    """Куда писать журнал, если консоли нет (в порядке предпочтения)."""
    name = "dfx2gcode.log"
    candidates = []
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        if base:
            candidates.append(Path(base) / "DFX2G-code" / name)
    elif sys.platform == "darwin":
        candidates.append(Path.home() / "Library" / "Logs" / name)
    candidates.append(settings.app_base_dir() / name)
    candidates.append(Path(tempfile.gettempdir()) / name)
    return candidates


def _ensure_streams() -> None:
    """Подставить замену отсутствующему stdout/stderr в windowed-сборке."""
    global _LOG_STREAM, _LOG_PATH
    if _CONSOLE_AVAILABLE or _LOG_STREAM is not None:
        return
    for candidate in _log_candidates():
        try:
            candidate.parent.mkdir(parents=True, exist_ok=True)
            stream = candidate.open("a", encoding="utf-8", buffering=1)
        except OSError:
            continue
        _LOG_STREAM, _LOG_PATH = stream, candidate
        message = f"--- {_describe_startup()} ---"
        try:
            stream.write(message + "\n")
        except OSError:
            pass
        break
    if _LOG_STREAM is None:
        _LOG_STREAM = io.StringIO()
    sys.stdout = _LOG_STREAM
    sys.stderr = _LOG_STREAM


def _describe_startup() -> str:
    import datetime

    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    argv = " ".join(sys.argv[1:])
    return f"{stamp} {version.APP_NAME} {version.APP_VERSION} pid={os.getpid()} args={argv!r}"


class _Tee:
    """Писать одновременно в журнал и в буфер для показа итога окном."""

    def __init__(self, *streams: Optional[io.TextIOBase]) -> None:
        self._streams = [stream for stream in streams if stream is not None]

    def write(self, data: str) -> int:
        for stream in self._streams:
            try:
                stream.write(data)
            except Exception:  # pragma: no cover - журнал не должен ломать работу
                pass
        return len(data)

    def flush(self) -> None:
        for stream in self._streams:
            try:
                stream.flush()
            except Exception:  # pragma: no cover
                pass


def _show_message(text: str, *, ok: bool) -> None:
    """Показать итог CLI-прогона окном (только в сборке без консоли)."""
    try:
        from tkinter import messagebox

        if ok:
            messagebox.showinfo(version.APP_NAME, text)
        else:
            messagebox.showerror(version.APP_NAME, text)
    except Exception:  # pragma: no cover - окно недоступно в headless-среде
        pass


def _report_error(message: str) -> None:
    """Сообщить об ошибке в консоль или окном, если консоли нет."""
    print(message, file=sys.stderr)
    if not _CONSOLE_AVAILABLE:
        _show_message(message, ok=False)


def _force_utf8_streams() -> None:
    """Перевести stdout/stderr в UTF-8.

    На Windows консоль/пайп по умолчанию используют cp1252/cp866, и печать
    русского текста (в том числе при перенаправлении вывода) падает с
    UnicodeEncodeError. ``reconfigure`` доступен с Python 3.7.
    """
    if not _CONSOLE_AVAILABLE:
        return
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # pragma: no cover - поток может быть уже закрыт
            pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dfx2gcode",
        description=(
            "DFX2G-code: конвертация плоских DXF в управляющие программы .tap "
            "для плазменного станка Mach3 (Selco Genesis 35, без оси Z)."
        ),
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {version.APP_VERSION}",
    )
    parser.add_argument("--dxf", help="Путь к исходному DXF-файлу (CLI-режим)")
    parser.add_argument(
        "--thickness",
        help="Толщина металла, мм: 1, 1.5, 2 или 3 (режим из config.json)",
    )
    parser.add_argument(
        "--origin",
        default=None,
        help="Привязка 0,0: bottom-left | center | dxf (по умолчанию из config.json)",
    )
    parser.add_argument(
        "--layers",
        default=None,
        help="Роли слоёв: 'Слой=роль,Слой2=роль'. Роли: outer, inner, drill, none "
             "или русские названия (Наружу, Внутрь, Кернение, Не резать). "
             "Неуказанные слои определяются автоматически по имени.",
    )
    parser.add_argument(
        "--out",
        default=None,
        help="Папка для сохранения .tap (или полный путь к файлу *.tap). "
             "По умолчанию — рядом с DXF.",
    )
    parser.add_argument("--offset-x", type=float, default=None, help="Пользовательский сдвиг X, мм")
    parser.add_argument("--offset-y", type=float, default=None, help="Пользовательский сдвиг Y, мм")
    parser.add_argument("--config", default=None, help="Путь к пользовательскому config.json")
    parser.add_argument(
        "--no-dialog",
        action="store_true",
        help="не показывать окно с итогом (для автоматических прогонов собранной версии)",
    )
    parser.add_argument(
        "--list-layers",
        action="store_true",
        help="Только показать слои DXF, количество объектов и автоподсказку ролей",
    )
    return parser


def _print_layers(parsed: dxf_parser.ParsedDxf, config: Dict) -> None:
    labels = settings.role_labels(config)
    print(f"DXF: {parsed.path}")
    print(f"{'Слой':<30} {'Объектов':>10}  {'Автоподсказка роли'}")
    print("-" * 66)
    for layer in parsed.layers:
        role = settings.suggest_role(layer.name, config)
        print(f"{layer.name:<30} {layer.entity_count:>10}  {labels.get(role, role)}")


def run_cli(args: argparse.Namespace) -> int:
    config = settings.load_config(args.config)

    if args.list_layers:
        if not args.dxf:
            raise ConversionError("Для --list-layers требуется --dxf")
        parsed = dxf_parser.load_dxf(args.dxf, config)
        _print_layers(parsed, config)
        return 0

    if not args.thickness:
        raise ConversionError("В CLI-режиме обязательно укажите --thickness (1, 1.5, 2 или 3)")

    origin = geometry_engine.normalize_origin_mode(args.origin) if args.origin else None
    layer_roles: Optional[Dict[str, str]] = None
    if args.layers:
        layer_roles = converter.parse_layers_spec(args.layers, config)

    output_dir = None
    output_file = None
    if args.out:
        out_path = Path(args.out).expanduser()
        if out_path.suffix.lower() == ".tap":
            output_file = out_path
        else:
            output_dir = out_path

    result = converter.convert(
        dxf_path=args.dxf,
        thickness=args.thickness,
        roles=layer_roles,
        origin=origin,
        output_dir=output_dir,
        output_file=output_file,
        offset_x=args.offset_x,
        offset_y=args.offset_y,
        config=config,
    )

    thickness_key = settings.normalize_thickness_key(args.thickness)
    origin_mode = result.origin_shift.mode if result.origin_shift else "-"
    print(f"DXF: {Path(args.dxf).expanduser()}")
    print(f"Толщина: {thickness_key} мм, привязка 0,0: {origin_mode}")
    if result.origin_shift is not None:
        print(
            f"Сдвиг координат: X={result.origin_shift.dx:.4f}, "
            f"Y={result.origin_shift.dy:.4f} мм"
        )
    print("Роли слоёв:")
    labels = settings.role_labels(config)
    for layer, role in result.roles.items():
        print(f"  {layer} → {labels.get(role, role)}")
    print(f"Создан файл УП: {result.output_path}")
    print(
        "Статистика: кернение — {drill_points} точек, внутрь — {inner_contours} "
        "контуров, наружу — {outer_contours} контуров".format(**result.stats)
    )
    if result.warnings:
        print("Предупреждения:")
        for warning in result.warnings:
            print(f"  - {warning}")
    else:
        print("Предупреждений нет.")
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    _ensure_streams()
    _force_utf8_streams()
    parser = build_parser()
    args = parser.parse_args(argv)

    # Если DXF не указан — запускаем GUI (штатный режим для оператора).
    if not args.dxf:
        try:
            import gui

            return gui.launch_gui(args.config)
        except (ConfigError, RuntimeError) as exc:
            _report_error(f"Ошибка: {exc}")
            return 1
        except Exception as exc:  # pragma: no cover - защита от «тихого» падения
            _report_error(f"Непредвиденная ошибка: {exc}")
            return 1

    # CLI-режим в сборке без консоли: итог показываем окном сообщения.
    if not _CONSOLE_AVAILABLE:
        return _run_cli_windowed(args)

    try:
        return run_cli(args)
    except (ConfigError, DxfParseError, GeometryError, ConversionError, OSError, ValueError) as exc:
        _report_error(f"Ошибка: {exc}")
        return 1


def _run_cli_windowed(args: argparse.Namespace) -> int:
    """CLI-прогон без консоли: журнал + окно с итогом."""
    buffer = io.StringIO()
    out_stream, err_stream = sys.stdout, sys.stderr
    sys.stdout = sys.stderr = _Tee(out_stream, buffer)  # type: ignore[assignment]
    try:
        code = run_cli(args)
        text = buffer.getvalue().strip()
    except (ConfigError, DxfParseError, GeometryError, ConversionError, OSError, ValueError) as exc:
        code = 1
        text = f"Ошибка: {exc}"
    finally:
        sys.stdout, sys.stderr = out_stream, err_stream
    silent = getattr(args, "no_dialog", False) or bool(os.environ.get("DFX2GCODE_NO_DIALOG"))
    if not silent:
        _show_message(text or "Готово.", ok=code == 0)
    return code


if __name__ == "__main__":
    sys.exit(main())
