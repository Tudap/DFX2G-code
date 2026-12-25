"""Формат .tap: CRLF, cp1251, отдельный кадр N на каждую команду."""

import re
from pathlib import Path

import ezdxf
import pytest

import converter
import gcode_generator
from tests.gcode_utils import parse_program


def _make_dxf(tmp_path, name="encoding_detail.dxf"):
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    for layer in ("DRILL", "HOLE", "OUTER"):
        doc.layers.add(layer)
    msp.add_point((20, 20), dxfattribs={"layer": "DRILL"})
    msp.add_circle((50, 50), 10.0, dxfattribs={"layer": "HOLE"})
    msp.add_lwpolyline(
        [(0, 0), (100, 0), (100, 80), (0, 80)],
        close=True,
        dxfattribs={"layer": "OUTER"},
    )
    path = tmp_path / name
    doc.saveas(path)
    return path


def test_tap_is_crlf_cp1251_and_every_block_is_separate(tmp_path, config):
    dxf = _make_dxf(tmp_path)
    result = converter.convert(dxf, 3, origin="dxf", output_dir=tmp_path, config=config)
    raw = Path(result.output_path).read_bytes()

    # Строго CRLF, без одиночных LF/CR и без UTF-8 BOM.
    assert raw.count(b"\r\n") == raw.count(b"\n") == raw.count(b"\r")
    assert not raw.startswith(b"\xef\xbb\xbf")
    assert raw.endswith(b"\r\n")
    assert b"\n" not in raw.replace(b"\r\n", b"")

    # Русские комментарии записаны именно в cp1251 (ANSI), а не в UTF-8.
    assert "Смещение Внутри".encode("cp1251") in raw
    assert "Смещение Внутри".encode("utf-8") not in raw
    text = raw.decode("cp1251")
    assert result.code == text
    assert result.code.count("\r\n") == result.code.count("\n") == result.code.count("\r")

    lines = text.split("\r\n")
    assert lines[-1] == ""
    blocks = parse_program(text)
    assert [block.n for block in blocks] == list(
        range(10, 10 + 10 * len(blocks), 10)
    )
    for line in lines[:-1]:
        assert re.match(r"^N\d{4} .+$", line), line
        body = line.split(" ", 1)[1]
        no_comments = re.sub(r"\([^)]*\)", " ", body)
        commands = re.findall(r"[GM]\d+(?:\.\d+)?", no_comments)
        assert len(commands) <= 1, f"Склеенные команды в кадре: {line!r}"

    bodies = [line.split(" ", 1)[1] for line in lines[:-1]]
    assert "G53" in bodies and "G90" in bodies and "G91.1" in bodies and "G40" in bodies
    assert not any("G53 G90" in body for body in bodies)
    assert bodies[-2] == "M05" and bodies[-1] == "M30"


def test_tap_text_is_sanitized_for_cp1251():
    raw = gcode_generator.encode_tap(
        "N0010 (Деталь: фланец 😀)\nN0020 G00 X0 Y0\nN0030 M30\n"
    )
    assert raw.count(b"\r\n") == 3
    assert raw.count(b"\n") == 3 and raw.count(b"\r") == 3
    text = raw.decode("cp1251")
    assert "Деталь: фланец ?" in text
    assert text.endswith("\r\n")


def test_split_gcode_commands_keeps_parameters_and_comments():
    assert gcode_generator._split_gcode_commands("G53 G90 G91.1 G40") == [
        "G53", "G90", "G91.1", "G40",
    ]
    assert gcode_generator._split_gcode_commands("M05 M30") == ["M05", "M30"]
    assert gcode_generator._split_gcode_commands("G01 X1.0 Y2.0 F300.0") == [
        "G01 X1.0 Y2.0 F300.0"
    ]
    assert gcode_generator._split_gcode_commands("G00 X0 Y0 G01 X1 Y2 F100") == [
        "G00 X0 Y0", "G01 X1 Y2 F100",
    ]
    assert gcode_generator._split_gcode_commands("G53 G90 G91.1 G40 F1") == [
        "G53", "G90", "G91.1", "G40 F1",
    ]
    assert gcode_generator._split_gcode_commands("G21 (Units: Metric)") == [
        "G21 (Units: Metric)"
    ]
    assert gcode_generator._split_gcode_commands("(Operation: test)") == [
        "(Operation: test)"
    ]
