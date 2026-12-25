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
import path_model as pm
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


@dataclass
class ConversionPlan:
    """Пересчитываемый план раскроя для GUI, CLI и предпросмотра.

    План хранит разобранную геометрию, смещённые контуры и траектории. При
    переносе точки врезки достаточно изменить ``lead_overrides`` и вызвать
    :meth:`rebuild`: lead-in/lead-out и текст G-кода пересчитываются без
    повторного чтения DXF.
    """

    config: Dict[str, Any]
    dxf_path: Path
    thickness_key: str
    mode_cfg: Dict[str, Any]
    parsed: ParsedDxf
    roles: Dict[str, str]
    base_warnings: List[str]
    drill_points: List[PointFeature]
    moved_by_role: Dict[str, List[ContourFeature]]
    origin_shift: OriginShift
    output_path: Path
    lead_overrides: Dict[str, float] = field(default_factory=dict)
    toolpaths_by_role: Dict[str, List[Toolpath]] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)
    code: str = ""
    date_str: Optional[str] = None

    def all_toolpaths(self) -> List[Toolpath]:
        """Все контуры в технологическом порядке: Внутрь, затем Наружу."""
        return list(self.toolpaths_by_role.get("inner", [])) + list(
            self.toolpaths_by_role.get("outer", [])
        )

    @property
    def has_geometry(self) -> bool:
        return bool(
            self.drill_points
            or self.moved_by_role.get("inner")
            or self.moved_by_role.get("outer")
        )

    @property
    def stats(self) -> Dict[str, int]:
        return {
            "drill_points": len(self.drill_points),
            "inner_contours": len(self.toolpaths_by_role.get("inner", [])),
            "outer_contours": len(self.toolpaths_by_role.get("outer", [])),
        }

    def _find_toolpath(self, key: str) -> Toolpath:
        for toolpath in self.all_toolpaths():
            if toolpath.key == key:
                return toolpath
        raise ValueError(f"Контур с идентификатором {key!r} не найден в плане")

    def rebuild(self) -> None:
        """Пересчитать траектории, врезки и G-код из текущих переопределений."""
        toolpath_warnings: List[str] = []
        self.toolpaths_by_role = geometry_engine.build_toolpaths(
            self.moved_by_role,
            self.mode_cfg,
            self.config,
            toolpath_warnings,
            lead_overrides=self.lead_overrides,
        )
        self.warnings = dedupe_warnings(self.base_warnings + toolpath_warnings)
        self.refresh_code()

    def refresh_code(self) -> str:
        self.code = gcode_generator.generate_program(
            config=self.config,
            thickness_key=self.thickness_key,
            thickness_cfg=self.mode_cfg,
            drill_points=self.drill_points,
            toolpaths_by_role=self.toolpaths_by_role,
            output_path=self.output_path,
            input_path=self.dxf_path,
            date_str=self.date_str,
        )
        return self.code

    def set_lead_fraction(self, key: str, fraction: float) -> Toolpath:
        """Перенести врезку контура в точку на доле длины его периметра."""
        self._find_toolpath(key)
        value = float(fraction)
        if not math.isfinite(value):
            raise ValueError(f"Некорректная позиция точки врезки: {fraction!r}")
        self.lead_overrides[key] = value % 1.0
        self.rebuild()
        return self._find_toolpath(key)

    def move_lead(self, key: str, point: Tuple[float, float]) -> Tuple[Toolpath, float]:
        """Перенести врезку в ближайшую к ``point`` точку контура."""
        toolpath = self._find_toolpath(key)
        if toolpath.base_loop is None:
            raise ValueError(f"Контур {key!r} не имеет полного смещённого периметра")
        _nearest, fraction, _distance = pm.loop_nearest_point(toolpath.base_loop, point)
        updated = self.set_lead_fraction(key, fraction)
        return updated, fraction

    def reset_leads(self) -> None:
        """Вернуть все точки врезки к автоматическому положению."""
        self.lead_overrides.clear()
        self.rebuild()

    def to_result(self) -> "ConversionResult":
        return ConversionResult(
            output_path=str(self.output_path),
            code=self.code,
            stats=self.stats,
            warnings=list(self.warnings),
            roles=dict(self.roles),
            origin_shift=self.origin_shift,
        )

    def write(self) -> "ConversionResult":
        """Записать текущий G-код в .tap (cp1251, CRLF) и вернуть результат."""
        self.refresh_code()
        self.output_path.parent.mkdir(parents=True, exist_ok=True)
        self.output_path.write_bytes(gcode_generator.encode_tap(self.code))
        return self.to_result()


def build_plan(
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
    lead_overrides: Optional[Dict[str, float]] = None,
    strict: bool = True,
) -> ConversionPlan:
    """Подготовить пересчитываемый план: DXF → геометрия → траектории → код.

    ``strict=False`` позволяет открыть предпросмотр, даже когда роли слоёв
    ещё не назначены (будет показана только исходная геометрия DXF).
    """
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

    has_geometry = bool(
        drill_points or contours_by_role["inner"] or contours_by_role["outer"]
    )
    if not has_geometry:
        message = (
            "Нет активной геометрии для обработки. Выберите роль слоя "
            "(Кернение / Внутрь / Наружу) или проверьте содержимое DXF."
        )
        if strict:
            raise ConversionError(message)
        warnings.append(
            "Активная геометрия не выбрана — назначьте роли слоёв "
            "(Кернение / Внутрь / Наружу), чтобы построить траектории."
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

    output_path = build_output_path(
        dxf_path, thickness_key, config, output_dir=output_dir, output_file=output_file
    )
    plan = ConversionPlan(
        config=config,
        dxf_path=Path(dxf_path).expanduser(),
        thickness_key=thickness_key,
        mode_cfg=mode_cfg,
        parsed=parsed,
        roles=resolved_roles,
        base_warnings=warnings,
        drill_points=drill_points,
        moved_by_role=moved_by_role,
        origin_shift=shift,
        output_path=output_path,
        lead_overrides=dict(lead_overrides or {}),
        date_str=date_str,
    )
    plan.rebuild()
    return plan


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
    plan = build_plan(
        dxf_path=dxf_path,
        thickness=thickness,
        roles=roles,
        origin=origin,
        output_dir=output_dir,
        output_file=output_file,
        offset_x=offset_x,
        offset_y=offset_y,
        config=config,
        date_str=date_str,
    )
    return plan.write()
