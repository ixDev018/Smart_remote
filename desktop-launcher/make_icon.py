"""Generates a crisp multi-resolution RemotePlus icon (.ico) and PIL Image for the Windows tray."""

from __future__ import annotations

from pathlib import Path
from PIL import Image, ImageDraw


def create_remoteplus_image(size: int = 256) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Rounded dark navy background
    pad = max(1, size // 16)
    r = max(4, size // 5)
    draw.rounded_rectangle(
        [pad, pad, size - pad, size - pad],
        radius=r,
        fill=(13, 19, 33, 255),
        outline=(59, 130, 246, 255),
        width=max(2, size // 28),
    )

    # Inner screen / touchpad frame
    sx0, sy0 = int(size * 0.22), int(size * 0.23)
    sx1, sy1 = int(size * 0.78), int(size * 0.65)
    draw.rounded_rectangle(
        [sx0, sy0, sx1, sy1],
        radius=max(3, size // 14),
        fill=(24, 34, 54, 255),
        outline=(56, 189, 248, 255),
        width=max(2, size // 36),
    )

    # Center glowing cyan pointer dot
    cx, cy = size // 2, int(size * 0.44)
    cr = max(3, int(size * 0.085))
    draw.ellipse([cx - cr, cy - cr, cx + cr, cy + cr], fill=(56, 189, 248, 255))

    # Bottom keyboard/remote bar
    bx0, by0 = int(size * 0.30), int(size * 0.74)
    bx1, by1 = int(size * 0.70), int(size * 0.82)
    draw.rounded_rectangle(
        [bx0, by0, bx1, by1],
        radius=max(2, size // 32),
        fill=(148, 163, 184, 255),
    )
    return img


def main() -> None:
    out_path = Path(__file__).resolve().parent / "remoteplus.ico"
    base = create_remoteplus_image(256)
    base.save(
        out_path,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    print(f"Generated {out_path}")


if __name__ == "__main__":
    main()
