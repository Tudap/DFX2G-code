"""Вспомогательные функции разбора .tap для тестов."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

_TOKEN_RE = re.compile(r"\([^)]*\)|[A-Z][-+]?[0-9]*\.?[0-9]*")
_COMMENT_RE = re.compile(r"\(([^)]*)\)")


@dataclass
class Block:
    n: int
    text: str
    tokens: List[str] = field(default_factory=list)
    comment: Optional[str] = None


def parse_program(code: str) -> List[Block]:
    blocks: List[Block] = []
    for line in code.splitlines():
        line = line.strip()
        if not line:
            continue
        m = re.match(r"^N(\d+)\s+(.*)$", line)
        if not m:
            raise AssertionError(f"Строка без номера кадра: {line!r}")
        n = int(m.group(1))
        body = m.group(2).strip()
        without_comments = re.sub(r"\([^)]*\)", " ", body)
        tokens = [t for t in re.findall(r"[A-Z][-+]?[0-9]*\.?[0-9]*", without_comments) if t]
        comment_match = _COMMENT_RE.search(body)
        blocks.append(
            Block(
                n=n,
                text=body,
                tokens=tokens,
                comment=comment_match.group(1) if comment_match else None,
            )
        )
    return blocks


def code_without_comments(code: str) -> str:
    return re.sub(r"\([^)]*\)", " ", code)


def z_axis_tokens(code: str) -> List[str]:
    stripped = code_without_comments(code)
    return [t for t in re.findall(r"[A-Z][-+]?[0-9]*\.?[0-9]*", stripped) if t.startswith("Z")]


def operations(blocks: List[Block]) -> List[Tuple[int, str]]:
    """Список (индекс блока, комментарий операции) в порядке появления."""
    result = []
    for i, b in enumerate(blocks):
        if b.comment and "Operation:" in b.comment:
            result.append((i, b.comment))
    return result


def section(blocks: List[Block], keyword: str) -> List[Block]:
    """Блоки операции, в комментарии которой есть ``keyword``."""
    ops = operations(blocks)
    for pos, (index, comment) in enumerate(ops):
        if keyword in comment:
            if pos + 1 < len(ops):
                end = ops[pos + 1][0]
            else:
                # Конец программы теперь тоже разбит на отдельные кадры:
                # M05 и M30 не относятся к последней операции.
                end = len(blocks)
                if blocks and blocks[-1].tokens == ["M30"]:
                    end -= 1
                    if end > 0 and blocks[end - 1].tokens == ["M05"]:
                        end -= 1
            return blocks[index:end]
    raise AssertionError(f"Операция {keyword!r} не найдена")


def header_blocks(blocks: List[Block]) -> List[Block]:
    ops = operations(blocks)
    end = ops[0][0] if ops else len(blocks)
    return blocks[:end]


def axis_value(tokens: List[str], letter: str) -> Optional[float]:
    for t in tokens:
        if t.startswith(letter):
            rest = t[1:]
            if rest in ("", "-", "+"):
                return None
            try:
                return float(rest)
            except ValueError:
                return None
    return None


def has_token(tokens: List[str], prefix: str) -> bool:
    return any(t == prefix for t in tokens)


def motion_gcodes(block: Block) -> List[str]:
    return [t for t in block.tokens if t in ("G00", "G01", "G02", "G03")]


def section_xy_extents(blocks_section: List[Block]) -> Tuple[float, float, float, float]:
    xs: List[float] = []
    ys: List[float] = []
    for b in blocks_section:
        if b.tokens and motion_gcodes(b):
            x = axis_value(b.tokens, "X")
            y = axis_value(b.tokens, "Y")
            if x is not None:
                xs.append(x)
            if y is not None:
                ys.append(y)
    if not xs or not ys:
        raise AssertionError("В секции нет координат перемещений")
    return min(xs), min(ys), max(xs), max(ys)


@dataclass
class ArcInfo:
    start: Tuple[float, float]
    end: Tuple[float, float]
    center: Tuple[float, float]
    radius_start: float
    radius_end: float
    gcode: str


def arcs(blocks: List[Block]) -> List[ArcInfo]:
    """Смоделировать дуговые перемещения (без проверки плавности) и вернуть их параметры."""
    result: List[ArcInfo] = []
    x = y = None
    for b in blocks:
        if not b.tokens:
            continue
        nx = axis_value(b.tokens, "X")
        ny = axis_value(b.tokens, "Y")
        new_x = x if nx is None else nx
        new_y = y if ny is None else ny
        g = motion_gcodes(b)
        if "G02" in g or "G03" in g:
            if x is None or y is None:
                raise AssertionError("Дуга без начальной точки")
            i = axis_value(b.tokens, "I") or 0.0
            j = axis_value(b.tokens, "J") or 0.0
            cx, cy = x + i, y + j
            result.append(
                ArcInfo(
                    start=(x, y),
                    end=(new_x, new_y),
                    center=(cx, cy),
                    radius_start=math.hypot(x - cx, y - cy),
                    radius_end=math.hypot(new_x - cx, new_y - cy),
                    gcode="G02" if "G02" in g else "G03",
                )
            )
        if nx is not None or ny is not None:
            x, y = new_x, new_y
    return result


def gcode_modal_positions(blocks: List[Block]) -> List[Tuple[float, float]]:
    """Все достигнутые позиции X/Y (для проверки присутствия точек)."""
    positions: List[Tuple[float, float]] = []
    x = y = None
    for b in blocks:
        if not b.tokens:
            continue
        nx = axis_value(b.tokens, "X")
        ny = axis_value(b.tokens, "Y")
        if nx is None and ny is None:
            continue
        x = x if nx is None else nx
        y = y if ny is None else ny
        if x is not None and y is not None:
            positions.append((x, y))
    return positions


def sweep_degrees(arc: ArcInfo) -> float:
    """Угол, пройденный дугой (для полной окружности start == end → 360°)."""
    a0 = math.atan2(arc.start[1] - arc.center[1], arc.start[0] - arc.center[0])
    a1 = math.atan2(arc.end[1] - arc.center[1], arc.end[0] - arc.center[0])
    if abs(a0 - a1) < 1e-7:
        return 360.0
    if arc.gcode == "G03":
        delta = (a1 - a0) % (2.0 * math.pi)
    else:
        delta = (a0 - a1) % (2.0 * math.pi)
    return math.degrees(delta)
