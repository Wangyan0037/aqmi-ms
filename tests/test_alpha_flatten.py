# -*- coding: utf-8 -*-
"""白底交付物 alpha 通道回归测试（可直接运行: python tests/test_alpha_flatten.py）。

背景: Metashape 正射影像外围 alpha=0(透明、RGB 已填白)。GDAL
BuildOverviews(AVERAGE) 对透明区做 alpha 预乘, 金字塔里 RGB 变 (0,0,0),
忽略 alpha 的查看器(ArcMap 概视图等)显示四周黑边。
flatten_alpha 置不透明后, 基础影像与金字塔都不再出现黑边。
"""
import tempfile
from pathlib import Path

import numpy as np
from osgeo import gdal

gdal.UseExceptions()

from aqmi.postprocess.raster_crop import flatten_alpha


def make_rgba(path):
    """256x256 RGBA: RGB 全 255(白), alpha 左半 0 / 右半 255。"""
    drv = gdal.GetDriverByName("GTiff")
    ds = drv.Create(str(path), 256, 256, 4, gdal.GDT_Byte, options=["TILED=YES"])
    for b in range(3):
        ds.GetRasterBand(b + 1).Fill(255)
    alpha = np.full((256, 256), 255, np.uint8)
    alpha[:, :128] = 0
    ds.GetRasterBand(4).WriteArray(alpha)
    ds.GetRasterBand(4).SetColorInterpretation(gdal.GCI_AlphaBand)
    ds = None


def band_array(path, band_idx, overview_idx=None):
    ds = gdal.Open(str(path))
    band = ds.GetRasterBand(band_idx)
    arr = (band.GetOverview(overview_idx) if overview_idx is not None else band).ReadAsArray()
    ds = None
    return arr


def build_ov(path, level):
    ds = gdal.Open(str(path), gdal.GA_Update)
    ds.BuildOverviews("AVERAGE", [level])
    ds = None


def main():
    with tempfile.TemporaryDirectory() as td:
        tif = Path(td) / "demo.tif"
        make_rgba(tif)

        changed = flatten_alpha(tif)
        assert changed == 128 * 256, f"应改写 128*256 个像素, 实际 {changed}"
        assert (band_array(tif, 4) == 255).all(), "alpha 应全部不透明"
        for b in range(3):
            assert (band_array(tif, b + 1) == 255).all(), "RGB 应保持 255"
        print("PASS 透明区被置为不透明, RGB 不受影响")

        assert flatten_alpha(tif) == 0, "重复执行应无改动(幂等)"
        print("PASS 幂等: 已不透明时不再改写")

        rgb_only = Path(td) / "rgb.tif"
        drv = gdal.GetDriverByName("GTiff")
        ds = drv.Create(str(rgb_only), 64, 64, 3, gdal.GDT_Byte)
        for b in range(3):
            ds.GetRasterBand(b + 1).Fill(255)
        ds = None
        assert flatten_alpha(rgb_only) == 0, "无 alpha 波段应返回 0"
        print("PASS 无 alpha 波段的 RGB 影像直接跳过")

        # 核心回归: 未 flatten 时金字塔透明区被预乘成 0(黑边); flatten 后保持白
        make_rgba(tif)
        build_ov(tif, 2)
        ov = band_array(tif, 1, overview_idx=0)
        assert ov[:, : ov.shape[1] // 2].min() == 0, "未 flatten 时金字塔应复现预乘黑边"
        print("PASS 复现原始问题: 透明区金字塔 RGB 被预乘成 0")

        flatten_alpha(tif)
        build_ov(tif, 4)
        ov = band_array(tif, 1, overview_idx=1)
        assert (ov == 255).all(), "flatten 后金字塔应保持纯白"
        print("PASS flatten 后金字塔不再有黑边")

    print("全部通过")


if __name__ == "__main__":
    main()
