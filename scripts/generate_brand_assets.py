#!/usr/bin/env python3
"""Draw the integration's brand artwork from scratch with Pillow.

Original artwork: a generic navy tracker tag with a Bluetooth rune and teal
sonar arcs. It contains no vendor logo or trademarked artwork. Output PNGs
carry no metadata chunks (scripts/audit_no_secrets.py verifies that).

    python3 scripts/generate_brand_assets.py
"""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent.parent
BRAND_DIR = ROOT / "custom_components" / "eufy_smarttrack_ble" / "brand"

SUPERSAMPLE = 4
NAVY_TOP = (22, 52, 92)
NAVY_BOTTOM = (8, 22, 46)
TEAL = (25, 211, 197)
TEAL_LIGHT = (153, 246, 228)
WHITE = (240, 253, 250)
WORDMARK = (20, 184, 166)
TAGLINE = (100, 116, 139)

BOLD_FONTS = (
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
)
REGULAR_FONTS = (
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "C:/Windows/Fonts/arial.ttf",
)


def _font(candidates: tuple[str, ...], size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in candidates:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def _vertical_gradient(size: int, top: tuple[int, int, int], bottom: tuple[int, int, int]) -> Image.Image:
    column = Image.new("RGB", (1, size))
    for y in range(size):
        t = y / max(1, size - 1)
        column.putpixel((0, y), tuple(round(a + (b - a) * t) for a, b in zip(top, bottom, strict=True)))
    return column.resize((size, size))


def _round_line(draw: ImageDraw.ImageDraw, points: list[tuple[float, float]], fill: tuple[int, ...], width: int) -> None:
    """Polyline with round joints and caps."""
    draw.line(points, fill=fill, width=width, joint="curve")
    radius = width / 2
    for x, y in points:
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=fill)


def _round_arc(
    draw: ImageDraw.ImageDraw,
    centre: tuple[float, float],
    radius: float,
    half_angle: float,
    fill: tuple[int, ...],
    width: int,
) -> None:
    """Arc opening to the right, with round end caps."""
    cx, cy = centre
    draw.arc(
        (cx - radius, cy - radius, cx + radius, cy + radius),
        -half_angle,
        half_angle,
        fill=fill,
        width=width,
    )
    mid_radius = radius - width / 2
    for angle in (-half_angle, half_angle):
        x = cx + mid_radius * math.cos(math.radians(angle))
        y = cy + mid_radius * math.sin(math.radians(angle))
        draw.ellipse((x - width / 2, y - width / 2, x + width / 2, y + width / 2), fill=fill)


def draw_icon(size: int) -> Image.Image:
    """Return the square icon at ``size`` pixels, transparent outside the tag."""
    s = size * SUPERSAMPLE
    margin = round(s * 0.055)

    # Tag body: rounded square with a keyring hole punched through one corner.
    body_mask = Image.new("L", (s, s), 0)
    mask_draw = ImageDraw.Draw(body_mask)
    mask_draw.rounded_rectangle((margin, margin, s - margin, s - margin), radius=round(s * 0.23), fill=255)
    hole_centre = (s * 0.235, s * 0.235)
    hole_radius = s * 0.062
    mask_draw.ellipse(
        (
            hole_centre[0] - hole_radius,
            hole_centre[1] - hole_radius,
            hole_centre[0] + hole_radius,
            hole_centre[1] + hole_radius,
        ),
        fill=0,
    )

    body = _vertical_gradient(s, NAVY_TOP, NAVY_BOTTOM).convert("RGBA")

    # Soft teal glow behind the rune, clipped to the body.
    glow = Image.new("L", (s, s), 0)
    glow_centre = (s * 0.43, s * 0.52)
    glow_radius = s * 0.30
    ImageDraw.Draw(glow).ellipse(
        (
            glow_centre[0] - glow_radius,
            glow_centre[1] - glow_radius,
            glow_centre[0] + glow_radius,
            glow_centre[1] + glow_radius,
        ),
        fill=70,
    )
    glow = glow.filter(ImageFilter.GaussianBlur(s * 0.09))
    body = Image.composite(Image.new("RGBA", (s, s), (*TEAL, 255)), body, glow)

    art = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(art)

    # Rim light and keyring grommet.
    rim = round(s * 0.012)
    draw.rounded_rectangle(
        (margin + rim, margin + rim, s - margin - rim, s - margin - rim),
        radius=round(s * 0.23) - rim,
        outline=(*TEAL, 70),
        width=rim,
    )
    grommet = hole_radius + s * 0.022
    draw.ellipse(
        (
            hole_centre[0] - grommet,
            hole_centre[1] - grommet,
            hole_centre[0] + grommet,
            hole_centre[1] + grommet,
        ),
        outline=(*TEAL, 255),
        width=round(s * 0.022),
    )

    # Sonar arcs radiating from the rune.
    centre = (s * 0.43, s * 0.52)
    for radius, alpha in ((0.235, 255), (0.325, 190), (0.415, 120)):
        _round_arc(draw, centre, s * radius, 38, (*TEAL, alpha), round(s * 0.040))

    # Bluetooth rune.
    cx, cy = centre
    height = s * 0.36
    width = s * 0.19
    top = (cx, cy - height / 2)
    bottom = (cx, cy + height / 2)
    right_upper = (cx + width / 2, cy - height / 4)
    right_lower = (cx + width / 2, cy + height / 4)
    left_upper = (cx - width / 2, cy - height / 4)
    left_lower = (cx - width / 2, cy + height / 4)
    _round_line(
        draw,
        [left_upper, right_lower, bottom, top, right_upper, left_lower],
        (*WHITE, 255),
        round(s * 0.038),
    )

    body.alpha_composite(art)
    body.putalpha(ImageChops.multiply(body.getchannel("A"), body_mask))
    return body.resize((size, size), Image.Resampling.LANCZOS)


def draw_logo(height: int) -> Image.Image:
    """Return the landscape logo: icon plus a plain-text wordmark."""
    s = height * SUPERSAMPLE
    title_font = _font(BOLD_FONTS, round(s * 0.36))
    tagline_font = _font(REGULAR_FONTS, round(s * 0.155))
    title = "SmartTrack BLE"
    tagline = "Local Bluetooth for Home Assistant"

    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    title_box = probe.textbbox((0, 0), title, font=title_font)
    tagline_box = probe.textbbox((0, 0), tagline, font=tagline_font)
    gap = round(s * 0.12)
    text_width = max(title_box[2], tagline_box[2])
    width = s + gap + text_width + round(s * 0.10)

    logo = Image.new("RGBA", (width, s), (0, 0, 0, 0))
    logo.alpha_composite(draw_icon(height).resize((s, s), Image.Resampling.LANCZOS))
    draw = ImageDraw.Draw(logo)
    x = s + gap
    draw.text((x, s * 0.19 - title_box[1]), title, font=title_font, fill=(*WORDMARK, 255))
    draw.text((x, s * 0.64 - tagline_box[1]), tagline, font=tagline_font, fill=(*TAGLINE, 255))

    final_width = round(width / SUPERSAMPLE / 2) * 2  # even, so @2x is exactly double
    return logo.resize((final_width, height), Image.Resampling.LANCZOS)


def save_clean(image: Image.Image, path: Path) -> None:
    """Write a PNG with pixel data only: no text, time, EXIF or ICC chunks."""
    clean = Image.new("RGBA", image.size)
    clean.paste(image)
    clean.info.clear()
    clean.save(path, format="PNG", optimize=True)


def main() -> None:
    BRAND_DIR.mkdir(parents=True, exist_ok=True)
    save_clean(draw_icon(256), BRAND_DIR / "icon.png")
    save_clean(draw_icon(512), BRAND_DIR / "icon@2x.png")
    logo = draw_logo(192)
    save_clean(logo, BRAND_DIR / "logo.png")
    logo_2x = draw_logo(384).resize((logo.width * 2, logo.height * 2), Image.Resampling.LANCZOS)
    save_clean(logo_2x, BRAND_DIR / "logo@2x.png")
    for path in sorted(BRAND_DIR.glob("*.png")):
        with Image.open(path) as written:
            print(f"{path.relative_to(ROOT)}: {written.size[0]}x{written.size[1]}")


if __name__ == "__main__":
    main()
