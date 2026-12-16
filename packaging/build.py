#!/usr/bin/env python3
"""Сборка автономных сборок DFX2G-code.

Собирает PyInstaller-сборку (macOS ``.app`` + ``.dmg``/``.zip``,
Windows ``.exe`` + ``.zip``) так, чтобы оператору не нужно было ставить
Python, ezdxf, shapely и tkinter.

Запуск из корня проекта (в активированном venv с requirements-dev.txt):

    python packaging/build.py            # собрать и упаковать
    python packaging/build.py --no-archive   # только сборка в dist/
    python packaging/build.py --smoke        # + проверка CLI готовой сборки

Скрипт кроссплатформенный: собирать нужно на той ОС, для которой нужен
исполняемый файл (PyInstaller не кросс-компилирует). Windows-сборка
выполняется на windows-раннере GitHub Actions — см. .github/workflows/build.yml.
"""

from __future__ import annotations

import argparse
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGING = ROOT / "packaging"
SPEC = PACKAGING / "dfx2gcode.spec"
DIST = ROOT / "dist"
BUILD = ROOT / "build"
RELEASE = ROOT / "release"

APP_NAME = "DFX2G-code"

sys.path.insert(0, str(ROOT))
import version  # noqa: E402


class BuildError(RuntimeError):
    """Ошибка сборки с понятным оператору текстом."""


def platform_tag() -> str:
    """Тег платформы для имени архива: macos-arm64, windows-x86_64 и т.п."""
    machine = platform.machine().lower()
    arch = {
        "arm64": "arm64",
        "aarch64": "arm64",
        "x86_64": "x86_64",
        "amd64": "x86_64",
        "i386": "x86",
    }.get(machine, machine or "unknown")
    if sys.platform == "darwin":
        return f"macos-{arch}"
    if sys.platform == "win32":
        return f"windows-{arch}"
    raise BuildError(
        f"Платформа {sys.platform!r} не поддерживается: собирайте на macOS или Windows"
    )


def configure_streams() -> None:
    """UTF-8 для stdout/stderr: на Windows консоль по умолчанию cp1252/cp866."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def check_environment() -> None:
    if sys.version_info < (3, 10):
        raise BuildError(f"Нужен Python 3.10+, сейчас {sys.version.split()[0]}")
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        raise BuildError(
            "PyInstaller не установлен. Установите зависимости сборки:\n"
            f"  {sys.executable} -m pip install -r requirements-dev.txt"
        ) from None
    for asset in ("icon.icns", "icon.ico"):
        if not (PACKAGING / "assets" / asset).exists():
            raise BuildError(
                f"Нет файла packaging/assets/{asset}. "
                "Пересоберите иконки: python packaging/make_icons.py"
            )


def run_pyinstaller() -> None:
    print(f"→ PyInstaller: {SPEC.relative_to(ROOT)} ({platform_tag()})")
    command = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--log-level",
        "WARN",
        str(SPEC),
    ]
    # Кэш PyInstaller держим внутри build/, чтобы сборка не зависела от профиля
    # пользователя и работала в песочнице/CI.
    env = dict(os.environ)
    env.setdefault("PYINSTALLER_CONFIG_DIR", str(BUILD / "pyinstaller"))
    env.setdefault("PYTHONIOENCODING", "utf-8")
    result = subprocess.run(command, cwd=str(ROOT), env=env)
    if result.returncode != 0:
        raise BuildError(f"PyInstaller завершился с кодом {result.returncode}")


def app_bundle() -> Path:
    if sys.platform == "darwin":
        return DIST / f"{APP_NAME}.app"
    return DIST / APP_NAME


def executable() -> Path:
    if sys.platform == "darwin":
        return app_bundle() / "Contents" / "MacOS" / APP_NAME
    return app_bundle() / f"{APP_NAME}.exe"


def copy_editable_config() -> Path:
    """Положить редактируемый config.json рядом с программой."""
    target = (DIST if sys.platform == "darwin" else app_bundle()) / "config.json"
    shutil.copy2(ROOT / "config.json", target)
    return target


def readme_text() -> str:
    log_hint = (
        "%LOCALAPPDATA%\\DFX2G-code\\dfx2gcode.log"
        if sys.platform == "win32"
        else "~/Library/Logs/dfx2gcode.log"
    )
    if sys.platform == "win32":
        install = (
            "1. Распакуйте архив целиком (например, в C:\\DFX2G-code).\r\n"
            "2. Запустите DFX2G-code.exe двойным щелчком.\r\n"
            "3. Если Windows покажет «Windows защитила ваш компьютер»,\r\n"
            "   нажмите «Подробнее» → «Выполнить в любом случае».\r\n"
            "   Программа не подписана платным сертификатом — это ожидаемо.\r\n"
        )
        nothing = "Python, ezdxf, shapely и tkinter ставить не нужно — всё внутри папки."
    else:
        install = (
            "1. Перетащите DFX2G-code.app в папку «Программы» (Applications).\r\n"
            "2. Первый запуск: правый щелчок по приложению → «Открыть» → «Открыть».\r\n"
            "   Если macOS ругается на неизвестного разработчика, выполните в Терминале:\r\n"
            "   xattr -dr com.apple.quarantine /Applications/DFX2G-code.app\r\n"
        )
        nothing = (
            "Python, ezdxf, shapely и tkinter ставить не нужно — всё внутри приложения.\r\n"
            "Требуется macOS 11 или новее."
        )

    return (
        f"{APP_NAME} {version.APP_VERSION} — DXF → управляющая программа .tap\r\n"
        "для плазменной резки (Mach3, Selco Genesis 35).\r\n"
        "\r\n"
        "УСТАНОВКА\r\n"
        f"{install}\r\n"
        f"{nothing}\r\n"
        "\r\n"
        "ПОРЯДОК РАБОТЫ\r\n"
        "1. «Выбрать DXF...» — чертёж детали.\r\n"
        "2. Толщина металла: 1 / 1.5 / 2 / 3 мм.\r\n"
        "3. Привязка 0,0 и роли слоёв (Наружу / Внутрь / Кернение / Не резать).\r\n"
        "4. «Сформировать .tap» — файл сохраняется рядом с DXF либо в выбранную папку.\r\n"
        "\r\n"
        "НАСТРОЙКИ РЕЗКИ\r\n"
        "Файл config.json рядом с программой можно править Блокнотом (скорости,\r\n"
        "задержки, режимы по толщинам). После правки перезапустите программу.\r\n"
        "\r\n"
        "ЕСЛИ ЧТО-ТО НЕ РАБОТАЕТ\r\n"
        f"Журнал ошибок: {log_hint}\r\n"
    )


def _fill_readme(path: Path) -> None:
    # Без BOM: старые версии Блокнота на Windows корректно открывают CRLF-UTF-8.
    path.write_text(readme_text(), encoding="utf-8", newline="")


def archive_zip() -> Path:
    tag = platform_tag()
    target = RELEASE / f"{APP_NAME}-{version.APP_VERSION}-{tag}.zip"
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        target.unlink()

    if sys.platform == "darwin":
        # ditto сохраняет структуру .app, символические ссылки и подпись.
        readme = BUILD / "README.txt"
        readme.parent.mkdir(parents=True, exist_ok=True)
        _fill_readme(readme)
        staging = BUILD / "zip-staging"
        if staging.exists():
            shutil.rmtree(staging)
        staging.mkdir(parents=True)
        shutil.copytree(app_bundle(), staging / app_bundle().name, symlinks=True)
        shutil.copy2(DIST / "config.json", staging / "config.json")
        shutil.copy2(readme, staging / readme.name)
        subprocess.run(
            ["ditto", "-c", "-k", "--sequesterRsrc", str(staging), str(target)],
            check=True,
        )
        return target

    # Windows: папка целиком + config.json + памятка.
    _fill_readme(app_bundle() / "README.txt")
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(app_bundle().rglob("*")):
            relative = path.relative_to(app_bundle()).as_posix()
            archive.write(path, f"{app_bundle().name}/{relative}")
    return target


def archive_dmg() -> Path | None:
    if sys.platform != "darwin":
        return None
    tag = platform_tag()
    target = RELEASE / f"{APP_NAME}-{version.APP_VERSION}-{tag}.dmg"
    if target.exists():
        target.unlink()

    staging = BUILD / "dmg-staging"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    shutil.copytree(app_bundle(), staging / app_bundle().name, symlinks=True)
    shutil.copy2(DIST / "config.json", staging / "config.json")
    _fill_readme(staging / "README.txt")
    (staging / "Applications").symlink_to("/Applications")

    result = subprocess.run(
        [
            "hdiutil",
            "create",
            "-volname",
            APP_NAME,
            "-srcfolder",
            str(staging),
            "-ov",
            "-format",
            "UDZO",
            str(target),
        ],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        # .dmg — необязательная упаковка: zip с .app уже готов и самодостаточен.
        # hdiutil может быть недоступен в песочнице/ограниченном окружении.
        print(
            "! .dmg не создан (hdiutil): "
            f"{(result.stderr or result.stdout).strip()[:200]}"
        )
        if target.exists():
            target.unlink()
        return None
    return target


def smoke_test() -> None:
    """Проверить готовую сборку: конвертировать examples/demo.dxf в CLI-режиме."""
    example = ROOT / "examples" / "demo.dxf"
    if not example.exists():
        print("! examples/demo.dxf не найден — smoke-тест пропущен")
        return
    with tempfile.TemporaryDirectory() as tmp:
        command = [
            str(executable()),
            "--dxf",
            str(example),
            "--thickness",
            "3",
            "--out",
            tmp,
            "--no-dialog",
        ]
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env={**os.environ, "DFX2GCODE_NO_DIALOG": "1"},
        )
        produced = list(Path(tmp).glob("*.tap"))
        if result.returncode != 0 or not produced:
            raise BuildError(
                "Smoke-тест сборки не прошёл:\n"
                f"код {result.returncode}\n{result.stdout}\n{result.stderr}"
            )
        content = produced[0].read_text(encoding="utf-8", errors="replace")
        if "G28.1" in content:
            raise BuildError("Smoke-тест: в .tap попала команда G28.1 (ось Z)")
        print(f"✓ Smoke-тест: {produced[0].name}, {len(content)} символов")


def human_size(path: Path) -> str:
    size = sum(p.stat().st_size for p in path.rglob("*") if p.is_file()) if path.is_dir() else path.stat().st_size
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if size < 1024:
            return f"{size:.0f} {unit}"
        size /= 1024
    return f"{size:.1f} ТБ"


def main(argv: list[str] | None = None) -> int:
    configure_streams()
    parser = argparse.ArgumentParser(description="Сборка DFX2G-code для текущей ОС")
    parser.add_argument("--no-archive", action="store_true", help="не упаковывать в zip/dmg")
    parser.add_argument("--smoke", action="store_true", help="проверить готовую сборку конвертацией")
    args = parser.parse_args(argv)

    try:
        check_environment()
        run_pyinstaller()

        if sys.platform not in ("darwin", "win32"):
            raise BuildError("Собирайте на macOS или Windows: PyInstaller не кросс-компилирует")

        target = app_bundle()
        if sys.platform == "darwin":
            # Нижняя строка — страховка от старых .app, оставшихся от прошлой сборки.
            for stale in (DIST / APP_NAME,):
                if stale.is_dir() and stale.name != f"{APP_NAME}.app":
                    shutil.rmtree(stale, ignore_errors=True)
        if not executable().exists():
            raise BuildError(f"Ожидался исполняемый файл {executable()}, но его нет")
        config_path = copy_editable_config()
        print(f"✓ Сборка: {target.relative_to(ROOT)} ({human_size(target)})")
        print(f"✓ Настройки: {config_path.relative_to(ROOT)} (редактируются оператором)")

        if args.smoke:
            smoke_test()

        if args.no_archive:
            print("Архивирование пропущено (--no-archive)")
            return 0

        artifacts = [archive_zip()]
        dmg = archive_dmg()
        if dmg is not None:
            artifacts.append(dmg)

        print("\nГотовые к раздаче файлы:")
        for artifact in artifacts:
            print(f"  {artifact.relative_to(ROOT)} — {human_size(artifact)}")

        if sys.platform == "darwin":
            verify_codesign(target)
        return 0
    except BuildError as exc:
        print(f"ОШИБКА: {exc}", file=sys.stderr)
        return 1


def verify_codesign(bundle: Path) -> None:
    """Проверить ad-hoc подпись бандла (иначе macOS 15 может не запустить)."""
    try:
        result = subprocess.run(
            ["codesign", "--verify", "--deep", "--strict", str(bundle)],
            capture_output=True,
            text=True,
        )
    except FileNotFoundError:
        return
    if result.returncode == 0:
        print("✓ Подпись бандла: ad-hoc (codesign --verify OK)")
    else:
        print(f"! Проверка подписи: {result.stderr.strip()[:300]}")


if __name__ == "__main__":
    sys.exit(main())
