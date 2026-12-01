"""GIS-friendly deliverable helpers: pyramid building and index colorbar previews.

大尺寸 GeoTIFF（十几 GB）在没有金字塔时 ArcMap 打开要花十几分钟。
本模块为最终产物构建外置金字塔（.ovr），让 ArcMap/ArcGIS Pro 全分辨率
浏览同样流畅；另提供植被指数的 colorbar PNG 渲染。
"""

from pathlib import Path

import numpy as np
from osgeo import gdal

# 金字塔最少保留的顶层尺寸，继续缩放意义不大
_MIN_TOP_LEVEL_SIZE = 512


def _decimation_factor(width, height, max_dimension):
    largest = max(width, height)
    if largest <= max_dimension:
        return 1
    return -(-largest // max_dimension)  # 向上取整


# 植被指数显示配置: 大疆农业风格色带(RdYlGn), 固定范围+超界截断, 保证跨架次可比
_INDEX_DISPLAY = {
    "ndvi": dict(vmin=0.0, vmax=1.0, step=0.2, label="NDVI", cmap="RdYlGn"),
    "ndre": dict(vmin=0.0, vmax=1.0, step=0.2, label="NDRE", cmap="RdYlGn"),
    "ci_rededge": dict(vmin=0.0, vmax=2.0, step=0.5, label="CIrededge", cmap="RdYlGn"),
}


def render_index_preview(raster_path, out_png=None, max_dim=4096):
    """单波段植被指数 -> 带 colorbar 的 PNG 预览图.

    色带为农业交付惯例的 绿-黄-红 渐变(深绿=长势好, 深红=长势差),
    上下限固定并截断(如 CIrededge 存在极大比值离群值, 自动拉伸不可用);
    NoData 与白底填充残留的精确 0 值显示为白色, 不参与统计。
    """
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.ticker import FixedLocator, FuncFormatter

    raster_path = Path(raster_path)
    key = next((k for k in _INDEX_DISPLAY if raster_path.stem.endswith(k)), None)
    if key is None:
        raise ValueError(f"未知的指数显示配置: {raster_path.stem}，"
                         f"支持: {sorted(_INDEX_DISPLAY)}")
    out_png = Path(out_png) if out_png else raster_path.with_suffix(".colorbar.png")
    cfg = _INDEX_DISPLAY[key]

    dataset = gdal.Open(str(raster_path), gdal.GA_ReadOnly)
    if dataset is None:
        print(f"警告: 无法打开栅格，跳过指数预览图: {raster_path}")
        return None
    try:
        band = dataset.GetRasterBand(1)
        nodata = band.GetNoDataValue()
        factor = _decimation_factor(dataset.RasterXSize, dataset.RasterYSize, max_dim)
        arr = band.ReadAsArray(
            0, 0, dataset.RasterXSize, dataset.RasterYSize,
            buf_xsize=dataset.RasterXSize // factor,
            buf_ysize=dataset.RasterYSize // factor,
        ).astype(np.float32)
    finally:
        dataset = None

    valid = np.isfinite(arr) & (arr != nodata) & (arr != 0)
    v = arr[valid]
    stats_txt = (f"valid mean={v.mean():.3f}  min={v.min():.3f}  max={v.max():.3f}"
                 if v.size else "no valid pixels")

    disp = np.where(valid, arr, np.nan)
    height, width = disp.shape
    fig, ax = plt.subplots(figsize=(11, 11 * height / width), dpi=150)
    im = ax.imshow(disp, cmap=cfg.get("cmap", "RdYlGn"),
                   vmin=cfg["vmin"], vmax=cfg["vmax"])
    ax.set_title(f"{raster_path.stem}   {stats_txt}", fontsize=11, loc="left")
    ax.axis("off")

    cbar = fig.colorbar(im, ax=ax, fraction=0.035, pad=0.02)
    cbar.ax.yaxis.set_major_locator(FixedLocator(
        np.arange(cfg["vmin"], cfg["vmax"] + cfg["step"] / 2, cfg["step"])))
    cbar.ax.yaxis.set_major_formatter(FuncFormatter(lambda x, pos: f"{x:g}"))
    cbar.ax.tick_params(labelsize=10)
    cbar.ax.set_title(cfg["label"], fontweight="bold", fontsize=12, pad=12)
    cbar.outline.set_linewidth(0.8)

    fig.savefig(out_png, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    print(f"指数预览图已生成: {out_png} ({out_png.stat().st_size / 1024:.0f} KB)")
    return out_png


def build_raster_pyramids(raster_path, resampling="AVERAGE"):
    """构建外置金字塔 (.ovr)，大幅加快 ArcMap 全分辨率打开速度.

    Args:
        raster_path: GeoTIFF 路径
        resampling: 重采样方法，默认 AVERAGE

    Returns:
        bool: 是否构建成功（已存在或无需金字塔时也返回 True）
    """
    raster_path = Path(raster_path)
    ovr_path = raster_path.with_name(raster_path.name + ".ovr")
    if ovr_path.is_file():
        # 基础影像在金字塔生成之后又被更新过（如重跑填白/增强、alpha 置不透明），
        # 旧金字塔内容已失真，必须重建
        if ovr_path.stat().st_mtime >= raster_path.stat().st_mtime:
            print(f"金字塔已存在，跳过: {ovr_path}")
            return True
        print(f"金字塔已过期（基础影像更新过），重建: {ovr_path}")
        try:
            ovr_path.unlink()
        except OSError as e:
            print(f"警告: 无法删除过期金字塔 {ovr_path}: {e}")
            return False

    dataset = gdal.Open(str(raster_path), gdal.GA_ReadOnly)
    if dataset is None:
        print(f"警告: 无法打开栅格，跳过金字塔: {raster_path}")
        return False

    try:
        width, height = dataset.RasterXSize, dataset.RasterYSize
        levels = []
        level = 2
        while max(width, height) // level > _MIN_TOP_LEVEL_SIZE and len(levels) < 8:
            levels.append(level)
            level *= 2
        if not levels:
            print(f"栅格较小，无需金字塔: {raster_path}")
            return True

        gdal.SetConfigOption("COMPRESS_OVERVIEW", "LZW")
        print(f"构建金字塔 ({raster_path.name}, 级别 {levels}) ...")
        dataset.BuildOverviews(resampling, levels)
        print(f"金字塔已生成: {ovr_path} "
              f"({ovr_path.stat().st_size / (1024 ** 3):.2f} GB)")
        return True
    except Exception as e:
        print(f"警告: 金字塔构建失败 {raster_path}: {e}")
        return False
    finally:
        dataset = None

