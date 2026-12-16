"""Высокоуровневый конвейер преобразования DXF → .tap.

Связывает разбор DXF, геометрический движок и генератор G-кода. Используется
и CLI (main.py), и графическим интерфейсом (gui.py), и тестами.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import dxf_parser
import geometry_engine
import gcode_generator
import settings
from dxf_parser import ContourFeature, ParsedDxf, PointFeature
from geometry_engine import OriginShift, Toolpath


class ConversionError(Exception):
    """Ошибка преобразования (нет активной геометрии, неверные параметры и т.п.)."""


@dataclass
class ConversionResult:
    output_path: str
    code: str
    stats: Dict[str, int] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)
    roles: Dict[str, str] = field(default_factory=dict)
    origin_shift: Optional[OriginShift] = None


def resolve_roles(
    parsed: ParsedDxf,
    role_overrides: Optional[Dict[str, str]],
    config: Dict[str, Any],
) -> Dict[str, str]:
    """Определить роль каждого слоя DXF.

    ``role_overrides`` содержит слой → роль (код или русская подпись). Слои без
    явного указания получают автоподсказку по имени (см. roles.auto_hints).
    """
    layer_names = [layer.name for layer in parsed.layers]
    overrides: Dict[str, str] = {}
    if role_overrides:
        for layer, raw_role in role_overrides.items():
            if layer not in parsed.geometry:
                raise ConversionError(
                    f"Слой {layer!r} отсутствует в DXF. Слои файла: {', '.join(layer_names)}"
                )
            role = settings.role_from_label(raw_role, config)
            if role is None:
                allowed = ", ".join(settings.role_labels(config).values())
                raise ConversionError(
                    f"Неизвестная роль {raw_role!r} для слоя {layer!r}. Допустимо: {allowed}"
                )
            overrides[layer] = role

    result: Dict[str, str] = {}
    for name in layer_names:
        if name in overrides:
            result[name] = overrides[name]
        else:
            result[name] = settings.suggest_role(name, config)
    # нестандартные слои, встретившиеся у сущностей, но не объявленные в таблице
    for name in parsed.geometry.keys():
        if name not in result:
            result[name] = overrides.get(name, settings.suggest_role(name, config))
    return result


def parse_layers_spec(spec: Optional[str], config: Dict[str, Any]) -> Dict[str, str]:
    """Разобрать CLI-строку ``--layers`` вида ``"Layer1=outer,Layer2=inner"``."""
    if not spec:
        return {}
    result: Dict[str, str] = {}
    for chunk in re.split(r"[;,]", spec):
        chunk = chunk.strip()
        if not chunk:
            continue
        if "=" not in chunk:
            raise ConversionError(
                f"Неверный формат --layers: {chunk!r}. Ожидается 'ПОРОГ=роль' "
                "(роли: outer, inner, drill, none или русские названия)"
            )
        layer, role = chunk.split("=", 1)
        layer = layer.strip()
        role = role.strip()
        if not layer or not role:
            raise ConversionError(f"Пустое имя слоя или роли в --layers: {chunk!r}")
        if settings.role_from_label(role, config) is None:
            allowed = ", ".join(settings.role_labels(config).values())
            raise ConversionError(
                f"Неизвестная роль {role!r} для слоя {layer!r}. Допустимо: {allowed}"
            )
        result[layer] = role
    return result


def _dedupe_points(points: Sequence[PointFeature], tolerance: float) -> List[PointFeature]:
    """Глобальная дедупликация точек кернения (пространственная сетка, без лимита)."""
    cell = max(tolerance, 1e-6)
    buckets: Dict[Tuple[int, int], List[PointFeature]] = {}
    result: List[PointFeature] = []
    for pt in points:
        gx = int(math.floor(pt.x / cell))
        gy = int(math.floor(pt.y / cell))
        duplicate = False
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for other in buckets.get((gx + dx, gy + dy), []):
                    if math.hypot(pt.x - other.x, pt.y - other.y) <= tolerance:
                        duplicate = True
                        break
                if duplicate:
                    break
            if duplicate:
                break
        if not duplicate:
            buckets.setdefault((gx, gy), []).append(pt)
            result.append(pt)
    return result


def dedupe_warnings(warnings: Sequence[str]) -> List[str]:
    seen = set()
    result: List[str] = []
    for warning in warnings:
        if warning not in seen:
            seen.add(warning)
            result.append(warning)
    return result


def build_output_path(
    dxf_path: str | Path,
    thickness: Any,
    config: Dict[str, Any],
    output_dir: Optional[str | Path] = None,
    output_file: Optional[str | Path] = None,
) -> Path:
    """Построить путь выходного файла ``<имя>_<толщина>мм.tap``."""
    dxf_path = Path(dxf_path).expanduser()
    thickness_key = settings.normalize_thickness_key(thickness)
    if output_file is not None:
        out = Path(output_file).expanduser()
        if out.is_dir():
            directory = out
        else:
            return out
    else:
        directory = Path(output_dir).expanduser() if output_dir else dxf_path.parent
    output_cfg = config.get("output", {})
    template = output_cfg.get("filename_template", "{stem}_{thickness}мм.tap")
    name = template.format(stem=dxf_path.stem, thickness=thickness_key)
    return directory / name


def convert(
    dxf_path: str | Path,
    thickness: Any,
    roles: Optional[Dict[str, str]] = None,
    origin: Optional[str] = None,
    output_dir: Optional[str | Path] = None,
    output_file: Optional[str | Path] = None,
    offset_x: Optional[float] = None,
    offset_y: Optional[float] = None,
    config: Optional[Dict[str, Any]] = None,
    date_str: Optional[str] = None,
) -> ConversionResult:
    """Полный цикл: DXF → геометрия → G-код → запись .tap."""
    if config is None:
        config = settings.load_config()

    thickness_key = settings.normalize_thickness_key(thickness)
    mode_cfg = settings.get_thickness_settings(config, thickness_key)

    parsed = dxf_parser.load_dxf(dxf_path, config)
    warnings: List[str] = list(parsed.warnings)

    resolved_roles = resolve_roles(parsed, roles, config)

    drill_points: List[PointFeature] = []
    contours_by_role: Dict[str, List[ContourFeature]] = {"inner": [], "outer": []}

    for layer_name, geom in parsed.geometry.items():
        role = resolved_roles.get(layer_name, "none")
        pts, conts, layer_warnings = dxf_parser.interpret_layer(geom, role, config)
        warnings.extend(layer_warnings)
        if role == "drill":
            drill_points.extend(pts)
        elif role in ("inner", "outer"):
            contours_by_role[role].extend(conts)

    dedupe_tol = float(config.get("drill", {}).get("point_dedupe_tolerance", 0.5))
    drill_points = _dedupe_points(drill_points, dedupe_tol)

    if not drill_points and not contours_by_role["inner"] and not contours_by_role["outer"]:
        raise ConversionError(
            "Нет активной геометрии для обработки. Выберите роль слоя "
            "(Кернение / Внутрь / Наружу) или проверьте содержимое DXF."
        )

    origin_cfg = config.get("origin", {})
    origin_mode = origin if origin is not None else origin_cfg.get("default", "bottom-left")
    off_x = float(origin_cfg.get("offset_x", 0.0)) if offset_x is None else float(offset_x)
    off_y = float(origin_cfg.get("offset_y", 0.0)) if offset_y is None else float(offset_y)

    all_contours_for_bbox = contours_by_role["inner"] + contours_by_role["outer"]
    drill_points, moved_contours, shift = geometry_engine.apply_origin(
        drill_points, all_contours_for_bbox, origin_mode, off_x, off_y
    )
    inner_count = len(contours_by_role["inner"])
    moved_by_role = {
        "inner": moved_contours[:inner_count],
        "outer": moved_contours[inner_count:],
    }

    toolpaths: Dict[str, List[Toolpath]] = geometry_engine.build_toolpaths(
        moved_by_role, mode_cfg, config, warnings
    )

    output_path = build_output_path(
        dxf_path, thickness_key, config, output_dir=output_dir, output_file=output_file
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)

    code = gcode_generator.generate_program(
        config=config,
        thickness_key=thickness_key,
        thickness_cfg=mode_cfg,
        drill_points=drill_points,
        toolpaths_by_role=toolpaths,
        output_path=output_path,
        input_path=dxf_path,
        date_str=date_str,
    )

    output_path.write_text(code, encoding="utf-8", newline="\n")

    stats = {
        "drill_points": len(drill_points),
        "inner_contours": len(toolpaths.get("inner", [])),
        "outer_contours": len(toolpaths.get("outer", [])),
    }
    return ConversionResult(
        output_path=str(output_path),
        code=code,
        stats=stats,
        warnings=dedupe_warnings(warnings),
        roles=resolved_roles,
        origin_shift=shift,
    )
