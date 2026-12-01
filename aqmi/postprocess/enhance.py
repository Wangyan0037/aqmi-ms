from __future__ import annotations

from typing import Optional, Tuple
import os

import cv2
import numpy as np

from aqmi.log import get_logger
from aqmi.utils.gdal_raster import (
    GDT_BYTE,
    GDT_UINT16,
    copy_dataset_georeference,
    create_geotiff,
    get_band_data_type,
    get_band_nodata,
    get_dataset_shape,
    get_raster_band,
    iter_row_blocks,
    open_raster,
    read_band_array,
    write_band_array,
)

logger = get_logger(__name__)

def _read_reference_stats(reference_path: str) -> Tuple[np.ndarray, np.ndarray]:
    """读取参考影像（匀色参考片）的 R/G/B 均值与标准差（仅有效 >0 像素）。"""
    if not os.path.exists(reference_path):
        raise FileNotFoundError(f"参考影像不存在: {reference_path}")
    from osgeo import gdal as _gdal
    ds = _gdal.Open(reference_path)
    if ds is None:
        raise RuntimeError(f"无法打开参考影像: {reference_path}")
    n_bands = min(3, ds.RasterCount)
    w, h = ds.RasterXSize, ds.RasterYSize
    rgb = np.stack([ds.GetRasterBand(b + 1).ReadAsArray() for b in range(n_bands)], axis=-1)
    ds = None
    scale = min(1.0, 2000.0 / max(w, h))
    if scale < 1.0:
        nw, nh = max(1, int(w * scale)), max(1, int(h * scale))
        rgb = cv2.resize(rgb, (nw, nh), interpolation=cv2.INTER_AREA)
    rgb = rgb.astype(np.float64)
    mu = np.zeros(3, dtype=np.float64)
    sig = np.zeros(3, dtype=np.float64)
    for c in range(n_bands):
        vals = rgb[:, :, c][rgb[:, :, c] > 0]
        if vals.size:
            mu[c] = float(vals.mean())
            if vals.size > 1:
                sig[c] = float(vals.std())
    return mu, sig

def enhance_orthomosaic(input_tif_path: str, output_tif_path: str,
                         block_size: int = 2048,
                         crop_inset: int = 2,
                         crop_nodata_border: bool = True,
                         wb_gain: tuple = (1.0, 1.0, 1.0),
                         auto_wb: bool = False,
                         reference_path: Optional[str] = None,
                         reference_strength: Optional[float] = None,
                         reference_gain_min: Optional[float] = None,
                         reference_gain_max: Optional[float] = None,
                         reference_offset_limit: Optional[float] = None,
                         exposure: float = 0.0,
                         brightness: float = 0.0,
                         contrast: float = 1.0,
                         green: float = 0.0,
                         magenta: float = 0.0,
                         target_percentile: Optional[float] = None,
                         dodge_strength: Optional[float] = None,
                         dodge_gain_min: Optional[float] = None,
                         dodge_gain_max: Optional[float] = None,
                         green_threshold: Optional[float] = None,
                         green_compress: Optional[float] = None,
                         chroma_reduction: Optional[float] = None,
                         color_gain: Optional[tuple] = None,
                         saturation: Optional[float] = None) -> bool:
    """
    Illumination/color enhancement based on low-frequency background correction.

    For RGB rasters, the algorithm estimates a smooth luminance background with
    Gaussian blur, derives a bounded multiplicative dodge gain from a target
    luminance percentile, then applies mild highlight-green compression,
    chroma reduction, RGB gain, and optional weak reference color matching.

    Non-RGB rasters are copied without enhancement.
    """
    dataset = None
    out_ds = None
    try:
        dataset = open_raster(input_tif_path)
        width, height, bands = get_dataset_shape(dataset)
        data_type = get_band_data_type(dataset)

        logger.info(
            "Start illumination/color enhancement (low-frequency dodging): %s -> %s, size=%dx%d, bands=%d, dtype=%s",
            input_tif_path, output_tif_path, width, height, bands, data_type,
        )

        is_color = bands >= 3
        has_reference = bool(reference_path)
        if reference_strength is None:
            reference_strength = 0.16 if has_reference else 0.3
        if reference_gain_min is None:
            reference_gain_min = 0.97 if has_reference else 0.92
        if reference_gain_max is None:
            reference_gain_max = 1.035 if has_reference else 1.08
        if reference_offset_limit is None:
            reference_offset_limit = 3.0 if has_reference else 8.0
        if target_percentile is None:
            target_percentile = 60.0
        if dodge_strength is None:
            dodge_strength = 0.18
        if dodge_gain_min is None:
            dodge_gain_min = 0.97 if has_reference else 0.96
        if dodge_gain_max is None:
            dodge_gain_max = 1.035 if has_reference else 1.045
        if green_threshold is None:
            green_threshold = 122.0
        if green_compress is None:
            green_compress = 0.65 if has_reference else 0.70
        if chroma_reduction is None:
            chroma_reduction = 0.16 if has_reference else 0.10
        if color_gain is None:
            color_gain = (1.020, 1.025, 0.985) if has_reference else (1.020, 1.045, 0.985)
        if saturation is None:
            saturation = 1.1
        # 饱和度因子：1.0 中性，>1 加浓（不设上限），<1 整体去艳，下限 0
        sat_boost = float(np.clip(saturation, 0.0, None))
        Y_W = np.array([0.299, 0.587, 0.114], dtype=np.float64)  # BT.601 亮度权重

        # 局部统计窗口半径（积分图 box 滤波，O(1)，大窗口也快）
        r = int(round(np.clip(min(width, height) / 80.0, 8.0, 512.0)))
        halo = min(r, block_size)

        # 各波段 NoData
        band_nodata = [get_band_nodata(get_raster_band(dataset, b)) for b in range(1, bands + 1)]

        # ---- 第一遍：全局统计 + 有效像素外接矩形 + RGB 协方差 ----
        band_count = np.zeros(bands, dtype=np.float64)
        band_sum = np.zeros(bands, dtype=np.float64)
        band_sumsq = np.zeros(bands, dtype=np.float64)
        cov_sum = np.zeros((3, 3), dtype=np.float64)  # 存 R_b*R_c 之和（仅 RGB）
        cov_count = 0.0

        valid_x1, valid_x2 = width, 0
        valid_y1, valid_y2 = height, 0
        has_valid = False

        for y, ysize in iter_row_blocks(height, block_size):
            for x in range(0, width, block_size):
                xsize = min(block_size, width - x)
                arr = dataset.ReadAsArray(x, y, xsize, ysize)
                if arr is None:
                    continue
                if bands == 1:
                    arr = arr[None, ...]

                # RGB 公共有效掩膜：三通道均 >0、非 NoData、排除纯白背景（填白后的外围白边）
                if is_color:
                    dmax = np.iinfo(arr.dtype).max if arr.dtype.kind in "ui" else 255
                    m = (arr[0] > 0) & (arr[1] > 0) & (arr[2] > 0)
                    m &= ~((arr[0] == dmax) & (arr[1] == dmax) & (arr[2] == dmax))
                    for b in range(3):
                        nd = band_nodata[b]
                        if nd is not None:
                            m &= (arr[b] != nd)
                else:
                    nd = band_nodata[0]
                    dmax = np.iinfo(arr.dtype).max if arr.dtype.kind in "ui" else 255
                    m = (arr[0] != nd) & (arr[0] > 0) if nd is not None else (arr[0] > 0)
                    m &= (arr[0] != dmax)

                # 逐波段均值/标准差（RGB 三波段用公共掩膜，额外波段各用自身掩膜）
                for b in range(bands):
                    mb = m if (is_color and b < 3) else None
                    if mb is None:
                        d = arr[b]
                        nd = band_nodata[b]
                        mb = (d != nd) & (d > 0) if nd is not None else (d > 0)
                    if not np.any(mb):
                        continue
                    vals = arr[b][mb].astype(np.float64)
                    band_count[b] += vals.size
                    band_sum[b] += float(vals.sum())
                    band_sumsq[b] += float((vals * vals).sum())

                # 有效外接矩形 + RGB 协方差（用上面的公共有效掩膜）
                if not np.any(m):
                    continue
                has_valid = True
                rows_any = np.any(m, axis=1)
                cols_any = np.any(m, axis=0)
                if np.any(rows_any):
                    idx = np.where(rows_any)[0]
                    valid_y1 = min(valid_y1, y + int(idx[0]))
                    valid_y2 = max(valid_y2, y + int(idx[-1]) + 1)
                if np.any(cols_any):
                    idx = np.where(cols_any)[0]
                    valid_x1 = min(valid_x1, x + int(idx[0]))
                    valid_x2 = max(valid_x2, x + int(idx[-1]) + 1)

                if is_color:
                    rv = arr[0][m].astype(np.float64)
                    gv = arr[1][m].astype(np.float64)
                    bv = arr[2][m].astype(np.float64)
                    cov_count += float(rv.size)
                    cov_sum[0, 0] += float((rv * rv).sum())
                    cov_sum[0, 1] += float((rv * gv).sum())
                    cov_sum[0, 2] += float((rv * bv).sum())
                    cov_sum[1, 1] += float((gv * gv).sum())
                    cov_sum[1, 2] += float((gv * bv).sum())
                    cov_sum[2, 2] += float((bv * bv).sum())

        if not has_valid:
            from osgeo import gdal as _gdal
            _gdal.Translate(output_tif_path, input_tif_path,
                            creationOptions=['COMPRESS=LZW', 'TILED=YES', 'BIGTIFF=YES'])
            logger.info("无有效像素，原样复制: %s", output_tif_path)
            return True

        # 全局均值/标准差
        mu = band_sum / band_count
        var = band_sumsq / band_count - mu * mu
        sigma_global = np.sqrt(np.maximum(var, 0.0))

        # 白平衡 / 参考影像匹配：逐通道仿射 out = src * gain + offset
        gain = np.ones(bands, dtype=np.float64)
        offset = np.zeros(bands, dtype=np.float64)
        if is_color:
            wbg = np.array(wb_gain, dtype=np.float64)
            if reference_path:
                ref_mu, ref_sig = _read_reference_stats(reference_path)
                logger.info("参考影像匹配: 参考均值=%s 参考标准差=%s",
                            np.round(ref_mu, 3), np.round(ref_sig, 3))
                ref_strength = float(np.clip(reference_strength, 0.0, 1.0))
                for b in range(3):
                    raw_g = float(ref_sig[b] / sigma_global[b]) if sigma_global[b] > 1e-6 else 1.0
                    raw_off = float(ref_mu[b]) - float(mu[b]) * raw_g
                    safe_g = float(np.clip(raw_g, reference_gain_min, reference_gain_max))
                    safe_off = float(np.clip(raw_off, -reference_offset_limit, reference_offset_limit))
                    gain[b] = (1.0 + ref_strength * (safe_g - 1.0)) * float(wbg[b])
                    offset[b] = ref_strength * safe_off
                logger.info(
                    "Reference match protected strength=%.2f gain_range=[%.3f, %.3f] offset_limit=%.1f final_gain=%s final_offset=%s",
                    ref_strength, reference_gain_min, reference_gain_max, reference_offset_limit,
                    np.round(gain[:3], 4), np.round(offset[:3], 3),
                )
            else:
                gray = float((mu[0] + mu[1] + mu[2]) / 3.0)
                for b in range(3):
                    if mu[b] > 0:
                        gain[b] = ((gray / mu[b]) if auto_wb else 1.0) * float(wbg[b])

            # 白平衡/匹配后的 Y 目标均值/标准差（用 RGB 协方差精确计算）
            cov_sum[1, 0] = cov_sum[0, 1]
            cov_sum[2, 0] = cov_sum[0, 2]
            cov_sum[2, 1] = cov_sum[1, 2]
            cov = cov_sum / cov_count - np.outer(mu[:3], mu[:3])
            cov_wb = cov * np.outer(gain[:3], gain[:3])
            yvar = float(Y_W @ (cov_wb @ Y_W))
            m_f = float(Y_W @ (gain[:3] * mu[:3] + offset[:3]))
            s_f = float(np.sqrt(max(yvar, 0.0)))
        else:
            m_f = float(mu[0])
            s_f = float(sigma_global[0])

        logger.info(
            "全局统计 均值=%s 标准差=%s 白平衡增益=%s 目标亮度 mean/std=%.2f/%.2f",
            np.round(mu, 3), np.round(sigma_global, 3), np.round(gain, 4), m_f, s_f,
        )

        # ---- Block low-frequency dodging illumination/color correction ----
        out_ds = create_geotiff(
            output_tif_path, width, height, bands, data_type,
            options=['COMPRESS=LZW', 'TILED=YES', 'BIGTIFF=YES'],
        )
        copy_dataset_georeference(dataset, out_ds)

        dtype_min, dtype_max = 0, 0
        if data_type == GDT_BYTE:
            dtype_min, dtype_max = 0, 255
        elif data_type == GDT_UINT16:
            dtype_min, dtype_max = 0, 65535

        dodge_bg_small = None
        dodge_target_y = None
        dodge_scale = 1.0
        if is_color:
            preview_max = 1600.0
            dodge_scale = min(1.0, preview_max / max(width, height))
            pw = max(1, int(width * dodge_scale))
            ph = max(1, int(height * dodge_scale))
            preview = dataset.ReadAsArray(0, 0, width, height, buf_xsize=pw, buf_ysize=ph)
            preview_rgb = np.stack([preview[0], preview[1], preview[2]], axis=-1).astype(np.float32)
            preview_mask = (preview_rgb[:, :, 0] > 0) & (preview_rgb[:, :, 1] > 0) & (preview_rgb[:, :, 2] > 0)
            pm_max = np.iinfo(preview.dtype).max if preview.dtype.kind in "ui" else 255
            preview_mask &= ~((preview_rgb[:, :, 0] == pm_max) & (preview_rgb[:, :, 1] == pm_max)
                              & (preview_rgb[:, :, 2] == pm_max))
            preview_y = (preview_rgb @ Y_W.astype(np.float32)).astype(np.float32)
            preview_mask_f = preview_mask.astype(np.float32)
            kh = max(151, int(round(min(pw, ph) / 4.0)) | 1)
            smooth_y = cv2.GaussianBlur(preview_y * preview_mask_f, (kh, kh), 0, borderType=cv2.BORDER_REPLICATE)
            smooth_w = cv2.GaussianBlur(preview_mask_f, (kh, kh), 0, borderType=cv2.BORDER_REPLICATE)
            dodge_bg_small = smooth_y / np.maximum(smooth_w, 1e-6)
            dodge_bg_small = np.clip(dodge_bg_small, 45.0, 210.0).astype(np.float32)
            dodge_target_y = float(np.percentile(preview_y[preview_mask], target_percentile)) if np.any(preview_mask) else m_f
            logger.info("Low-frequency dodge target_y=%.2f preview=%dx%d", dodge_target_y, pw, ph)

        eps = 1e-6
        if is_color:
            YW32 = Y_W.astype(np.float32)
            g32 = gain[:3].astype(np.float32)
            o32 = offset[:3].astype(np.float32)
            for y, ysize in iter_row_blocks(height, block_size):
                for x in range(0, width, block_size):
                    xsize = min(block_size, width - x)
                    sx = max(0, x - halo)
                    sy = max(0, y - halo)
                    ex = min(width, x + xsize + halo)
                    ey = min(height, y + ysize + halo)
                    tw, th = ex - sx, ey - sy
                    arr = dataset.ReadAsArray(sx, sy, tw, th)
                    if arr is None:
                        continue
                    ox, oy = x - sx, y - sy

                    # 额外波段（如 alpha）原样写出
                    for b in range(3, bands):
                        write_band_array(get_raster_band(out_ds, b + 1),
                                         arr[b][oy:oy + ysize, ox:ox + xsize], x, y)

                    rgb = np.stack([arr[0], arr[1], arr[2]], axis=-1).astype(np.float32)
                    inner_orig = rgb[oy:oy + ysize, ox:ox + xsize]
                    mask = (rgb[:, :, 0] > 0) & (rgb[:, :, 1] > 0) & (rgb[:, :, 2] > 0)
                    dmax = np.iinfo(arr.dtype).max if arr.dtype.kind in "ui" else 255
                    mask &= ~((arr[0] == dmax) & (arr[1] == dmax) & (arr[2] == dmax))
                    for b in range(3):
                        nd = band_nodata[b]
                        if nd is not None:
                            mask &= (rgb[:, :, b] != nd)
                    inner_mask = mask[oy:oy + ysize, ox:ox + xsize]
                    if not np.any(inner_mask):
                        for b in range(3):
                            write_band_array(get_raster_band(out_ds, b + 1),
                                             inner_orig[:, :, b].astype(arr.dtype), x, y)
                        continue

                    # 白平衡/参考匹配（仅有效像素；NoData/0 保持原值）
                    rgb_wb = rgb * g32[None, None, :] + o32[None, None, :]
                    rgb_wb = np.where(mask[..., None], rgb_wb, rgb)

                    if dodge_bg_small is not None and dodge_target_y is not None:
                        sx0 = int(round(x * dodge_scale))
                        sy0 = int(round(y * dodge_scale))
                        sx1 = int(round((x + xsize) * dodge_scale))
                        sy1 = int(round((y + ysize) * dodge_scale))
                        bg_crop = dodge_bg_small[sy0:max(sy0 + 1, sy1), sx0:max(sx0 + 1, sx1)]
                        bg = cv2.resize(bg_crop, (xsize, ysize), interpolation=cv2.INTER_LINEAR)
                        raw_gain = dodge_target_y / np.maximum(bg, eps)
                        dodge_gain = np.clip(1.0 + dodge_strength * (raw_gain - 1.0), dodge_gain_min, dodge_gain_max)
                        rgb_out = rgb_wb[oy:oy + ysize, ox:ox + xsize] * dodge_gain[..., None]

                        y_out = (rgb_out @ YW32).astype(np.float32)
                        y_target = np.where(y_out > green_threshold, green_threshold + (y_out - green_threshold) * green_compress, y_out)
                        toned = rgb_out * (y_target / np.maximum(y_out, eps))[..., None]
                        y_toned = (toned @ YW32).astype(np.float32)
                        max_ch = np.maximum(np.maximum(toned[:, :, 0], toned[:, :, 1]), toned[:, :, 2])
                        min_ch = np.minimum(np.minimum(toned[:, :, 0], toned[:, :, 1]), toned[:, :, 2])
                        sat = (max_ch - min_ch) / np.maximum(max_ch, eps)
                        chroma_weight = np.clip((sat - 0.18) / 0.45, 0.0, 1.0)
                        chroma_keep = 1.0 - chroma_reduction * chroma_weight
                        rgb_out = y_toned[..., None] + (toned - y_toned[..., None]) * chroma_keep[..., None]
                        if sat_boost != 1.0:
                            y_sat = (rgb_out @ YW32).astype(np.float32)
                            if sat_boost > 1.0:
                                # 越艳的像素提得越少（复用去艳步的饱和度权重），但始终 >=1，防 8-bit 色带
                                k_pix = 1.0 + (sat_boost - 1.0) * (1.0 - 0.5 * chroma_weight)
                            else:
                                k_pix = sat_boost
                            rgb_out = y_sat[..., None] + (rgb_out - y_sat[..., None]) * k_pix[..., None]
                        rgb_out = rgb_out * np.array(color_gain, dtype=np.float32)[None, None, :]
                    else:
                        rgb_out = rgb_wb[oy:oy + ysize, ox:ox + xsize]

                    if exposure != 0.0 or brightness != 0.0 or contrast != 1.0 or green != 0.0 or magenta != 0.0:
                        _ev = 2.0 ** exposure
                        _mid = dtype_max / 2.0
                        _off = _mid * (1.0 - contrast) + brightness
                        rgb_out[:, :, 0] = rgb_out[:, :, 0] * (_ev * contrast * (1.0 + magenta)) + _off
                        rgb_out[:, :, 1] = rgb_out[:, :, 1] * (_ev * contrast * (1.0 + green)) + _off
                        rgb_out[:, :, 2] = rgb_out[:, :, 2] * (_ev * contrast * (1.0 + magenta)) + _off

                    if data_type in (GDT_BYTE, GDT_UINT16):
                        rgb_out = np.clip(rgb_out, dtype_min, dtype_max)

                    for b in range(3):
                        res = np.where(inner_mask, rgb_out[:, :, b], inner_orig[:, :, b])
                        write_band_array(get_raster_band(out_ds, b + 1),
                                         res.astype(arr.dtype), x, y)
        else:
            # Grayscale/non-RGB rasters are not enhanced by the RGB dodging algorithm.
            for b in range(bands):
                src_band = get_raster_band(dataset, b + 1)
                out_band = get_raster_band(out_ds, b + 1)
                nd = band_nodata[b]
                for y, ysize in iter_row_blocks(height, block_size):
                    for x in range(0, width, block_size):
                        xsize = min(block_size, width - x)
                        tile = read_band_array(src_band, x, y, xsize, ysize)
                        if tile is None:
                            continue
                        write_band_array(out_band, tile, x, y)
                if nd is not None:
                    out_band.SetNoDataValue(float(nd))

        for b in range(bands):
            nd = band_nodata[b]
            if nd is not None:
                get_raster_band(out_ds, b + 1).SetNoDataValue(float(nd))

        out_ds.FlushCache()
        out_ds = None
        dataset = None

        # ---- 裁剪 NoData 黑边（保留原逻辑）----
        # crop_nodata_border=False 时跳过: 填白背景(白色)会被有效掩膜当作 NoData 边缘,
        # 不规则测区需要保持原始画幅, 由调用方关闭此裁剪
        if has_valid and crop_nodata_border:
            margin = max(0, int(crop_inset))
            crop_x = max(0, valid_x1 - margin)
            crop_y = max(0, valid_y1 - margin)
            crop_w = min(width - crop_x, valid_x2 - valid_x1 + 2 * margin)
            crop_h = min(height - crop_y, valid_y2 - valid_y1 + 2 * margin)

            if crop_w > 0 and crop_h > 0 and (crop_w < width or crop_h < height):
                logger.info(
                    "裁剪 NoData 区域: (%d,%d) → %dx%d (原始 %dx%d)",
                    crop_x, crop_y, crop_w, crop_h, width, height,
                )
                cropped_path = output_tif_path + ".crop.tif"
                try:
                    from osgeo import gdal as _gdal
                    crop_ds = _gdal.Translate(
                        cropped_path,
                        output_tif_path,
                        srcWin=[crop_x, crop_y, crop_w, crop_h],
                        creationOptions=['COMPRESS=LZW', 'TILED=YES', 'BIGTIFF=YES'],
                    )
                    crop_ds = None

                    os.remove(output_tif_path)
                    os.rename(cropped_path, output_tif_path)
                    logger.info("NoData 裁剪完成: %s", output_tif_path)
                except Exception as crop_err:
                    logger.warning("裁剪 NoData 失败（保留原始输出）: %s", crop_err)
                    if os.path.exists(cropped_path):
                        try:
                            os.remove(cropped_path)
                        except Exception:
                            pass
            else:
                logger.info("无需裁剪（已无 NoData 区域或已经是最小矩形）")
        elif has_valid:
            logger.info("已跳过 NoData 边缘裁剪 (crop_nodata_border=False)")

        logger.info("匀光匀色完成: %s", output_tif_path)
        return True
    except Exception as e:
        logger.exception("匀光失败: %s", e)
        if out_ds is not None:
            try:
                out_ds = None
            except Exception:
                pass
        if output_tif_path and os.path.exists(output_tif_path):
            try:
                os.remove(output_tif_path)
                logger.info("已删除残缺增强输出: %s", output_tif_path)
            except Exception as rm_err:
                logger.warning("无法删除残缺增强输出 %s: %s", output_tif_path, rm_err)
        return False
