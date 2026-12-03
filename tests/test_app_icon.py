"""Asset-only tests for the independent, badge-free application icon."""
from pathlib import Path
import struct
import unittest

ROOT = Path(__file__).resolve().parents[1]
ASSET = ROOT / "awqm" / "assets" / "app.ico"
SIZES = (16, 20, 24, 32, 48, 64, 128, 256)


class AppIconTests(unittest.TestCase):
    def test_multiresolution_32bit_icon_has_trace_and_transparency(self):
        data = ASSET.read_bytes()
        self.assertEqual(struct.unpack_from("<HHH", data), (0, 1, len(SIZES)))
        offset = 6 + 16 * len(SIZES)
        for i, size in enumerate(SIZES):
            with self.subTest(size=size):
                w, h, colors, reserved, planes, bpp, length, frame = struct.unpack_from(
                    "<BBBBHHII", data, 6 + 16 * i
                )
                self.assertEqual((w or 256, h or 256, colors, reserved, planes, bpp),
                                 (size, size, 0, 0, 1, 32))
                self.assertEqual(frame, offset)
                stride = ((size + 31) // 32) * 4
                self.assertEqual(length, 40 + 4 * size * size + stride * size)
                self.assertLessEqual(frame + length, len(data))
                self.assertEqual(struct.unpack_from("<IiiHHI", data, frame),
                                 (40, size, size * 2, 1, 32, 0))
                pixels = data[frame + 40:frame + 40 + 4 * size * size]
                mask = data[frame + 40 + 4 * size * size:frame + length]
                rgba = list(struct.iter_unpack("<BBBB", pixels))
                self.assertTrue(any(a == 0 for _, _, _, a in rgba))
                self.assertTrue(any((b, g, r, a) == (207, 229, 19, 255)
                                    for b, g, r, a in rgba))
                for j, (_, _, _, a) in enumerate(rgba):
                    row, col = divmod(j, size)
                    self.assertEqual(bool(mask[row * stride + col // 8] & (128 >> (col % 8))), a == 0)
                offset += length
        self.assertEqual(offset, len(data))


if __name__ == "__main__":
    unittest.main()
