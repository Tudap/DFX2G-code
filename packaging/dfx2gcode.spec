# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller-спека DFX2G-code (macOS .app и Windows .exe).

Собирает автономную сборку (onedir) с tkinter, ezdxf и shapely, а также
редактируемый ``config.json`` рядом с исполняемым файлом.

Запуск через ``python packaging/build.py`` (он передаёт нужные ключи).
"""

import sys
from pathlib import Path

# SPECPATH — каталог со spec-файлом (packaging/), ROOT — корень проекта.
ROOT = Path(SPECPATH).resolve().parent  # noqa: F821 - SPECPATH задаёт PyInstaller
sys.path.insert(0, str(ROOT))

import version  # noqa: E402

ASSETS = ROOT / "packaging" / "assets"
APP_NAME = "DFX2G-code"
IS_MAC = sys.platform == "darwin"
IS_WIN = sys.platform == "win32"

datas = [
    # config.json кладётся и внутрь сборки (запасной вариант), и рядом с exe —
    # рядом файл остаётся редактируемым оператором.
    (str(ROOT / "config.json"), "."),
    (str(ASSETS / "icon-1024.png"), "."),
]

a = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=[
        "tkinter",
        "tkinter.ttk",
        "tkinter.filedialog",
        "tkinter.messagebox",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "matplotlib",
        "scipy",
        "pandas",
        "PIL",
        "pytest",
        "IPython",
        "PyQt5",
        "PyQt6",
        "PySide2",
        "PySide6",
        "torch",
        "setuptools",
        "pip",
    ],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe_options = dict(
    name=APP_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,  # GUI-приложение: без чёрного окна консоли
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

if IS_WIN:
    exe_options["icon"] = str(ASSETS / "icon.ico")
    exe_options["version"] = str(ROOT / "packaging" / "version_info.txt")
elif IS_MAC:
    exe_options["icon"] = str(ASSETS / "icon.icns")

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    **exe_options,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name=APP_NAME,
)

if IS_MAC:
    app = BUNDLE(
        coll,
        name=f"{APP_NAME}.app",
        icon=str(ASSETS / "icon.icns"),
        bundle_identifier=version.APP_BUNDLE_ID,
        info_plist={
            "CFBundleDisplayName": version.APP_NAME,
            "CFBundleName": version.APP_NAME,
            "CFBundleShortVersionString": version.APP_VERSION,
            "CFBundleVersion": version.APP_VERSION,
            "CFBundleGetInfoString": f"{version.APP_NAME} {version.APP_VERSION}",
            "LSMinimumSystemVersion": "11.0",
            "NSHighResolutionCapable": True,
            "NSRequiresAquaSystemAppearance": False,
            "LSApplicationCategoryType": "public.app-category.utilities",
        },
    )
