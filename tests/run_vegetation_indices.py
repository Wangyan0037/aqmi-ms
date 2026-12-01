"""Compute vegetation-index rasters from a 4-band multispectral orthomosaic.

NDVI   = (NIR - Red) / (NIR + Red)
NDRE   = (NIR - RE) / (NIR + RE)
GNDVI  = (NIR - Green) / (NIR + Green)
OSAVI  = (NIR - Red) / (NIR + Red + 0.16)
NDWI   = (Green - NIR) / (Green + NIR)

Band lookup follows resolve_multispectral_band_indices() conventions
(Green / Red / RedEdge / NIR by description). Output follows the project
NDVI convention: Float32 GeoTIFF, nodata = -9999, any input band == 0 is
treated as invalid. The white background fill (constant 65535 in every
band) makes the ratio indices evaluate to exactly 0.0 there; exact-zero
results are masked as nodata at compute time, so both border background
and interior holes come out NoData-free-of-black. External pyramids
(.ovr, LZW, AVERAGE) are built via aqmi.utils.raster_preview.

Usage:
    python run_vegetation_indices.py <ms.tif> [output_dir] [index ...]
    index: NDVI | NDRE | GNDVI | OSAVI | NDWI (default: all)
"""

import os
import sys

DEFAULT_NODATA = -9999.0
BLOCK_ROWS = 512


def _band_index_by_description(dataset, names):
    for i in range(1, dataset.RasterCount + 1):
        desc = (dataset.GetRasterBand(i).GetDescription() or "").strip().lower()
        if desc in names:
            return i
    raise RuntimeError(
        f"Band {names[0]} not found; descriptions="
        f"{[dataset.GetRasterBand(i).GetDescription() for i in range(1, dataset.RasterCount + 1)]}"
    )


def compute_index(src, out_path, formula, description, band_idx, nodata_value=DEFAULT_NODATA):
    """formula: callable(**bands) -> float32 ndarray (mask via NaN)."""
    import numpy as np
    from osgeo import gdal

    width, height = src.RasterXSize, src.RasterYSize
    bands = {key: src.GetRasterBand(idx) for key, idx in band_idx.items()}
    src_nodata = {key: b.GetNoDataValue() for key, b in bands.items()}

    driver = gdal.GetDriverByName("GTiff")
    dst = driver.Create(
        out_path,
        width,
        height,
        1,
        gdal.GDT_Float32,
        # PREDICTOR=3 是浮点专用预测器, 比值类平滑数据压缩率远高于裸 LZW
        options=["TILED=YES", "COMPRESS=DEFLATE", "PREDICTOR=3", "BIGTIFF=IF_SAFER"],
    )
    if dst is None:
        raise RuntimeError(f"Unable to create raster: {out_path}")
    dst.SetGeoTransform(src.GetGeoTransform())
    dst.SetProjection(src.GetProjection())
    out_band = dst.GetRasterBand(1)
    out_band.SetNoDataValue(float(nodata_value))
    out_band.SetDescription(description)

    stats = {"min": float("inf"), "max": float("-inf"), "valid": 0}
    for yoff in range(0, height, BLOCK_ROWS):
        rows = min(BLOCK_ROWS, height - yoff)
        data = {
            key: b.ReadAsArray(0, yoff, width, rows).astype(np.float32, copy=False)
            for key, b in bands.items()
        }

        valid = np.ones((rows, width), dtype=bool)
        for key, arr in data.items():
            valid &= np.isfinite(arr)
            if src_nodata[key] is not None:
                valid &= arr != float(src_nodata[key])
            # 任一波段量化归零时比值无意义(与 NDVI 约定一致)
            valid &= arr != 0

        with np.errstate(divide="ignore", invalid="ignore"):
            values = formula(**data)
        valid &= np.isfinite(values)
        # 白底填充(全波段65535)处参与波段相等，比值恒为精确 0.0；真实地物浮点
        # 比值几乎不可能恰为 0，统一置 NoData，边缘与内部空洞都不会留黑边/黑斑
        valid &= values != 0

        out = np.full((rows, width), float(nodata_value), dtype=np.float32)
        if valid.any():
            out[valid] = values[valid]
            stats["min"] = min(stats["min"], float(values[valid].min()))
            stats["max"] = max(stats["max"], float(values[valid].max()))
            stats["valid"] += int(valid.sum())
        out_band.WriteArray(out, 0, yoff)

    out_band.FlushCache()
    dst.FlushCache()
    dst = None
    print(
        f"{description} -> {out_path}\n"
        f"  valid={stats['valid']}/{width * height}  "
        f"range=[{stats['min']:.4f}, {stats['max']:.4f}]"
    )
    return out_path


def ndvi(Red, NIR):
    return (NIR - Red) / (NIR + Red)


def ndre(RedEdge, NIR):
    return (NIR - RedEdge) / (NIR + RedEdge)


def gndvi(Green, NIR):
    return (NIR - Green) / (NIR + Green)


def osavi(Red, NIR):
    return (NIR - Red) / (NIR + Red + 0.16)


def ndwi(Green, NIR):
    return (Green - NIR) / (Green + NIR)


# 供 main 与其他脚本(run_growth_detection 等)复用的公式表
# 键统一大写: 调用方对用户输入做 .upper() 后查表
INDEX_FORMULAS = {
    "NDVI": ("ndvi", ndvi),
    "NDRE": ("ndre", ndre),
    "GNDVI": ("gndvi", gndvi),
    "OSAVI": ("osavi", osavi),
    "NDWI": ("ndwi", ndwi),
}

# 每个指数实际参与计算的波段; compute_index 对列出的波段统一做
# nodata/量化归零掩膜, 公式形参与此处的键一一对应
INDEX_BANDS = {
    "NDVI": ("Red", "NIR"),
    "NDRE": ("RedEdge", "NIR"),
    "GNDVI": ("Green", "NIR"),
    "OSAVI": ("Red", "NIR"),
    "NDWI": ("Green", "NIR"),
}


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 2
    input_path = os.path.abspath(argv[1])
    rest = argv[2:]
    known_names = tuple(INDEX_FORMULAS)
    index_args = [a for a in rest if a.upper() in known_names]
    dir_args = [a for a in rest if a.upper() not in known_names]
    output_dir = os.path.abspath(dir_args[0]) if dir_args else os.path.dirname(input_path)
    os.makedirs(output_dir, exist_ok=True)

    os.environ.pop("GDAL_DRIVER_PATH", None)
    from osgeo import gdal

    gdal.UseExceptions()
    src = gdal.Open(input_path, gdal.GA_ReadOnly)
    if src is None:
        raise RuntimeError(f"Unable to open raster: {input_path}")

    base = os.path.splitext(os.path.basename(input_path))[0]

    indices = INDEX_FORMULAS
    requested = [name.upper() for name in index_args] or list(indices)
    unknown = [name for name in requested if name not in indices]
    if unknown:
        raise RuntimeError(f"Unknown index: {unknown}; known={list(indices)}")

    needed_bands = [
        key for key in ("Green", "Red", "RedEdge", "NIR")
        if any(key in INDEX_BANDS[name] for name in requested)
    ]
    band_idx = {
        key: _band_index_by_description(src, (key.lower(),))
        for key in needed_bands
    }
    print(f"bands: {band_idx}")

    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from aqmi.utils.raster_preview import build_raster_pyramids

    for name in requested:
        suffix, formula = indices[name]
        index_band_idx = {key: band_idx[key] for key in INDEX_BANDS[name]}
        out_path = compute_index(
            src,
            os.path.join(output_dir, f"{base}_{suffix}.tif"),
            formula,
            name,
            index_band_idx,
        )
        build_raster_pyramids(out_path)
    src = None
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
