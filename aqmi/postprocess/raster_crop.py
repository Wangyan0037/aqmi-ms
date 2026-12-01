from __future__ import annotations

import gc
import os
import time
from pathlib import Path
from typing import Optional, Tuple

import cv2
import numpy as np
from osgeo import gdal

CropWindow = Tuple[int, int, int, int]
Margins = Tuple[int, int, int, int]

# 规则测区判定阈值: 有效像素占其外接矩形面积的比例 >= 该值才执行四周裁剪;
# 斜向等不规则测区(实心度低)保持原始画幅不裁剪，黑/白背景由 fill_background_as_white 处理
SOLID_RATIO_THRESHOLD = 0.90


def find_valid_bounds(path: str | Path, block: int = 2048) -> Optional[CropWindow]:
    ds = gdal.Open(str(path))
    if ds is None:
        raise RuntimeError(f"Cannot open TIFF for bounds detection: {path}")
    try:
        window, _solid_ratio = _valid_bbox_excluding_edges(ds, block=block)
        return window
    finally:
        ds = None


def _valid_bbox_excluding_edges(ds, block: int = 2048) -> Optional[CropWindow]:
    width, height, bands = ds.RasterXSize, ds.RasterYSize, ds.RasterCount
    nodata = [ds.GetRasterBand(i + 1).GetNoDataValue() for i in range(min(3, bands))]

    cell_size = max(1, int(np.ceil(max(width, height) / 8192.0)))
    coarse_w = (width + cell_size - 1) // cell_size
    coarse_h = (height + cell_size - 1) // cell_size
    invalid_coarse = np.zeros((coarse_h, coarse_w), dtype=np.uint8)
    valid_coarse = np.zeros((coarse_h, coarse_w), dtype=np.uint8)

    def pool_any(mask, x0, y0, xs, ys):
        if cell_size == 1:
            return mask.astype(np.uint8)
        cy0, cx0 = y0 // cell_size, x0 // cell_size
        cy1 = (y0 + ys + cell_size - 1) // cell_size
        cx1 = (x0 + xs + cell_size - 1) // cell_size
        pooled = cv2.resize(
            mask.astype(np.float32),
            (cx1 - cx0, cy1 - cy0),
            interpolation=cv2.INTER_AREA,
        )
        return (pooled > 0).astype(np.uint8)

    for y0 in range(0, height, block):
        ys = min(block, height - y0)
        for x0 in range(0, width, block):
            xs = min(block, width - x0)
            arr = ds.ReadAsArray(x0, y0, xs, ys)
            if arr is None:
                continue
            if bands == 1:
                arr = arr[None, ...]

            if bands >= 3:
                valid = (arr[0] > 0) & (arr[1] > 0) & (arr[2] > 0)
                for b, nd in enumerate(nodata):
                    if nd is not None:
                        valid &= arr[b] != nd
                if arr.dtype.kind in "ui":
                    dmax = np.iinfo(arr.dtype).max
                    white_or_empty = (arr[0] == dmax) & (arr[1] == dmax) & (arr[2] == dmax)
                    if bands >= 4:
                        white_or_empty |= arr[3] == 0
                    valid &= ~white_or_empty
            else:
                nd = nodata[0] if nodata else None
                valid = (arr[0] != nd) & (arr[0] > 0) if nd is not None else (arr[0] > 0)

            cy0, cx0 = y0 // cell_size, x0 // cell_size
            cy1 = (y0 + ys + cell_size - 1) // cell_size
            cx1 = (x0 + xs + cell_size - 1) // cell_size
            invalid_coarse[cy0:cy1, cx0:cx1] |= pool_any(~valid, x0, y0, xs, ys)
            if np.any(valid):
                valid_coarse[cy0:cy1, cx0:cx1] |= pool_any(valid, x0, y0, xs, ys)

    if not valid_coarse.any():
        return None

    valid_rows = np.where(valid_coarse.any(axis=1))[0]
    valid_cols = np.where(valid_coarse.any(axis=0))[0]
    bbox_area = (valid_rows[-1] - valid_rows[0] + 1) * (valid_cols[-1] - valid_cols[0] + 1)

    def shrink(threshold: float):
        row0, row1, col0, col1 = 0, coarse_h - 1, 0, coarse_w - 1
        while row0 <= row1 and col0 <= col1:
            top = invalid_coarse[row0, col0:col1 + 1].mean() if row0 <= row1 else 0.0
            bottom = invalid_coarse[row1, col0:col1 + 1].mean() if row0 <= row1 else 0.0
            left = invalid_coarse[row0:row1 + 1, col0].mean() if col0 <= col1 else 0.0
            right = invalid_coarse[row0:row1 + 1, col1].mean() if col0 <= col1 else 0.0
            worst = max(top, bottom, left, right)
            if worst <= threshold:
                break
            if worst == top:
                row0 += 1
            elif worst == bottom:
                row1 -= 1
            elif worst == left:
                col0 += 1
            else:
                col1 -= 1
        return row0, row1, col0, col1

    rows = cols = None
    for threshold in (0.005, 0.01, 0.02, 0.05, 0.10):
        row0, row1, col0, col1 = shrink(threshold)
        if row0 > row1 or col0 > col1:
            continue
        area = (row1 - row0 + 1) * (col1 - col0 + 1)
        if area >= 0.6 * bbox_area:
            rows, cols = (row0, row1), (col0, col1)
            break

    if rows is None:
        rows = (int(valid_rows[0]), int(valid_rows[-1]))
        cols = (int(valid_cols[0]), int(valid_cols[-1]))

    window = (
        int(cols[0]) * cell_size,
        int(rows[0]) * cell_size,
        min(width, (int(cols[1]) + 1) * cell_size),
        min(height, (int(rows[1]) + 1) * cell_size),
    )
    # 实心度: 窗口内含有效像素的粗单元占比, 区分规则矩形(接近 1)与斜向不规则测区(低)
    wx0, wy0 = int(cols[0]), int(rows[0])
    wx1, wy1 = int(cols[1]) + 1, int(rows[1]) + 1
    win_cells = (wx1 - wx0) * (wy1 - wy0)
    solid_ratio = float(valid_coarse[wy0:wy1, wx0:wx1].sum() / max(1, win_cells))
    return window, solid_ratio


def _valid_bbox_excluding_edges_path(path: str | Path, block: int = 2048):
    """返回 (有效外接窗口, 实心度比例)；实心度用于区分规则矩形与不规则测区。"""
    ds = gdal.Open(str(path))
    if ds is None:
        raise RuntimeError(f"Cannot open TIFF for bounds detection: {path}")
    try:
        return _valid_bbox_excluding_edges(ds, block=block)
    finally:
        ds = None


def _raster_size(path: str | Path) -> Tuple[int, int]:
    ds = gdal.Open(str(path))
    if ds is None:
        raise RuntimeError(f"Cannot open TIFF for cropping: {path}")
    try:
        return ds.RasterXSize, ds.RasterYSize
    finally:
        ds = None


def resolve_crop_window(
    path: str | Path,
    margins: Margins = (0, 0, 0, 0),
    src_win: Optional[CropWindow] = None,
) -> Tuple[CropWindow, bool]:
    """Return ``(x, y, w, h)`` and whether a real crop should be applied.

    Irregular footprints (solid ratio below threshold) keep the full canvas.
    """
    path = Path(path)
    top, bottom, left, right = margins
    if min(top, bottom, left, right) < 0:
        raise ValueError("crop margins must be non-negative")

    width, height = _raster_size(path)

    if src_win is None:
        bounds, solid_ratio = _valid_bbox_excluding_edges_path(path)
        if bounds is None:
            raise RuntimeError(f"Cannot find valid pixels for cropping: {path}")
        if solid_ratio < SOLID_RATIO_THRESHOLD:
            # 不规则测区: 保持原始画幅不裁剪，黑/白背景交由 fill_background_as_white 填白
            return (0, 0, width, height), False
        valid_x1, valid_y1, valid_x2, valid_y2 = bounds
        crop_x = max(0, valid_x1 + left)
        crop_y = max(0, valid_y1 + top)
        crop_w = min(width - crop_x, (valid_x2 - valid_x1) - left - right)
        crop_h = min(height - crop_y, (valid_y2 - valid_y1) - top - bottom)
        if crop_w <= 0 or crop_h <= 0:
            crop_x = max(0, valid_x1)
            crop_y = max(0, valid_y1)
            crop_w = min(width - crop_x, valid_x2 - valid_x1)
            crop_h = min(height - crop_y, valid_y2 - valid_y1)
    else:
        crop_x, crop_y, crop_w, crop_h = src_win
        crop_w = min(crop_w, width - crop_x)
        crop_h = min(crop_h, height - crop_y)

    window = (int(crop_x), int(crop_y), int(crop_w), int(crop_h))
    applied = not (crop_x == 0 and crop_y == 0 and crop_w == width and crop_h == height)
    return window, applied


def crop_raster_to(
    input_path: str | Path,
    output_path: str | Path,
    margins: Margins = (0, 0, 0, 0),
    src_win: Optional[CropWindow] = None,
) -> Tuple[CropWindow, bool]:
    """Write a cropped GeoTIFF to ``output_path``; leave ``input_path`` unchanged.

    Returns ``(window, applied)``. When crop is skipped (irregular / full frame),
    does **not** write ``output_path`` (and removes a stale file if present).
    """
    input_path = Path(input_path)
    output_path = Path(output_path)
    window, applied = resolve_crop_window(input_path, margins=margins, src_win=src_win)
    crop_x, crop_y, crop_w, crop_h = window

    replace_in_place = output_path.resolve() == input_path.resolve()

    if not applied:
        if not replace_in_place and output_path.is_file():
            try:
                output_path.unlink()
            except OSError:
                pass
        return window, False

    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.with_name(f"{output_path.stem}.crop_tmp{output_path.suffix}")
    if tmp_path.exists():
        try:
            tmp_path.unlink()
        except OSError:
            pass

    cropped = gdal.Translate(
        str(tmp_path),
        str(input_path),
        srcWin=[crop_x, crop_y, crop_w, crop_h],
        creationOptions=["COMPRESS=LZW", "TILED=YES", "BIGTIFF=YES"],
    )
    if cropped is None:
        raise RuntimeError(f"Failed to crop TIFF: {input_path} -> {output_path}")
    cropped = None

    gc.collect()
    for attempt in range(5):
        try:
            os.replace(tmp_path, output_path)
            break
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(1.0)
            gc.collect()
    return window, True


def crop_raster_in_place(
    path: str | Path,
    margins: Margins = (0, 0, 0, 0),
    src_win: Optional[CropWindow] = None,
) -> CropWindow:
    """Crop a raster in place (legacy). Prefer ``crop_raster_to`` to keep originals."""
    window, _applied = crop_raster_to(path, path, margins=margins, src_win=src_win)
    return window


def crop_rasters_aligned(
    primary_path: str | Path,
    secondary_paths: tuple[str | Path, ...] = (),
    margins: Margins = (0, 0, 0, 0),
) -> CropWindow:
    """In-place aligned crop (legacy). Prefer ``crop_rasters_to_aligned``."""
    crop_window = crop_raster_in_place(primary_path, margins=margins)
    for path in secondary_paths:
        path = Path(path)
        if path.is_file():
            crop_raster_in_place(path, margins=margins, src_win=crop_window)
    return crop_window


def crop_rasters_to_aligned(
    primary_src: str | Path,
    primary_dst: str | Path,
    secondary: tuple[tuple[str | Path, str | Path], ...] = (),
    margins: Margins = (0, 0, 0, 0),
) -> Tuple[CropWindow, bool]:
    """Crop primary/secondaries to separate outputs; sources stay untouched.

    If crop is skipped, no destination files are written.
    """
    crop_window, applied = crop_raster_to(primary_src, primary_dst, margins=margins)
    if not applied:
        # Also drop any stale secondary cropped outputs.
        for _src, dst in secondary:
            dst_path = Path(dst)
            if dst_path.is_file():
                try:
                    dst_path.unlink()
                except OSError:
                    pass
        return crop_window, False

    for src, dst in secondary:
        src_path = Path(src)
        if src_path.is_file():
            crop_raster_to(src_path, dst, margins=margins, src_win=crop_window)
    return crop_window, True


def fill_white_as_nodata(path: str | Path, block: int = 2048) -> int:
    """(Deprecated) 全图白色像素 -> 黑色 (0,0,0)，无 NoData 元数据。保留仅为兼容，新管线请用 fill_background_as_white。"""
    path = Path(path)
    ds = gdal.Open(str(path), gdal.GA_Update)
    if ds is None:
        raise RuntimeError(f"Cannot open TIFF for white fill: {path}")
    width, height, bands = ds.RasterXSize, ds.RasterYSize, ds.RasterCount
    if bands < 3:
        ds = None
        return 0

    filled = 0
    for y0 in range(0, height, block):
        ys = min(block, height - y0)
        for x0 in range(0, width, block):
            xs = min(block, width - x0)
            arr = ds.ReadAsArray(x0, y0, xs, ys)
            if arr is None:
                continue
            dmax = np.iinfo(arr.dtype).max if arr.dtype.kind in "ui" else 255
            white = (arr[0] == dmax) & (arr[1] == dmax) & (arr[2] == dmax)
            if bands >= 4:
                white |= arr[3] == 0
            if not np.any(white):
                continue
            filled += int(white.sum())
            for b in range(3):
                band = arr[b]
                band[white] = 0
                ds.GetRasterBand(b + 1).WriteArray(band, x0, y0)
    ds.FlushCache()
    ds = None
    return filled


def _border_connected_invalid(mask: np.ndarray) -> np.ndarray:
    """仅保留与图像边界相连的无效像素连通域（内容内部的洞/噪点不受影响）。"""
    n, labels = cv2.connectedComponents(mask, connectivity=8)
    if n <= 1:
        return np.zeros_like(mask)
    border = np.unique(np.concatenate(
        [labels[0, :], labels[-1, :], labels[:, 0], labels[:, -1]]
    ))
    border = border[border != 0]
    if border.size == 0:
        return np.zeros_like(mask)
    return np.isin(labels, border).astype(np.uint8)


def flatten_alpha(path: str | Path, block: int = 2048) -> int:
    """将 alpha 波段整体置为不透明（该数据类型的最大值），原位更新。

    返回被改写的像素数（0 表示无 alpha 波段或本就不透明，文件未改动）。

    背景：Metashape 导出的正射影像外围 alpha=0（透明，RGB 已被填白）。
    GDAL BuildOverviews 用 AVERAGE 等重采样建金字塔时会对透明区做
    alpha 预乘——金字塔里这些像素的 RGB 变成 (0,0,0)，任何忽略 alpha
    的查看器（ArcMap 概视图、缩略图等）都会看到四周黑边。白底交付物
    （fill_background_as_white 之后）必须同时把 alpha 置为不透明，
    才能保证基础影像与金字塔在所有软件中都显示白底。
    """
    path = Path(path)
    ds = gdal.Open(str(path), gdal.GA_Update)
    if ds is None:
        raise RuntimeError(f"Cannot open TIFF for alpha flatten: {path}")
    try:
        alpha_band = None
        for i in range(ds.RasterCount):
            band = ds.GetRasterBand(i + 1)
            if band.GetColorInterpretation() == gdal.GCI_AlphaBand:
                alpha_band = band
                break
        if alpha_band is None:
            return 0

        probe = alpha_band.ReadAsArray(0, 0, 1, 1)
        if probe is None:
            return 0
        dmax = int(np.iinfo(probe.dtype).max) if probe.dtype.kind in "ui" else 255

        width, height = ds.RasterXSize, ds.RasterYSize
        changed = 0
        for y0 in range(0, height, block):
            ys = min(block, height - y0)
            for x0 in range(0, width, block):
                xs = min(block, width - x0)
                tile = alpha_band.ReadAsArray(x0, y0, xs, ys)
                if tile is None:
                    continue
                if int(tile.min()) == dmax:
                    continue
                changed += int((tile != dmax).sum())
                alpha_band.WriteArray(np.full(tile.shape, dmax, dtype=tile.dtype), x0, y0)
        ds.FlushCache()
        return changed
    finally:
        ds = None


def fill_background_as_white(
    path: str | Path,
    block: int = 2048,
    coarse_max: int = 4096,
) -> int:
    """
    将“与图像边界相连的外围背景”填为白色 (255,255,255) 并平滑边界。

    外围背景 = 无效像素（全黑 0/0/0、纯白 255/255/255、alpha=0 或 NoData）中与图像边界
    8 邻接连通的部分。内容内部同色的洞、噪点不连通边界，保持原样。

    平滑策略（解决斜向测区的毛刺/锯齿）：
      1. 全分辨率无效掩膜 -> 面积平均下采样到 <= coarse_max（天然抗锯齿）；
      2. 仅保留边界连通背景；
      3. 形态学开运算去除伸入内容的背景毛刺，闭运算填掉背景中的小块内容孤岛；
      4. 再次仅保留边界连通部分，防止误填内容内部的孔洞；
      5. 双线性上采样得到连续填充强度 a∈[0,1]，按 out = rgb*(1-a) + 255*a 混合写出，
         内容边缘得到 1-2px 的抗锯齿过渡带。

    仅写前 3 个波段，第 4 波段（常 255）保持不变。返回填充像素数（a >= 0.5）。
    """
    path = Path(path)
    ds = gdal.Open(str(path), gdal.GA_Update)
    if ds is None:
        raise RuntimeError(f"Cannot open TIFF for background fill: {path}")
    width, height, bands = ds.RasterXSize, ds.RasterYSize, ds.RasterCount
    if bands < 3:
        ds = None
        return 0

    probe = ds.ReadAsArray(0, 0, 1, 1)
    if probe is None:
        ds = None
        raise RuntimeError(f"Cannot read pixel dtype for background fill: {path}")
    dtype = probe.dtype
    dmax = int(np.iinfo(dtype).max) if dtype.kind in "ui" else 255
    nodata = [ds.GetRasterBand(i + 1).GetNoDataValue() for i in range(3)]

    # ---- 全分辨率无效掩膜：全黑 | 纯白 | NoData | alpha=0 ----
    invalid = np.zeros((height, width), dtype=np.uint8)
    for y0 in range(0, height, block):
        ys = min(block, height - y0)
        for x0 in range(0, width, block):
            xs = min(block, width - x0)
            arr = ds.ReadAsArray(x0, y0, xs, ys)
            if arr is None:
                continue
            m = (arr[0] == 0) & (arr[1] == 0) & (arr[2] == 0)
            m |= (arr[0] == dmax) & (arr[1] == dmax) & (arr[2] == dmax)
            for b, nd in enumerate(nodata):
                if nd is not None:
                    m |= arr[b] == nd
            if bands >= 4:
                m |= arr[3] == 0
            invalid[y0:y0 + ys, x0:x0 + xs] = m
    if not invalid.any():
        ds = None
        return 0

    # ---- 粗化：面积平均下采样（边缘天然抗锯齿） ----
    scale = min(1.0, coarse_max / max(width, height))
    if scale < 1.0:
        frac = cv2.resize(
            invalid.astype(np.float32),
            (max(1, int(width * scale)), max(1, int(height * scale))),
            interpolation=cv2.INTER_AREA,
        )
        bg = (frac >= 0.5).astype(np.uint8)
    else:
        bg = invalid
    ch, cw = bg.shape

    bg = _border_connected_invalid(bg)
    if not bg.any():
        ds = None
        return 0

    # ---- 形态学平滑：开运算去毛刺，闭运算填孤岛，再过滤边界连通 ----
    k = max(3, (min(cw, ch) // 256) | 1)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
    bg = cv2.morphologyEx(bg, cv2.MORPH_OPEN, kernel)
    bg = cv2.morphologyEx(bg, cv2.MORPH_CLOSE, kernel)
    bg = _border_connected_invalid(bg)
    if not bg.any():
        ds = None
        return 0

    # ---- 去除背景中的小块内容孤岛（脱落的杂点碎片） ----
    # 主体测区面积远大于 a_min（a_min ≈ (16px@粗化)²，生产尺度约 <5m 见方），不会被误删；
    # 小块即使贴着图像边界（边缘杂点）也一并去除。
    a_min = max(25, (4 * k) ** 2)
    n_c, labels_c = cv2.connectedComponents((1 - bg).astype(np.uint8), connectivity=8)
    if n_c > 1:
        areas = np.bincount(labels_c.ravel(), minlength=n_c)
        small = [lbl for lbl in range(1, n_c) if areas[lbl] < a_min]
        if small:
            bg |= np.isin(labels_c, small).astype(np.uint8)

    # ---- 逐行块双线性上采样 + 抗锯齿混合写出（仅 RGB 三波段） ----
    bg_f = bg.astype(np.float32)
    filled = 0
    for y0 in range(0, height, block):
        ys = min(block, height - y0)
        cy0 = max(0, int(np.floor(y0 * scale)))
        cy1 = min(ch, int(np.ceil((y0 + ys) * scale)))
        if cy1 <= cy0:
            continue
        alpha = cv2.resize(bg_f[cy0:cy1, :], (width, ys), interpolation=cv2.INTER_LINEAR)
        if not (alpha > 0.002).any():
            continue
        filled += int((alpha >= 0.5).sum())
        for x0 in range(0, width, block):
            xs = min(block, width - x0)
            a = alpha[:, x0:x0 + xs]
            if not (a > 0.002).any():
                continue
            arr = ds.ReadAsArray(x0, y0, xs, ys)
            if arr is None:
                continue
            for b in range(3):
                out = arr[b].astype(np.float32) * (1.0 - a) + dmax * a
                ds.GetRasterBand(b + 1).WriteArray(np.rint(out).astype(arr.dtype), x0, y0)
    ds.FlushCache()
    ds = None
    return filled
