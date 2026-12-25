import copy
import json
import os
import subprocess
import sys
from pathlib import Path

import ezdxf
import pytest

from tests.gcode_utils import axis_value, motion_gcodes, parse_program, section

ROOT = Path(__file__).resolve().parents[1]
MAIN = ROOT / "main.py"


def _make_dxf(tmp_path, name="cli_detail.dxf"):
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    doc.layers.add("DRILL")
    doc.layers.add("HOLE")
    doc.layers.add("OUTER")
    msp.add_point((30, 30), dxfattribs={"layer": "DRILL"})
    msp.add_circle((100, 80), 15.0, dxfattribs={"layer": "HOLE"})
    msp.add_lwpolyline([(0, 0), (200, 0), (200, 150), (0, 150)], close=True, dxfattribs={"layer": "OUTER"})
    path = tmp_path / name
    doc.saveas(path)
    return path


def _run(args, cwd=ROOT):
    return subprocess.run(
        [sys.executable, str(MAIN), *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def test_cli_generates_tap_and_prints_summary(tmp_path):
    dxf = _make_dxf(tmp_path)
    out_dir = tmp_path / "out"
    proc = _run([
        "--dxf", str(dxf),
        "--thickness", "3",
        "--origin", "center",
        "--layers", "DRILL=drill,HOLE=inner,OUTER=outer",
        "--out", str(out_dir),
    ])
    assert proc.returncode == 0, proc.stderr
    assert "Создан файл УП" in proc.stdout
    assert "кернение — 1 точек" in proc.stdout
    assert "внутрь — 1 контуров" in proc.stdout
    assert "наружу — 1 контуров" in proc.stdout
    assert "привязка 0,0: center" in proc.stdout
    out_file = out_dir / "cli_detail_3мм.tap"
    assert out_file.exists()
    content = out_file.read_bytes().decode("cp1251")
    assert "M05 M30" not in content
    assert "M30" in content
    assert "G28.1" not in content
    assert "X" in content


def test_cli_auto_roles_without_layers(tmp_path):
    dxf = _make_dxf(tmp_path, name="auto.dxf")
    proc = _run(["--dxf", str(dxf), "--thickness", "2", "--out", str(tmp_path)])
    assert proc.returncode == 0, proc.stderr
    assert "DRILL → Кернение" in proc.stdout
    assert "HOLE → Внутрь" in proc.stdout
    assert "OUTER → Наружу" in proc.stdout
    assert (tmp_path / "auto_2мм.tap").exists()


def test_cli_list_layers(tmp_path):
    dxf = _make_dxf(tmp_path, name="list.dxf")
    proc = _run(["--dxf", str(dxf), "--list-layers"])
    assert proc.returncode == 0, proc.stderr
    assert "DRILL" in proc.stdout and "Кернение" in proc.stdout
    assert "HOLE" in proc.stdout and "Внутрь" in proc.stdout
    assert "OUTER" in proc.stdout and "Наружу" in proc.stdout


def test_cli_output_as_exact_file(tmp_path):
    dxf = _make_dxf(tmp_path)
    exact = tmp_path / "my_program.tap"
    proc = _run(["--dxf", str(dxf), "--thickness", "1.5", "--out", str(exact)])
    assert proc.returncode == 0, proc.stderr
    assert exact.exists()


def test_cli_custom_config_without_leads(tmp_path):
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    cfg = copy.deepcopy(cfg)
    for field in ("lead_in", "lead_out"):
        cfg["thicknesses"]["3"][field] = {"type": "none", "length": 0.0}
    cfg["thicknesses"]["3"]["feed_outer"] = 999.0
    cfg_path = tmp_path / "custom.json"
    cfg_path.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")

    dxf = _make_dxf(tmp_path)
    proc = _run([
        "--dxf", str(dxf), "--thickness", "3", "--origin", "dxf",
        "--layers", "DRILL=drill,HOLE=inner,OUTER=outer",
        "--config", str(cfg_path), "--out", str(tmp_path),
    ])
    assert proc.returncode == 0, proc.stderr
    content = (tmp_path / "cli_detail_3мм.tap").read_bytes().decode("cp1251")
    assert "F999.0" in content
    # без lead-in первая подача наружного контура идёт сразу на контуре,
    # без дуг подвода/отвода (дуги скруглений контура при этом допустимы)
    blocks = parse_program(content)
    outer = section(blocks, "Смещение Снаружи")
    motions = [b for b in outer if motion_gcodes(b)]
    assert motion_gcodes(motions[0]) == ["G00"]
    assert "G01" in motion_gcodes(motions[1])
    assert axis_value(motions[1].tokens, "F") == pytest.approx(999.0)


def test_cli_errors(tmp_path):
    dxf = _make_dxf(tmp_path)
    # нет толщины
    proc = _run(["--dxf", str(dxf)])
    assert proc.returncode == 1
    assert "--thickness" in proc.stderr
    # нет файла
    proc2 = _run(["--dxf", str(tmp_path / "missing.dxf"), "--thickness", "3"])
    assert proc2.returncode == 1
    assert "не найден" in proc2.stderr.lower()
    # неверный слой
    proc3 = _run(["--dxf", str(dxf), "--thickness", "3", "--layers", "NOPE=outer"])
    assert proc3.returncode == 1
    assert "отсутствует" in proc3.stderr.lower()
    # неверная толщина
    proc4 = _run(["--dxf", str(dxf), "--thickness", "7"])
    assert proc4.returncode == 1
    assert "7" in proc4.stderr
    # неверный формат --layers
    proc5 = _run(["--dxf", str(dxf), "--thickness", "3", "--layers", "OUTER"])
    assert proc5.returncode == 1
    assert "формат" in proc5.stderr.lower()


def test_cli_russian_output_under_legacy_codepage(tmp_path):
    """Windows: stdout по умолчанию cp1252/cp866 — русский вывод не должен падать."""
    dxf = _make_dxf(tmp_path)
    env = dict(os.environ, PYTHONIOENCODING="cp1252")
    proc = subprocess.run(
        [
            sys.executable,
            str(MAIN),
            "--dxf",
            str(dxf),
            "--thickness",
            "3",
            "--out",
            str(tmp_path / "out"),
        ],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
    )
    assert proc.returncode == 0, proc.stderr
    assert "Создан файл УП" in proc.stdout
