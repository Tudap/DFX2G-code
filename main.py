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
import sys
from pathlib import Path
from typing import Dict, Optional, Sequence

import converter
import dxf_parser
import geometry_engine
import settings
from converter import ConversionError
from dxf_parser import DxfParseError
from geometry_engine import GeometryError
from settings import ConfigError


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dfx2gcode",
        description=(
            "DFX2G-code: конвертация плоских DXF в управляющие программы .tap "
            "для плазменного станка Mach3 (Selco Genesis 35, без оси Z)."
        ),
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
    parser = build_parser()
    args = parser.parse_args(argv)

    # Если DXF не указан — запускаем GUI (штатный режим для оператора).
    if not args.dxf:
        try:
            import gui

            return gui.launch_gui(args.config)
        except (ConfigError, RuntimeError) as exc:
            print(f"Ошибка: {exc}", file=sys.stderr)
            return 1

    try:
        return run_cli(args)
    except (ConfigError, DxfParseError, GeometryError, ConversionError, OSError, ValueError) as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
