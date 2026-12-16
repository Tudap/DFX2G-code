"""Генерация управляющей программы .tap для Mach3 (постпроцессор Mach3 plasma no Z).

Строгий технологический порядок: Кернение → Внутрь → Наружу.
Никаких команд оси Z, G28.1, G31 не формируется. Управление дугой — только
через M03 / M05 и паузы G04 P....

Все шаблоны, подачи и задержки берутся из config.json.
"""

from __future__ import annotations

import math
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from dxf_parser import PointFeature
from geometry_engine import LeadMove, Toolpath

Z_FORBIDDEN_TOKENS = ("G28.1", "G31")


def _fmt_number(value: float, decimals: int) -> str:
    text = f"{float(value):.{decimals}f}"
    # избавиться от "-0.0000"
    if text.startswith("-") and float(text) == 0.0:
        text = text[1:]
    return text


def _fmt_delay(value: float, decimals: int) -> str:
    text = f"{float(value):.{decimals}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    if text in ("-0", ""):
        text = "0"
    return text


class _ProgramBuilder:
    def __init__(self, config: Dict[str, Any]):
        self.config = config
        ln = config.get("line_numbers", {})
        self.number = int(ln.get("start", 10))
        self.step = int(ln.get("step", 10))
        self.width = int(ln.get("width", 4))
        fmt = config.get("format", {})
        self.coord_decimals = int(fmt.get("coordinate_decimals", 4))
        self.feed_decimals = int(fmt.get("feed_decimals", 1))
        self.delay_decimals = int(fmt.get("delay_decimals", 3))
        self.commands = config.get("commands", {})
        self.lines: List[str] = []

    def emit(self, text: str) -> None:
        self.lines.append(f"N{self.number:0{self.width}d} {text}")
        self.number += self.step

    def coord(self, value: float) -> str:
        return _fmt_number(value, self.coord_decimals)

    def feed_str(self, feed: float) -> str:
        return _fmt_number(feed, self.feed_decimals)

    def pause(self, delay: float) -> str:
        template = self.commands.get("pause", "G04 P{value}")
        return template.format(value=_fmt_delay(delay, self.delay_decimals))

    def xy(self, point: Sequence[float]) -> str:
        return f"X{self.coord(point[0])} Y{self.coord(point[1])}"

    def move(
        self,
        command_key: str,
        end: Sequence[float],
        feed: Optional[float] = None,
        i: Optional[float] = None,
        j: Optional[float] = None,
    ) -> None:
        template = self.commands.get(command_key, "G01")
        parts = [template, self.xy(end)]
        if i is not None and j is not None:
            parts.append(f"I{self.coord(i)} J{self.coord(j)}")
        if feed is not None:
            parts.append(f"F{self.feed_str(feed)}")
        self.emit(" ".join(parts))

    def rapid(self, point: Sequence[float]) -> None:
        template = self.commands.get("rapid", "G00")
        self.emit(f"{template} {self.xy(point)}")

    def comment(self, text: str) -> None:
        self.emit(text)


def _emit_lead(
    builder: _ProgramBuilder,
    lead: LeadMove,
    feed: Optional[float],
) -> None:
    if lead.kind == "arc":
        center = lead.center
        if center is None:
            raise ValueError("Дуговой подвод без центра")
        cmd = "arc_ccw" if lead.direction == "ccw" else "arc_cw"
        builder.move(
            cmd,
            lead.end,
            feed=feed,
            i=center[0] - lead.start[0],
            j=center[1] - lead.start[1],
        )
    else:
        builder.move("linear", lead.end, feed=feed)


def _emit_contour(
    builder: _ProgramBuilder,
    toolpath: Toolpath,
    mode_cfg: Dict[str, Any],
) -> None:
    pierce_delay = float(mode_cfg["pierce_delay_cut"])
    pierce_on = builder.commands.get("pierce_on", "M03")
    pierce_off = builder.commands.get("pierce_off", "M05")

    lead_in = toolpath.lead_in
    if lead_in is not None:
        builder.rapid(lead_in.start)
    else:
        builder.rapid(toolpath.start)
    builder.emit(pierce_on)
    builder.emit(builder.pause(pierce_delay))

    feed_pending: Optional[float] = toolpath.feed

    if lead_in is not None:
        _emit_lead(builder, lead_in, feed_pending)
        feed_pending = None

    if toolpath.kind == "circle" and toolpath.circle is not None:
        cx, cy, radius = toolpath.circle
        segments = max(2, int(builder.config.get("geometry", {}).get("circle_arc_segments", 2)))
        current = toolpath.start
        for k in range(1, segments + 1):
            if k == segments:
                end = toolpath.start
            else:
                angle = 2.0 * math.pi * k / segments
                end = (cx + radius * math.cos(angle), cy + radius * math.sin(angle))
            builder.move(
                "arc_ccw",
                end,
                feed=feed_pending,
                i=cx - current[0],
                j=cy - current[1],
            )
            feed_pending = None
            current = end
    else:
        ring = toolpath.ring
        if len(ring) < 3:
            raise ValueError("Вырожденный контур траектории")
        current = toolpath.start
        for point in ring[1:]:
            builder.move("linear", point, feed=feed_pending)
            feed_pending = None
            current = point
        if math.hypot(current[0] - toolpath.start[0], current[1] - toolpath.start[1]) > 1e-9:
            builder.move("linear", toolpath.start, feed=feed_pending)
            feed_pending = None

    lead_out = toolpath.lead_out
    if lead_out is not None:
        _emit_lead(builder, lead_out, feed_pending)
        feed_pending = None

    builder.emit(pierce_off)


def generate_program(
    config: Dict[str, Any],
    thickness_key: str,
    thickness_cfg: Dict[str, Any],
    drill_points: Sequence[PointFeature],
    toolpaths_by_role: Dict[str, List[Toolpath]],
    output_path: str | Path,
    input_path: str | Path,
    date_str: Optional[str] = None,
) -> str:
    """Собрать текст управляющей программы .tap."""
    builder = _ProgramBuilder(config)

    output_name = Path(output_path).name
    part_name = Path(input_path).stem
    date_value = date_str or datetime.now().strftime("%d.%m.%Y")

    header_ctx = {
        "filename": output_name,
        "part": part_name,
        "post_processor": config.get("post_processor", "Mach3 plasma no Z.scpost"),
        "date": date_value,
        "thickness": thickness_key,
        "machine": config.get("machine", ""),
    }
    for template in config.get("header", []):
        builder.comment(str(template).format(**header_ctx))

    commands = config.get("commands", {})
    op_templates = config.get("operation_comments", {})
    drill_cfg = config.get("drill", {})
    drill_feed = float(drill_cfg["feed"])
    drill_diameter = float(drill_cfg["diameter"])
    kerf = float(thickness_cfg["kerf"])
    pierce_on = commands.get("pierce_on", "M03")
    pierce_off = commands.get("pierce_off", "M05")
    drill_feed_template = commands.get("drill_feed_move", "G01 F{feed}")

    # 1. Кернение
    if drill_points:
        comment_tpl = op_templates.get(
            "drill", "(Operation: Сверление, {index}, T2: Плазма, {drill_diameter} мм сверло)"
        )
        builder.comment(
            comment_tpl.format(
                index=len(drill_points),
                drill_diameter=_fmt_delay(drill_diameter, builder.delay_decimals),
                drill_feed=builder.feed_str(drill_feed),
                kerf=_fmt_delay(kerf, builder.delay_decimals),
                thickness=thickness_key,
                count=len(drill_points),
            )
        )
        pierce_d = float(thickness_cfg["drill_pierce_delay"])
        post_d = float(thickness_cfg["drill_post_delay"])
        for pt in drill_points:
            builder.rapid((pt.x, pt.y))
            builder.emit(pierce_on)
            builder.emit(builder.pause(pierce_d))
            if drill_feed_template:
                builder.emit(drill_feed_template.format(feed=builder.feed_str(drill_feed)))
            builder.emit(pierce_off)
            builder.emit(builder.pause(post_d))

    # 2. Внутрь, 3. Наружу — строгий порядок
    for role, key in (("inner", "inner"), ("outer", "outer")):
        toolpaths = toolpaths_by_role.get(role, [])
        if not toolpaths:
            continue
        comment_tpl = op_templates.get(
            key,
            "(Operation: {operation}, {index}, T1: Плазма, {kerf} мм ширина пропила)",
        )
        op_name = "Смещение Внутри" if role == "inner" else "Смещение Снаружи"
        builder.comment(
            comment_tpl.format(
                operation=op_name,
                index=len(toolpaths),
                kerf=_fmt_delay(kerf, builder.delay_decimals),
                thickness=thickness_key,
                count=len(toolpaths),
            )
        )
        for toolpath in toolpaths:
            _emit_contour(builder, toolpath, thickness_cfg)

    builder.emit(commands.get("program_end", "M05 M30"))
    return "\n".join(builder.lines) + "\n"
