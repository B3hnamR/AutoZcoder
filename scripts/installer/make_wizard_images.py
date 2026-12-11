"""Generate the Setup wizard bitmaps from the dashboard brand.

Inno Setup wants 24-bit BMPs: a 164x314 side panel for the welcome/finish
pages and a 55x55 header mark for the inner pages. Everything is drawn at
4x and downsampled, which keeps the rounded logo and text edges clean at
100% and on HiDPI screens (Setup scales the bitmaps itself).

    python scripts/installer/make_wizard_images.py [--version 3.0.0]
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
ASSETS = HERE / "assets"

ACCENT = (109, 90, 255)
ACCENT2 = (177, 140, 255)
BG_TOP = (11, 14, 21)
BG_BOTTOM = (15, 20, 32)
INK = (244, 246, 251)
MUTED = (139, 148, 167)
RULE = (124, 105, 255)
S = 4  # supersampling factor


def _font(name: str, size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    candidates = [Path("C:/Windows/Fonts") / name]
    candidates.append(Path("C:/Windows/Fonts") / ("segoeuib.ttf" if bold else "segoeui.ttf"))
    for path in candidates:
        try:
            return ImageFont.truetype(str(path), size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def _vertical_gradient(size: tuple[int, int], top: tuple, bottom: tuple) -> Image.Image:
    width, height = size
    img = Image.new("RGB", size)
    draw = ImageDraw.Draw(img)
    for y in range(height):
        t = y / max(height - 1, 1)
        color = tuple(round(top[i] + (bottom[i] - top[i]) * t) for i in range(3))
        draw.line([(0, y), (width, y)], fill=color)
    return img


def _diagonal_gradient(size: int) -> Image.Image:
    img = Image.new("RGB", (size, size))
    px = img.load()
    for y in range(size):
        for x in range(size):
            t = (x + y) / (2 * (size - 1))
            px[x, y] = tuple(round(ACCENT[i] + (ACCENT2[i] - ACCENT[i]) * t) for i in range(3))
    return img


def _rounded_mask(size: int, radius: int) -> Image.Image:
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, size - 1, size - 1], radius=radius, fill=255)
    return mask


def _logo(size_px: int, radius_px: int, z_ratio: float = 0.62) -> Image.Image:
    """Gradient rounded square with a white Z, transparent background."""
    size = size_px * S
    grad = _diagonal_gradient(size)
    logo = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    logo.paste(grad, (0, 0), _rounded_mask(size, radius_px * S))
    draw = ImageDraw.Draw(logo)
    font = _font("segoeuib.ttf", round(size * z_ratio * 0.92))
    draw.text((size / 2, size / 2 - size * 0.02), "Z", font=font, fill=(255, 255, 255, 255), anchor="mm")
    return logo.resize((size_px, size_px), Image.LANCZOS)


def _glow(size: tuple[int, int], center: tuple[float, float], radius: float, strength: int) -> Image.Image:
    """Soft radial accent glow on a transparent layer."""
    width, height = size
    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    steps = 32
    cx, cy = center
    for i in range(steps, 0, -1):
        t = i / steps
        r = radius * t
        alpha = round(strength * (1 - t) ** 1.8)
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(*ACCENT2, alpha))
    return layer.filter(ImageFilter.GaussianBlur(radius * 0.12))


def _centered_text(draw: ImageDraw.ImageDraw, cy: float, text: str, font, fill) -> None:
    draw.text((draw.im.size[0] / 2, cy * S), text, font=font, fill=fill, anchor="mm")


def _rule(draw: ImageDraw.ImageDraw, cx: float, cy: float, width: int, height: int) -> None:
    half = width * S / 2
    draw.rounded_rectangle([cx * S - half, cy * S - height * S / 2,
                            cx * S + half, cy * S + height * S / 2],
                           radius=height * S / 2, fill=RULE)


def make_large(version: str) -> Image.Image:
    width, height = 164, 314
    img = _vertical_gradient((width * S, height * S), BG_TOP, BG_BOTTOM).convert("RGBA")

    grid = Image.new("RGBA", img.size, (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(grid)
    step = 20 * S
    for x in range(0, width * S, step):
        gdraw.line([(x, 0), (x, height * S)], fill=(255, 255, 255, 7))
    for y in range(0, height * S, step):
        gdraw.line([(0, y), (width * S, y)], fill=(255, 255, 255, 7))
    img = Image.alpha_composite(img, grid)

    img = Image.alpha_composite(img, _glow((width * S, height * S), (width * 0.5, 108), 150 * S, 90))
    img = Image.alpha_composite(img, _glow((width * S, height * S), (width * 0.85, 300), 110 * S, 40))

    logo = _logo(84, 20)
    img.alpha_composite(logo, (round((width - 84) / 2) * S, 60 * S))

    draw = ImageDraw.Draw(img)
    cx = width / 2
    _rule(draw, cx, 176, 26, 3)
    _centered_text(draw, 197, "Zcode", _font("segoeuib.ttf", 16 * S, bold=True), INK)
    _centered_text(draw, 217, "Gateway", _font("segoeui.ttf", 16 * S), INK)
    _centered_text(draw, 245, "Local AI control plane", _font("segoeui.ttf", 8 * S), MUTED)
    _centered_text(draw, 290, f"v{version}  ·  B3hnamR", _font("segoeui.ttf", 7 * S), (96, 105, 124))

    return img.convert("RGB").resize((width, height), Image.LANCZOS)


def make_small() -> Image.Image:
    size = 55
    img = Image.new("RGB", (size * S, size * S), (255, 255, 255))
    logo = _logo(45, 11)
    img.paste(logo, (5 * S, 5 * S), logo)
    return img.resize((size, size), Image.LANCZOS)


def _project_version() -> str:
    text = (ROOT / "zcode_gateway" / "__init__.py").read_text(encoding="utf-8")
    match = re.search(r'__version__\s*=\s*"([^"]+)"', text)
    return match.group(1) if match else "3.0.0"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", default=None)
    args = parser.parse_args()
    version = args.version or _project_version()

    ASSETS.mkdir(parents=True, exist_ok=True)
    large = ASSETS / "wizard-large.bmp"
    small = ASSETS / "wizard-small.bmp"
    make_large(version).save(large, "BMP")
    make_small().save(small, "BMP")
    print(f"wrote {large} ({large.stat().st_size} bytes)")
    print(f"wrote {small} ({small.stat().st_size} bytes)")


if __name__ == "__main__":
    main()