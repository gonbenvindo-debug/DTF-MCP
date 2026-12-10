import json
from functools import reduce
from io import BytesIO
from itertools import count
from math import ceil, cos, isfinite, pi, sqrt, tau
from pathlib import Path
from random import Random
from statistics import median_low
from typing import Annotated, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from PIL import Image, ImageChops, ImageCms, ImageColor, ImageDraw, ImageFilter, ImageOps
from pydantic import Field

server = MCPServer("DTF MCP")
DEFAULT_DPI = 300
DEFAULT_LPI = 12
MAX_PIXELS = 48_000_000
Background = Literal["auto", "alpha", "black", "white"]


def background_settings(rgba: Image.Image, requested: Background) -> tuple[str, int]:
    if requested not in ("auto", "black") or rgba.getchannel("A").getextrema()[0] < 255:
        return ("alpha" if requested == "auto" else requested), 0
    right, bottom = rgba.width - 1, rgba.height - 1
    corners = [rgba.getpixel((x, y))[:3] for x in (0, right) for y in (0, bottom)]
    black_corners = all(max(pixel) <= 8 for pixel in corners)
    if requested == "auto" and all(min(pixel) >= 247 for pixel in corners):
        return "white", 0
    border = [rgba.getpixel(point)[:3] for i in range(17) for point in (
        (right * i // 16, 0), (right * i // 16, bottom), (0, bottom * i // 16), (right, bottom * i // 16),
    )]
    matte = tuple(median_low(channel) for channel in zip(*border))

    def matches(pixel):
        return max(abs(value - base) for value, base in zip(pixel, matte)) <= 8

    uniform = all(map(matches, corners)) and sum(map(matches, border)) >= .8 * len(border)
    if requested == "auto" and uniform and not black_corners:
        return "#%02x%02x%02x" % matte, 0
    edge_luma = median_low((299 * r + 587 * g + 114 * b + 500) // 1000 for r, g, b in border)
    if all(max(pixel) <= 64 for pixel in corners) and 2 <= edge_luma <= 32:
        return "black", min(52, 14 + 2 * edge_luma)
    if requested == "black" or black_corners:
        return "black", 0
    raise ValueError("No uniform background detected. Choose background='alpha', 'black', or 'white'.")


def shadow_mask(rgb: Image.Image, strength: Image.Image, floor: int) -> Image.Image:
    def ramp(value: float) -> int:
        t = min(1, max(0, value))
        return round(255 * t * t * (3 - 2 * t))

    # Luma separates the dark field; the channel peak protects saturated blue light.
    light = ImageChops.lighter(rgb.convert("L"), strength.point(lambda v: .30 * v))
    mask = light.point([ramp((v - floor) / 48) for v in range(256)])
    feather = round(min(rgb.size) * .065)
    if feather < 2:
        return mask
    edge = Image.new("L", rgb.size, 255)
    draw = ImageDraw.Draw(edge)
    for i in range(feather):
        draw.rectangle((i, i, rgb.width - 1 - i, rgb.height - 1 - i), outline=ramp(i / feather))
    return ImageChops.multiply(mask, edge)


def screen(coverage: Image.Image, lpi: int, dpi: int) -> Image.Image:
    """Rank a periodic dot field so each input tone gets its share of ink."""
    # A longer repeat keeps fine rulings accurate when the pitch is only a few pixels.
    cycles = 4 if lpi <= 60 else 32
    side = max(2 * cycles + 1, round(cycles * sqrt(2) * dpi / lpi))
    wave = [cos(tau * cycles * i / side) for i in range(side)]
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


def square_extrema(mask: Image.Image, radius: int, expand: bool) -> Image.Image:
    # Separate 1D passes keep a single contributing pixel detectable even at 1200 dpi.
    table = [0] + [255] * 255 if expand else [0] * 255 + [255]
    return mask.filter(ImageFilter.BoxBlur((radius, 0))).point(table).filter(ImageFilter.BoxBlur((0, radius))).point(table)


def production_screen(coverage: Image.Image, lpi: int, dpi: int, matte_strength: Image.Image | None) -> Image.Image:
    """Render full dots at sparse tones and join adjacent dots at denser tones."""
    lo, hi = coverage.getextrema()
    if lo == hi and lo in (0, 255):
        return coverage
    pitch = dpi / lpi
    radius = max(1, round((pitch * .46 - 1) / 2))
    diameter = 2 * radius + 1
    if min(coverage.size) < diameter:
        raise ValueError("The canvas is narrower than one production dot. Increase width_cm.")
    row_pitch = pitch * sqrt(3) / 2
    # In a triangle of three sampled sites, ink covers a sector, a strip or the whole face.
    area = pitch * row_pitch / 2
    r = diameter / 2
    one = pi * r**2 / (6 * area)
    two = (pitch * r - r**2 / sqrt(3)) / area
    levels = [round(255 * (3*q*(1-q)**2*one + 3*q*q*(1-q)*two + q**3))
              for q in (i / 255 for i in range(256))]
    probability = [min(range(256), key=lambda i: abs(levels[i] - v)) / 255 for v in range(256)]
    probability[0], probability[255] = 0, 1
    blur = ImageFilter.BoxBlur(pitch / 3)
    tone = coverage.filter(blur).load()
    strength = matte_strength.filter(blur).load() if matte_strength is not None else None
    if matte_strength is not None or not any(coverage.histogram()[1:255]):
        core = matte_strength.point(lambda v: 255 if v >= 185 else 0) if matte_strength is not None else coverage
        # Open solid ink, close small voids, and reserve clearance around the resulting contour.
        mask = square_extrema(square_extrema(square_extrema(core, radius, False), 2 * radius, True), radius, False)
        if matte_strength is None:
            return mask
        guard = square_extrema(mask, radius + ceil(pitch / 2), True).load()
    else:
        mask = Image.new("L", coverage.size)
    draw = ImageDraw.Draw(mask)
    rng = Random(855)
    previous = {}
    for row in range(ceil(coverage.height / row_pitch)):
        y = radius + round(row * row_pitch)
        if y + radius >= coverage.height:
            break
        current = {}
        for col in range(ceil(coverage.width / pitch)):
            x = radius + round((col + (row % 2) / 2) * pitch)
            if x + radius >= coverage.width:
                break
            sample = rng.random()
            level = tone[x, y]
            if strength is not None:
                printed = not guard[x, y] and sample < min(1, level / 80, strength[x, y] / 32)
            else:
                printed = sample < probability[level]
            if not printed:
                continue
            point = (x, y)
            draw.ellipse((x-radius, y-radius, x+radius, y+radius), fill=255)
            if strength is not None:
                continue
            left = current.get(col - 1)
            above_left = previous.get(col - 1 + row % 2)
            above_right = previous.get(col + row % 2)
            for neighbor in (left, above_left, above_right):
                if neighbor:
                    draw.line((neighbor, point), fill=255, width=diameter)
            if left and above_left:
                draw.polygon((left, above_left, point), fill=255)
            if above_left and above_right:
                draw.polygon((above_left, above_right, point), fill=255)
            current[col] = point
        previous = current
    return mask


@server.tool()
def halftone(
    image_path: Annotated[str, Field(description="Absolute path of a local PNG or JPEG.")],
    background: Background = "auto",
    width_cm: Annotated[float | None, Field(gt=0, allow_inf_nan=False, description="Print width in cm.")] = None,
    lpi: Annotated[int, Field(ge=12, description="Nominal lines per inch at the final print size.")] = DEFAULT_LPI,
    dpi: Annotated[int, Field(ge=150, le=1200, description="Output resolution in pixels per inch.")] = DEFAULT_DPI,
    profile: Literal["auto", "classic", "production"] = "auto",
) -> dict[str, str | int | float]:
    """Prepare a local DTF PNG with binary alpha. Classic uses a 45-degree screen.

    Auto selects production (12 LPI by default) for rulings through 20 LPI, otherwise classic.
    Auto uses existing transparency, detects uniform mattes, or fades a dark textured backdrop to black fabric.
    Force alpha to retain opaque ink, or black/white to screen against that garment color.
    Returns the new file path, print size, and verified pixel counts.
    """
    if profile == "auto":
        profile = "production" if lpi <= 20 else "classic"
    if profile == "production" and not 12 <= lpi <= 20:
        raise ToolError("The production profile supports 12 to 20 LPI. Use classic for finer rulings.")
    max_lpi = int(dpi / sqrt(2))
    if lpi > max_lpi:
        raise ToolError(f"A 45-degree screen at {dpi} dpi supports up to {max_lpi} LPI. Lower lpi or raise dpi.")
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
        if icc_bytes := source.info.get("icc_profile"):
            icc = ImageCms.ImageCmsProfile(BytesIO(icc_bytes))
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
    detected, shadow_floor = background_settings(rgba, background)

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
        if shadow_floor:
            coverage = ImageChops.multiply(coverage, shadow_mask(rgb, strength, shadow_floor))
        if profile == "production" and detected == "white":
            # Suppress near-white JPEG and matte noise before it becomes full-sized ink.
            coverage = ImageChops.multiply(coverage, strength.point([min(255, max(0, v - 6) * 32) for v in range(256)]))
        if detected.startswith("#"):
            # Fade compression noise near the detected color before screening.
            delta = reduce(ImageChops.lighter, (band.point([abs(v - base) for v in range(256)])
                                               for band, base in zip(bands, matte)))
            fade = delta.point([min(255, max(0, v - 8) * 32) for v in range(256)])
            coverage = ImageChops.multiply(coverage, fade)
        if profile == "production":
            strength = ImageChops.multiply(coverage, strength)
            mask = production_screen(ImageChops.multiply(coverage, ink), lpi, dpi, strength)
            # Recover ink against the garment using the area the physical screen actually prints.
            ink = mask.filter(ImageFilter.BoxBlur(dpi / lpi * .8)).point(lambda v: max(45, v))
            bands = Image.composite(rgb, Image.new("RGB", rgb.size, matte), coverage).split()
        else:
            mask = screen(ImageChops.multiply(coverage, ink), lpi, dpi)
        contributions = [
            ImageChops.subtract(band, ink.point([round(base * (255 - a) / 255) for a in range(256)]))
            for band, base in zip(bands, matte)
        ]
        rgb = Image.merge("RGBa", (*contributions, ink)).convert("RGBA").convert("RGB")
    elif profile == "production":
        mask = production_screen(coverage, lpi, dpi, None)
        if coverage.getextrema()[0] == 0:
            # A full dot crossing a transparent edge takes its ink from the visible neighbours.
            edge_ink = rgba.convert("RGBa").filter(ImageFilter.BoxBlur(2 * dpi / lpi)).convert("RGBA")
            rgb = Image.composite(rgb, edge_ink.convert("RGB"), coverage.point([0] + [255] * 255))
    else:
        mask = screen(coverage, lpi, dpi)
    rgb.putalpha(mask)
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
            "dpi": dpi, "lpi": lpi, "profile": profile, "transparent": histogram[0], "opaque": histogram[255],
            "semitransparent": sum(histogram[1:255]),
        }


@server.prompt(name="halftone")
def halftone_prompt(image_path: str, settings: str = "") -> str:
    """Prepare an image for DTF printing using the halftone tool."""
    arguments = json.dumps({"image_path": image_path}, ensure_ascii=False)
    return (f"Run the DTF MCP halftone tool with {arguments}. Default to 12 LPI in production at 300 dpi. "
            "Apply the user's requested LPI if given. Use the automatic profile unless explicitly specified. "
            f"Return the PNG path, LPI and verified alpha counts. {settings}").rstrip()


def main() -> None:
    server.run()


if __name__ == "__main__":
    main()
