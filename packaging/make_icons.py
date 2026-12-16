"""Генерация иконки DFX2G-code без внешних ассетов.

Рисует 1024x1024 PNG (плазменная резка стальной пластины), затем собирает
``icon.icns`` (macOS) и ``icon.ico`` (Windows). Результат кладётся в
``packaging/assets``.

Запуск (нужен Pillow; в проекте он не требуется — ставится отдельно):

    python packaging/make_icons.py
"""

from __future__ import annotations

import math
import random
import shutil
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

SIZE = 1024
SCALE = 4  # рисуем в 4x и уменьшаем — сглаживание краёв
ASSETS = Path(__file__).resolve().parent / "assets"

BG_TOP = (13, 17, 23)
BG_BOTTOM = (32, 43, 56)
STEEL_TOP = (233, 238, 244)
STEEL_BOTTOM = (158, 170, 184)
ORANGE = (255, 122, 26)
ORANGE_HOT = (255, 196, 110)
NOZZLE = (46, 55, 66)
NOZZLE_EDGE = (110, 124, 138)


def _vertical_gradient(width: int, height: int, top, bottom) -> Image.Image:
    column = Image.new("RGB", (1, height))
    pixels = column.load()
    for y in range(height):
        t = y / max(1, height - 1)
        pixels[0, y] = tuple(round(top[i] + (bottom[i] - top[i]) * t) for i in range(3))
    return column.resize((width, height), Image.Resampling.BILINEAR)


def _rounded_rect_mask(size: int, radius: int) -> Image.Image:
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size - 1, size - 1), radius=radius, fill=255)
    return mask


def _outline_points(
    box, radius: int, samples_per_corner: int = 64, edge_step: int = 8
) -> list[tuple[float, float]]:
    """Точки по периметру скруглённого прямоугольника (по часовой стрелке)."""
    x0, y0, x1, y1 = box
    points: list[tuple[float, float]] = []

    def arc(cx: float, cy: float, start: float, end: float) -> None:
        for i in range(samples_per_corner):
            angle = math.radians(start + (end - start) * i / samples_per_corner)
            points.append((cx + radius * math.cos(angle), cy + radius * math.sin(angle)))

    def straight(from_xy, to_xy) -> None:
        length = math.hypot(to_xy[0] - from_xy[0], to_xy[1] - from_xy[1])
        steps = max(1, int(length / edge_step))
        for i in range(steps):
            t = i / steps
            points.append(
                (
                    from_xy[0] + (to_xy[0] - from_xy[0]) * t,
                    from_xy[1] + (to_xy[1] - from_xy[1]) * t,
                )
            )

    arc(x1 - radius, y0 + radius, -90, 0)  # правый верх
    straight((x1, y0 + radius), (x1, y1 - radius))  # правая кромка
    arc(x1 - radius, y1 - radius, 0, 90)  # правый низ
    straight((x1 - radius, y1), (x0 + radius, y1))  # нижняя кромка
    arc(x0 + radius, y1 - radius, 90, 180)  # левый низ
    straight((x0, y1 - radius), (x0, y0 + radius))  # левая кромка
    arc(x0 + radius, y0 + radius, 180, 270)  # левый верх
    straight((x0 + radius, y0), (x1 - radius, y0))  # верхняя кромка
    return points


def _rotate_loop_to(loop, target) -> list[tuple[float, float]]:
    """Повернуть замкнутый контур так, чтобы он начинался в точке рядом с target."""
    index = min(
        range(len(loop)),
        key=lambda i: (loop[i][0] - target[0]) ** 2 + (loop[i][1] - target[1]) ** 2,
    )
    return loop[index:] + loop[:index]


def _stroke(layer: Image.Image, points, color, width: int) -> None:
    """Толстая ломаная без щелей на стыках (Pillow оставляет их на float-координатах)."""
    draw = ImageDraw.Draw(layer)
    draw.line(points, fill=color, width=width, joint="curve")
    radius = width / 2
    for x, y in points:
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=color)


def draw_icon() -> Image.Image:
    s = SIZE * SCALE
    plate_box = (232 * SCALE, 330 * SCALE, 792 * SCALE, 800 * SCALE)
    plate_radius = 48 * SCALE
    hole_center = (512 * SCALE, 590 * SCALE)
    hole_radius = 104 * SCALE

    # --- фон: градиент + лёгкая «чертёжная» сетка -------------------------
    background = _vertical_gradient(s, s, BG_TOP, BG_BOTTOM).convert("RGBA")
    grid = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    grid_draw = ImageDraw.Draw(grid)
    step = 64 * SCALE
    for x in range(0, s, step):
        grid_draw.line([(x, 0), (x, s)], fill=(255, 255, 255, 9), width=1 * SCALE)
    for y in range(0, s, step):
        grid_draw.line([(0, y), (s, y)], fill=(255, 255, 255, 9), width=1 * SCALE)
    background = Image.alpha_composite(background, grid)

    canvas = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    canvas.paste(background, (0, 0), _rounded_rect_mask(s, 224 * SCALE))

    # --- стальная пластина с отверстием -----------------------------------
    plate_mask = Image.new("L", (s, s), 0)
    mask_draw = ImageDraw.Draw(plate_mask)
    mask_draw.rounded_rectangle(plate_box, radius=plate_radius, fill=255)
    mask_draw.ellipse(
        (
            hole_center[0] - hole_radius,
            hole_center[1] - hole_radius,
            hole_center[0] + hole_radius,
            hole_center[1] + hole_radius,
        ),
        fill=0,
    )
    steel = _vertical_gradient(s, s, STEEL_TOP, STEEL_BOTTOM).convert("RGBA")
    plate = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    plate.paste(steel, (0, 0), plate_mask)
    canvas = Image.alpha_composite(canvas, plate)

    # --- траектория реза: по контуру, с разрывом на верхней кромке ---------
    loop = _outline_points(plate_box, plate_radius, samples_per_corner=48)
    path = _rotate_loop_to(loop, (700 * SCALE, plate_box[1]))
    path = path[: int(len(path) * 0.935)]  # разрыв под горелкой ~7% периметра

    glow = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    _stroke(glow, path, (255, 122, 26, 210), 36 * SCALE)
    glow = glow.filter(ImageFilter.GaussianBlur(24 * SCALE))
    canvas = Image.alpha_composite(canvas, glow)

    path_layer = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    _stroke(path_layer, path, ORANGE + (255,), 24 * SCALE)
    _stroke(path_layer, path, (255, 176, 90, 255), 10 * SCALE)
    canvas = Image.alpha_composite(canvas, path_layer)

    # --- плазменная горелка сверху, сопло над началом реза ------------------
    start = path[0]
    tip = (start[0], plate_box[1] - 20 * SCALE)
    nozzle_top = tip[1] - 196 * SCALE
    half_top, half_tip = 54 * SCALE, 20 * SCALE
    nozzle = [
        (tip[0] - half_top, nozzle_top),
        (tip[0] + half_top, nozzle_top),
        (tip[0] + half_tip, tip[1]),
        (tip[0] - half_tip, tip[1]),
    ]

    beam_glow = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    ImageDraw.Draw(beam_glow).line(
        [tip, (start[0], start[1] + 30 * SCALE)], fill=(255, 190, 90, 255), width=26 * SCALE
    )
    beam_glow = beam_glow.filter(ImageFilter.GaussianBlur(16 * SCALE))
    canvas = Image.alpha_composite(canvas, beam_glow)

    torch = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    torch_draw = ImageDraw.Draw(torch)
    torch_draw.polygon(nozzle, fill=NOZZLE + (255,))
    torch_draw.line(nozzle + [nozzle[0]], fill=NOZZLE_EDGE + (255,), width=6 * SCALE, joint="curve")
    # цанга/держатель сверху
    torch_draw.rounded_rectangle(
        (
            tip[0] - half_top - 16 * SCALE,
            nozzle_top - 60 * SCALE,
            tip[0] + half_top + 16 * SCALE,
            nozzle_top + 6 * SCALE,
        ),
        radius=16 * SCALE,
        fill=(60, 70, 82, 255),
        outline=NOZZLE_EDGE + (255,),
        width=5 * SCALE,
    )
    # горячее сопло + пятно реза
    hot = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    hot_draw = ImageDraw.Draw(hot)
    hot_draw.ellipse(
        (tip[0] - 40 * SCALE, tip[1] - 26 * SCALE, tip[0] + 40 * SCALE, tip[1] + 34 * SCALE),
        fill=(255, 196, 110, 235),
    )
    hot_draw.ellipse(
        (start[0] - 34 * SCALE, start[1] - 34 * SCALE, start[0] + 34 * SCALE, start[1] + 34 * SCALE),
        fill=(255, 210, 140, 210),
    )
    hot = hot.filter(ImageFilter.GaussianBlur(18 * SCALE))
    canvas = Image.alpha_composite(canvas, hot)
    canvas = Image.alpha_composite(canvas, torch)
    core = ImageDraw.Draw(canvas)
    core.ellipse(
        (start[0] - 15 * SCALE, start[1] - 15 * SCALE, start[0] + 15 * SCALE, start[1] + 15 * SCALE),
        fill=(255, 250, 232, 255),
    )

    # --- искры -------------------------------------------------------------
    spark_layer = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    spark_draw = ImageDraw.Draw(spark_layer)
    rng = random.Random(11)
    for _ in range(44):
        angle = math.radians(rng.uniform(-165, -5))
        distance = rng.uniform(40, 230) * SCALE
        sx = start[0] + math.cos(angle) * distance
        sy = start[1] + 20 * SCALE + math.sin(angle) * distance
        radius = rng.uniform(2, 7) * SCALE
        color = rng.choice([(255, 210, 130), (255, 140, 40), (255, 240, 200)])
        spark_draw.ellipse((sx - radius, sy - radius, sx + radius, sy + radius), fill=color + (215,))
    spark_layer = spark_layer.filter(ImageFilter.GaussianBlur(2 * SCALE))
    canvas = Image.alpha_composite(canvas, spark_layer)

    # мягкая внутренняя рамка
    rim = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    ImageDraw.Draw(rim).rounded_rectangle(
        (2 * SCALE, 2 * SCALE, s - 2 * SCALE, s - 2 * SCALE),
        radius=222 * SCALE,
        outline=(255, 255, 255, 46),
        width=4 * SCALE,
    )
    canvas = Image.alpha_composite(canvas, rim)

    return canvas.resize((SIZE, SIZE), Image.Resampling.LANCZOS)


def export(icon: Image.Image) -> None:
    ASSETS.mkdir(parents=True, exist_ok=True)
    png = ASSETS / "icon-1024.png"
    icon.save(png)

    # macOS iconset -> icns
    iconset = ASSETS / "icon.iconset"
    if iconset.exists():
        shutil.rmtree(iconset)
    iconset.mkdir()
    for size in (16, 32, 128, 256, 512):
        icon.resize((size, size), Image.Resampling.LANCZOS).save(iconset / f"icon_{size}x{size}.png")
        icon.resize((size * 2, size * 2), Image.Resampling.LANCZOS).save(
            iconset / f"icon_{size}x{size}@2x.png"
        )
    if sys.platform == "darwin" and shutil.which("iconutil"):
        subprocess.run(
            ["iconutil", "-c", "icns", str(iconset), "-o", str(ASSETS / "icon.icns")],
            check=True,
        )
        shutil.rmtree(iconset)
    else:
        print("iconutil не найден — icon.icns не собран (соберите на macOS)")

    # Windows ico
    icon.save(
        ASSETS / "icon.ico",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    print(f"Готово: {png}, {(ASSETS / 'icon.icns')}, {ASSETS / 'icon.ico'}")


def main() -> int:
    export(draw_icon())
    return 0


if __name__ == "__main__":
    sys.exit(main())
