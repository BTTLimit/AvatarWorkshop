# -*- coding: utf-8 -*-
"""头像工坊宽高比回归测试：任何缩放都只能等比，不能单边拉伸。"""
import os
import sys
import tempfile
import unittest

import numpy as np
from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import avatar_cutout as core
from avatar_gui import save_limited


class AspectRatioTests(unittest.TestCase):
    def assert_proportional(self, src_size, dst_size, message=""):
        """存在同一个实数比例 s，使两轴的像素误差都不超过半像素（整数取整的物理极限）。"""
        sw, sh = src_size
        dw, dh = dst_size
        eps = 0.5 + 1e-9
        lo = max((dw - eps) / sw, (dh - eps) / sh)
        hi = min((dw + eps) / sw, (dh + eps) / sh)
        self.assertLessEqual(lo, hi,
                             f"{message} {src_size} -> {dst_size} 两轴不是同一比例")

    def test_save_limited_never_clamps_one_axis(self):
        # 这些正是旧版会拉伸的尺寸/上限组合：小边接近 64 像素时旧版把宽单独夹到 64。
        rng = np.random.default_rng(1)
        cases = [((200, 300), 500), ((100, 500), 200), ((980, 936), 300)]
        for (w, h), limit in cases:
            with self.subTest(size=(w, h), limit=limit):
                arr = rng.integers(0, 256, (h, w, 4), dtype=np.uint8)
                arr[..., 3] = 255
                im = Image.fromarray(arr, "RGBA")
                with tempfile.TemporaryDirectory() as td:
                    p = os.path.join(td, "limited.png")
                    save_limited(im, p, limit)
                    with Image.open(p) as got:
                        self.assertTrue(got.width * got.height < w * h, "测试应触发缩小")
                        self.assert_proportional((w, h), got.size, "save_limited")

    def test_save_limited_keeps_ratio_across_limits(self):
        rng = np.random.default_rng(2)
        w, h = 810, 936
        arr = rng.integers(0, 256, (h, w, 4), dtype=np.uint8)
        arr[..., 3] = 255
        im = Image.fromarray(arr, "RGBA")
        for limit in (2_000_000, 200_000, 10_000, 300):
            with self.subTest(limit=limit), tempfile.TemporaryDirectory() as td:
                p = os.path.join(td, "limited.png")
                save_limited(im, p, limit)
                with Image.open(p) as got:
                    self.assert_proportional((w, h), got.size, "save_limited")

    def test_to_square_crops_instead_of_stretching(self):
        im = Image.new("L", (100, 200), 0)
        ImageDraw.Draw(im).rectangle((40, 90, 59, 109), fill=255)  # 20×20 正方形
        out = core.to_square(im, 50)
        self.assertEqual(out.size, (50, 50))
        bbox = out.point(lambda v: 255 if v > 127 else 0).getbbox()
        self.assertIsNotNone(bbox)
        bw, bh = bbox[2] - bbox[0], bbox[3] - bbox[1]
        self.assertEqual(bw, bh, f"方形标记被压扁了: {bbox}")
        self.assertAlmostEqual(bw, 10, delta=1)

    def test_square_head_crop_is_always_square(self):
        for w, h in [(810, 936), (980, 936), (937, 980), (123, 457), (101, 201)]:
            with self.subTest(size=(w, h)):
                im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
                head = core.square_head_crop(im)
                self.assertEqual(head.width, head.height)
                self.assertEqual(head.size, (min(w, h), min(w, h)))

    def test_avatar_outputs_keep_square_geometry(self):
        cut = Image.new("RGBA", (300, 180), (0, 0, 0, 0))
        cut.paste((60, 120, 200, 255), (0, 0, 300, 180))
        for size in (128, 470):
            with self.subTest(size=size):
                sq, ci = core.build_avatars(cut, size=size)
                self.assertEqual(sq.size, (size, size))
                self.assertEqual(ci.size, (size, size))
                bbox = sq.getchannel("A").getbbox()
                self.assertIsNotNone(bbox)
                self.assertEqual(bbox[2] - bbox[0], bbox[3] - bbox[1],
                                 "方形头像的有效内容应保持 1:1")


if __name__ == "__main__":
    unittest.main(verbosity=2)
