"""Загрузка и объединение настроек DFX2G-code.

Все режимы резки, задержки, подачи и шаблоны G-кода хранятся в ``config.json``.
Пользовательский файл конфигурации может содержать только часть полей: недостающие
поля берутся из встроенного ``config.json`` (обратная совместимость при добавлении
новых параметров).
"""

from __future__ import annotations

import copy
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, Optional

ROLE_ORDER = ("drill", "inner", "outer")


class ConfigError(Exception):
    """Ошибка чтения или проверки конфигурации."""


def app_base_dir() -> Path:
    """Каталог приложения (рядом с main.py или рядом с exe при сборке PyInstaller)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def bundled_resource_dir() -> Path:
    """Каталог встроенных ресурсов (в PyInstaller onefile — временная папка распаковки)."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass)
    return app_base_dir()


def default_config_path() -> Path:
    """Путь к config.json по умолчанию.

    Порядок поиска:
    1. переменная окружения ``DFX2GCODE_CONFIG``;
    2. ``config.json`` рядом с исполняемым файлом / main.py (удобно для правки оператором);
    3. встроенный ``config.json`` из сборки PyInstaller.
    """
    env_path = os.environ.get("DFX2GCODE_CONFIG")
    if env_path:
        return Path(env_path).expanduser()
    local = app_base_dir() / "config.json"
    if local.exists():
        return local
    if getattr(sys, "frozen", False) and sys.platform == "darwin":
        # macOS .app: ищем редактируемый config.json рядом с бандлом (dist/config.json)
        exe = Path(sys.executable).resolve()
        for parent in exe.parents:
            if parent.suffix == ".app":
                candidate = parent.parent / "config.json"
                if candidate.exists():
                    return candidate
                break
    return bundled_resource_dir() / "config.json"


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    result = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def _read_json(path: Path) -> Dict[str, Any]:
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        raise ConfigError(f"Файл конфигурации не найден: {path}") from None
    except json.JSONDecodeError as exc:
        raise ConfigError(f"Ошибка синтаксиса JSON в {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"Корень config.json должен быть объектом: {path}")
    return data


def load_config(path: Optional[str | Path] = None) -> Dict[str, Any]:
    """Загрузить config.json, дополнив отсутствующие поля встроенными значениями."""
    base_path = bundled_resource_dir() / "config.json"
    if not base_path.exists():
        base_path = app_base_dir() / "config.json"
    if not base_path.exists():
        raise ConfigError("Не найден встроенный config.json рядом с программой")

    base = _read_json(base_path)

    if path is None:
        user_path = default_config_path()
        if user_path.resolve() == base_path.resolve() or not user_path.exists():
            config = base
        else:
            config = _deep_merge(base, _read_json(user_path))
    else:
        user_path = Path(path).expanduser()
        config = _deep_merge(base, _read_json(user_path))

    validate_config(config)
    return config


def normalize_thickness_key(value: Any) -> str:
    """Привести толщину к ключу config.json: ``1``, ``1.5``, ``2``, ``3``."""
    try:
        number = float(str(value).replace(",", ".").strip())
    except (TypeError, ValueError):
        raise ConfigError(f"Некорректная толщина металла: {value!r}") from None
    if number <= 0:
        raise ConfigError(f"Толщина металла должна быть положительной: {value!r}")
    return format(number, "g")


def get_thickness_settings(config: Dict[str, Any], thickness: Any) -> Dict[str, Any]:
    key = normalize_thickness_key(thickness)
    thicknesses = config.get("thicknesses", {})
    if key not in thicknesses:
        available = ", ".join(sorted(thicknesses.keys(), key=lambda k: float(k)))
        raise ConfigError(
            f"Режим для толщины {key} мм не найден в config.json. Доступные толщины: {available}"
        )
    return thicknesses[key]


def suggest_role(layer_name: str, config: Dict[str, Any]) -> str:
    """Автоподсказка роли слоя по его имени (см. roles.auto_hints в config.json)."""
    name = (layer_name or "").upper()
    roles = config.get("roles", {})
    ignore = {str(item).upper() for item in roles.get("ignore_layers", ["DEFPOINTS", "0"])}
    if name in ignore:
        return roles.get("default", "none")
    for hint in roles.get("auto_hints", []):
        role = hint.get("role")
        for pattern in hint.get("patterns", []):
            if str(pattern).upper() in name:
                return role
    return roles.get("default", "none")


def role_labels(config: Dict[str, Any]) -> Dict[str, str]:
    labels = config.get("roles", {}).get("labels", {})
    return {
        "outer": labels.get("outer", "Наружу"),
        "inner": labels.get("inner", "Внутрь"),
        "drill": labels.get("drill", "Кернение"),
        "none": labels.get("none", "Не резать"),
    }


def role_from_label(text: str, config: Dict[str, Any]) -> Optional[str]:
    """Преобразовать русскую подпись или внутренний код роли в код роли."""
    if not text:
        return None
    raw = str(text).strip()
    lowered = raw.lower()
    aliases = {
        "outer": "outer", "outside": "outer", "наружу": "outer", "наруж": "outer",
        "inner": "inner", "inside": "inner", "внутрь": "inner", "внутр": "inner",
        "drill": "drill", "point": "drill", "кернение": "drill", "керн": "drill",
        "none": "none", "skip": "none", "не резать": "none",
    }
    if lowered in aliases:
        return aliases[lowered]
    for code, label in role_labels(config).items():
        if label.lower() == lowered:
            return code
    return None


def validate_config(config: Dict[str, Any]) -> None:
    required_top = ("post_processor", "line_numbers", "format", "header", "commands",
                    "operation_comments", "origin", "geometry", "roles", "thicknesses")
    missing = [key for key in required_top if key not in config]
    if missing:
        raise ConfigError(f"В config.json отсутствуют обязательные разделы: {', '.join(missing)}")

    if not isinstance(config.get("header"), list) or not config.get("header"):
        raise ConfigError("В config.json раздел 'header' должен быть непустым списком строк")
    for key in ("line_numbers", "format", "commands", "operation_comments",
                "origin", "geometry", "roles"):
        if not isinstance(config.get(key), dict):
            raise ConfigError(f"В config.json раздел '{key}' должен быть объектом")

    thicknesses = config.get("thicknesses")
    if not isinstance(thicknesses, dict) or not thicknesses:
        raise ConfigError("В config.json не задан ни один режим толщины в разделе 'thicknesses'")

    required_thickness = (
        "kerf", "feed_outer", "feed_inner", "pierce_delay_cut",
        "lead_in", "lead_out", "drill_pierce_delay", "drill_post_delay",
    )
    for key, mode in thicknesses.items():
        if not isinstance(mode, dict):
            raise ConfigError(f"Режим толщины {key!r} должен быть объектом")
        lost = [field for field in required_thickness if field not in mode]
        if lost:
            raise ConfigError(
                f"В режиме толщины {key!r} отсутствуют поля: {', '.join(lost)}"
            )
        for field in ("lead_in", "lead_out"):
            lead = mode.get(field)
            if not isinstance(lead, dict) or "type" not in lead or "length" not in lead:
                raise ConfigError(
                    f"В режиме толщины {key!r} поле {field!r} должно содержать type и length"
                )
            if str(lead["type"]).lower() not in ("arc", "tangent", "none"):
                raise ConfigError(
                    f"Недопустимый тип {field} для толщины {key}: {lead['type']!r} "
                    "(разрешено: arc, tangent, none)"
                )
        if float(mode["kerf"]) < 0:
            raise ConfigError(f"kerf для толщины {key} не может быть отрицательным")
