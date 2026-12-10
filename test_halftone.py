import sys
import unittest
from itertools import groupby
from pathlib import Path
from tempfile import TemporaryDirectory

from mcp import StdioServerParameters
from mcp.client import Client
from PIL import Image, ImageChops, ImageStat


class HalftoneTest(unittest.IsolatedAsyncioTestCase):
    async def test_requested_ruling(self):
        process = StdioServerParameters(command=sys.executable, args=["-m", "dtf_mcp"])
        with TemporaryDirectory() as folder:
            path = Path(folder, "tint.png")
            Image.new("RGBA", (300, 180), (0, 100, 255, 128)).save(path)
            async with Client(process) as client:
                options = {"image_path": str(path)}
                prompt = await client.get_prompt("halftone", {**options, "settings": "usa 150 LPI"})
                self.assertIn("usa 150 LPI", prompt.messages[0].content.text)
                for args, expected in [({"lpi": 100}, 100), ({"lpi": 150}, 150), ({"lpi": 40}, 40)]:
                    result = await client.call_tool("halftone", {**options, **args})
                    self.assertFalse(result.is_error, result.content)
                    report = result.structured_content
                    self.assertEqual((report["lpi"], report["dpi"], report["semitransparent"]), (expected, 300, 0))
                    with Image.open(report["path"]) as saved:
                        mask = saved.getchannel("A")
                        # At half coverage, horizontal transitions measure the 45-degree screen pitch.
                        changes = ImageChops.difference(mask, ImageChops.offset(mask, 1, 0)).crop((1, 0, *mask.size))
                        measured = changes.histogram()[255] / (changes.width * changes.height) * 300 / 2**.5
                        self.assertAlmostEqual(measured, expected, delta=2)
                invalid = await client.call_tool("halftone", {**options, "lpi": 250})
                self.assertTrue(invalid.is_error)
                self.assertIn("212 LPI", invalid.content[0].text)

    async def test_production_dot_and_gap(self):
        process = StdioServerParameters(command=sys.executable, args=["-m", "dtf_mcp"])
        with TemporaryDirectory() as folder:
            path = Path(folder, "pastel.png")
            Image.new("RGB", (240, 160), (250, 177, 200)).save(path)
            async with Client(process) as client:
                options = {"image_path": str(path), "background": "white"}
                for args, ruling, diameter in [({}, 12, 11), ({"lpi": 20}, 20, 7), ({"dpi": 600}, 12, 23)]:
                    result = await client.call_tool("halftone", {**options, **args})
                    self.assertFalse(result.is_error, result.content)
                    report = result.structured_content
                    self.assertEqual((report["profile"], report["lpi"], report["semitransparent"]), ("production", ruling, 0))
                    with Image.open(report["path"]) as saved:
                        alpha = saved.getchannel("A")
                        y = diameter // 2
                        row = list(alpha.crop((0, y, alpha.width, y + 1)).tobytes())
                        runs = [(value, len(list(run))) for value, run in groupby(row)]
                        self.assertEqual(runs[:2], [(255, diameter), (0, round(report["dpi"] / ruling) - diameter)])
                invalid = await client.call_tool("halftone", {**options, "profile": "production", "lpi": 60})
                self.assertTrue(invalid.is_error)
                art = Image.new("RGBA", (100, 100))
                art.paste((50, 20, 200, 255), (25, 25, 75, 75))
                art.putpixel((8, 8), (50, 20, 200, 255))
                art.paste((0, 0, 0, 0), (50, 50, 52, 52))
                art.save(path)
                result = await client.call_tool("halftone", {"image_path": str(path)})
                self.assertFalse(result.is_error, result.content)
                with Image.open(result.structured_content["path"]) as saved:
                    self.assertEqual(saved.getchannel("A").getbbox(), (25, 25, 75, 75))
                    self.assertEqual(saved.getchannel("A").histogram()[255], 50 * 50)

    async def test_dark_backdrop_does_not_print_a_rectangle(self):
        process = StdioServerParameters(command=sys.executable, args=["-m", "dtf_mcp"])
        with TemporaryDirectory() as folder:
            path = Path(folder, "glow.png")
            art = Image.new("RGB", (192, 128), (2, 8, 24))
            art.paste((6, 24, 65), (48, 0, 144, 128))
            art.paste((0, 0, 255), (64, 32, 96, 96))
            art.paste((32, 220, 255), (96, 32, 128, 96))
            art.save(path)
            async with Client(process) as client:
                for mode in ("auto", "black"):
                    report = await client.call_tool("halftone", {"image_path": str(path), "background": mode})
                    self.assertFalse(report.is_error, report.content)
                    with Image.open(report.structured_content["path"]) as saved:
                        alpha = saved.getchannel("A")
                        self.assertIsNone(alpha.crop((0, 0, 48, 128)).getbbox())
                        self.assertIsNone(alpha.crop((0, 0, 192, 1)).getbbox())
                        self.assertGreater(ImageStat.Stat(alpha.crop((66, 34, 94, 94))).mean[0], 200)
                        self.assertEqual(alpha.crop((98, 34, 126, 94)).getextrema(), (255, 255))

    async def test_print_workflow(self):
        process = StdioServerParameters(command=sys.executable, args=["-m", "dtf_mcp"])
        with TemporaryDirectory() as folder:
            path = Path(folder, "art.png")
            async with Client(process) as client:
                self.assertEqual([t.name for t in (await client.list_tools()).tools], ["halftone"])
                self.assertEqual([p.name for p in (await client.list_prompts()).prompts], ["halftone"])
                prompt = await client.get_prompt("halftone", {"image_path": str(path)})
                self.assertIn("art.png", prompt.messages[0].content.text)
                cases = [("black", (0, 0, 0)), ("white", (255, 255, 255)),
                         ("#0d1932", (13, 25, 50)), ("#ff9900", (255, 153, 0)), ("alpha", (0, 0, 0))]
                for mode, matte in cases:
                    with self.subTest(mode=mode):
                        art = Image.new("RGBA", (126, 84), (*matte, 255))
                        if mode.startswith("#"):
                            art.paste(tuple(max(0, v - 3) for v in matte) + (255,), (0, 0, 6, 6))
                        art.paste((12, 41, 90, 128 if mode == "alpha" else 255), (21, 21, 105, 63))
                        art.save(path, dpi=(300, 300))
                        result = await client.call_tool("halftone", {"image_path": str(path), "profile": "classic"})
                        self.assertFalse(result.is_error, result.content)
                        report = result.structured_content
                        self.assertEqual(report["background"], mode)
                        self.assertEqual(report["dpi"], 300)
                        self.assertEqual(report["semitransparent"], 0)
                        with Image.open(report["path"]) as saved:
                            self.assertEqual(saved.size, art.size)
                            self.assertAlmostEqual(saved.info["dpi"][0], 300, places=1)
                            self.assertEqual([i for i, n in enumerate(saved.getchannel("A").histogram()) if n], [0, 255])
                            if mode != "alpha":
                                self.assertIsNone(saved.getchannel("A").crop((0, 0, 20, 20)).getbbox())
                            ground = Image.new("RGBA", art.size, (*matte, 255))
                            area = (21, 21, 105, 63)
                            expected = ImageStat.Stat(Image.alpha_composite(ground, art).crop(area)).mean
                            actual = ImageStat.Stat(Image.alpha_composite(ground, saved).crop(area)).mean
                            self.assertLess(max(abs(a - b) for a, b in zip(expected, actual)), 2)
                self.assertEqual(len(list(Path(folder).glob("art-halftone*.png"))), len(cases))
                result = await client.call_tool("halftone", {"image_path": str(path), "dpi": 600})
                with Image.open(result.structured_content["path"]) as saved:
                    self.assertEqual(saved.size, (252, 168))
                    self.assertAlmostEqual(saved.info["dpi"][0], 600, places=1)
