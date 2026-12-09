import json
from functools import reduce
from io import BytesIO
from itertools import count
from math import ceil, cos, isfinite, sqrt, tau
from pathlib import Path
from statistics import median_low
from typing import Annotated, Literal

from mcp.server import MCPServer
from PIL import Image, ImageChops, ImageCms, ImageColor, ImageOps
from pydantic import Field

server = MCPServer("DTF MCP")
DEFAULT_DPI = 300
MAX_PIXELS = 48_000_000
Background = Literal["auto", "alpha", "black", "white"]


def detect_background(rgba: Image.Image) -> str:
    if rgba.getchannel("A").getextrema()[0] < 255:
        return "alpha"
    right, bottom = rgba.width - 1, rgba.height - 1
    corners = [rgba.getpixel((x, y))[:3] for x in (0, right) for y in (0, bottom)]
    if all(max(pixel) <= 8 for pixel in corners):
        return "black"
    if all(min(pixel) >= 247 for pixel in corners):
        return "white"
    border = [rgba.getpixel(point)[:3] for i in range(17) for point in (
        (right * i // 16, 0), (right * i // 16, bottom), (0, bottom * i // 16), (right, bottom * i // 16),
    )]
    matte = tuple(median_low(channel) for channel in zip(*border))

    def matches(pixel):
        return max(abs(value - base) for value, base in zip(pixel, matte)) <= 8

    if all(map(matches, corners)) and sum(map(matches, border)) >= .8 * len(border):
        return "#%02x%02x%02x" % matte
    raise ValueError("No uniform background detected. Choose background='alpha', 'black', or 'white'.")


def screen(coverage: Image.Image, lpi: int, dpi: int) -> Image.Image:
    """Rank a periodic dot field so each input tone gets its share of ink."""
    side = round(4 * sqrt(2) * dpi / lpi)
    wave = [cos(tau * 4 * i / side) for i in range(side)]
    field = [wave[(x + y) % side] + wave[(y - x) % side]
             for y in range(side) for x in range(side)]
    tile = bytearray(len(field))
    for rank, index in enumerate(sorted(range(len(field)), key=field.__getitem__, reverse=True)):
        tile[index] = (2 * rank + 1) * 255 // (2 * len(field))
    w, h = coverage.size
    rows = [(tile[y * side:(y + 1) * side] * ceil(w / side))[:w] for y in range(min(side, h))]
    full_tiles, remaining = divmod(h, side)
    thresholds = Image.frombytes("L", (w, h), b"".join(rows) * full_tiles + b"".join(rows[:remaining]))
    return ImageChops.subtract(coverage, thresholds).point([0] + [255] * 255)


@server.tool()
def halftone(
    image_path: Annotated[str, Field(description="Absolute path of a local PNG or JPEG.")],
    background: Background = "auto",
    width_cm: Annotated[float | None, Field(gt=0, allow_inf_nan=False, description="Print width in cm.")] = None,
    lpi: Annotated[int, Field(ge=15, le=60, description="Screen ruling in lines per inch.")] = 40,
    dpi: Annotated[int, Field(ge=150, le=1200, description="Output resolution in pixels per inch.")] = DEFAULT_DPI,
) -> dict[str, str | int | float]:
    """Prepare a local DTF PNG with a 45-degree dot screen and binary alpha.

    Auto uses existing transparency or detects a uniform matte, including colored backgrounds.
    Force alpha to retain opaque ink, or black/white to screen against that garment color.
    Returns the new file path, print size, and verified pixel counts.
    """
    path = Path(image_path).expanduser()
    if not path.is_absolute() or not path.is_file():
        raise ValueError("Supply the absolute path of an existing local PNG or JPEG.")
    with Image.open(path, formats=("PNG", "JPEG")) as source:
        if source.width * source.height > MAX_PIXELS or getattr(source, "n_frames", 1) != 1:
            raise ValueError("Use a single image of up to 48 megapixels.")
        image = ImageOps.exif_transpose(source)
        if image.mode.startswith("I"):
            image = image.convert("I").point(lambda value: value / 257).convert("L")
        input_dpi = source.info.get("dpi", (DEFAULT_DPI, DEFAULT_DPI))[0]
        rgba = image.convert("RGBA")
        srgb = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB"))
        if profile := source.info.get("icc_profile"):
            icc = ImageCms.ImageCmsProfile(BytesIO(profile))
            mode = {"RGB": "RGB", "GRAY": "L", "CMYK": "CMYK"}.get(icc.profile.xcolor_space.strip())
            if not mode:
                raise ValueError("Convert this color profile to sRGB before processing.")
            rgb = ImageCms.profileToProfile(image.convert(mode), icc, srgb, outputMode="RGB")
            rgb.putalpha(rgba.getchannel("A"))
            rgba = rgb

    if width_cm is None:
        input_dpi = input_dpi if isfinite(input_dpi) and input_dpi > 0 else DEFAULT_DPI
        width_cm = rgba.width / input_dpi * 2.54
    if not 0 < width_cm <= MAX_PIXELS * 2.54 / dpi:
        raise ValueError("Supply a finite, positive print width.")
    width = max(1, round(width_cm / 2.54 * dpi))
    height = max(1, round(width * rgba.height / rgba.width))
    if width * height > MAX_PIXELS:
        raise ValueError("Output exceeds 48 megapixels. Choose a smaller width_cm.")
    detected = detect_background(rgba) if background == "auto" else background

    rgba = rgba.resize((width, height), Image.Resampling.LANCZOS)
    coverage = rgba.getchannel("A")
    rgb = rgba.convert("RGB")
    if detected != "alpha":
        matte = ImageColor.getrgb(detected)
        bands = rgb.split()
        # Minimum opacity that keeps each recovered ink channel within 0..255.
        contrast = (band.point([
            round(255 * max((v - base) / max(1, 255 - base), (base - v) / max(1, base)))
            for v in range(256)
        ]) for band, base in zip(bands, matte))
        strength = reduce(ImageChops.lighter, contrast)
        # Dense, darker dots keep faint glows close to their original ink colors.
        ink = strength.point([round(255 * v / (v + .12 * (255 - v))) for v in range(256)])
        if detected.startswith("#"):
            # Fade compression noise near the detected color before screening.
            delta = reduce(ImageChops.lighter, (band.point([abs(v - base) for v in range(256)])
                                               for band, base in zip(bands, matte)))
            fade = delta.point([min(255, max(0, v - 8) * 32) for v in range(256)])
            coverage = ImageChops.multiply(coverage, fade)
        contributions = [
            ImageChops.subtract(band, ink.point([round(base * (255 - a) / 255) for a in range(256)]))
            for band, base in zip(bands, matte)
        ]
        rgb = Image.merge("RGBa", (*contributions, ink)).convert("RGBA").convert("RGB")
        coverage = ImageChops.multiply(coverage, ink)
    rgb.putalpha(screen(coverage, lpi, dpi))
    rgb.info.clear()

    for number in count(1):
        suffix = "" if number == 1 else f"-{number}"
        output = path.with_name(f"{path.stem}-halftone{suffix}.png")
        try:
            stream = output.open("xb")
        except FileExistsError:
            continue
        try:
            with stream:
                rgb.save(stream, format="PNG", dpi=(dpi, dpi), icc_profile=srgb.tobytes())
            with Image.open(output) as saved:
                histogram = saved.getchannel("A").histogram()
            if sum(histogram[1:255]):
                raise ValueError("The saved PNG contains partial alpha.")
        except BaseException:
            output.unlink(missing_ok=True)
            raise
        return {
            "path": str(output), "background": detected, "width_px": width, "height_px": height,
            "width_cm": round(width / dpi * 2.54, 3), "height_cm": round(height / dpi * 2.54, 3),
            "dpi": dpi, "lpi": lpi, "transparent": histogram[0], "opaque": histogram[255],
            "semitransparent": sum(histogram[1:255]),
        }


@server.prompt(name="halftone")
def halftone_prompt(image_path: str) -> str:
    """Prepare an image for DTF printing using the halftone tool."""
    arguments = json.dumps({"image_path": image_path}, ensure_ascii=False)
    return f"Run the DTF MCP halftone tool with {arguments}. Return the PNG path and its verified alpha counts."


def main() -> None:
    server.run()


if __name__ == "__main__":
    main()
