import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from mcp import StdioServerParameters
from mcp.client import Client
from PIL import Image, ImageStat


class HalftoneTest(unittest.IsolatedAsyncioTestCase):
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
                        result = await client.call_tool("halftone", {"image_path": str(path)})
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
