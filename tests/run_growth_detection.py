"""长势检测: 植被指数分区统计 -> 地块长势等级 -> 写回地块 Shapefile。

流程(与项目既有约定一致):
  1. 植被指数栅格: 传入 4 波段多光谱正射时先计算指数(NDVI 走
     aqmi_ms.utils.gdal.compute_ndvi_raster, NDRE/GNDVI/OSAVI 复用
     run_vegetation_indices); 传入单波段指数栅格(如 DJI_20260906_ndvi.tif)则直接用。
     Float32, nodata=-9999, 任一波段量化归零视为无效(与 NDVI 约定一致)。
  2. 分区统计: 地块 shp 重投影到影像坐标系后逐地块开窗栅格化,
     统计指数均值(MEAN)、有效像元数(PIX_N)、有效像元占比(PIX_RATE)。
  3. 长势等级: 默认按全部地块均值的分位数分级(同景相对比较), 默认 5 级=
     差/较差/中等/较好/好; --mode fixed 时用 --thresholds 绝对阈值。
     等级数值越大长势越好, GRADE=0 表示无有效数据。
  4. 结果另存 <地块名>_growth.shp(不覆盖原始 shp, 保留原字段), 并输出同
     名长势等级栅格 <地块名>_growth.tif: Byte 单值 1..classes(差->好),
     无数据像元 = 0(声明为 NoData)。不写色表和类别名等文本元数据(中文
     会被 ArcGIS 按本地编码误读成乱码), 唯一值符号化显示 1..classes,
     颜色自行选择; 范围取地块外扩 16 像元, 附外置金字塔。

Usage:
    python run_growth_detection.py <ms_or_index.tif> <parcels.shp>
        [--index NDVI|NDRE|GNDVI|OSAVI] [--classes 5|3]
        [--mode quantile|fixed] [--thresholds 0.4 0.55] [--out xxx_growth.shp]

Examples:
    python run_growth_detection.py G:/无人机数据20260909/DJI_20260906_MS.tif \\
        G:/无人机数据20260909/DJI_20260906_land/DJI_20260906_model1.shp
"""

import argparse
import math
import os
import sys

import numpy as np

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
for _p in (REPO_ROOT, TESTS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

DEFAULT_NODATA = -9999.0
# 像元覆盖率低于该值的地块视为无有效数据(地块大部分落在影像外)
MIN_COVERAGE = 0.3

_GRADE_LABELS = {
    3: ["差", "中等", "好"],
    5: ["差", "较差", "中等", "较好", "好"],
}
# 值越高长势越好的指数
_HIGHER_IS_BETTER = {
    "NDVI": True,
    "NDRE": True,
    "GNDVI": True,
    "OSAVI": True,
}


def resolve_index_raster(input_path, index_name):
    """返回 (指数栅格路径, 是否新建)。输入为多光谱正射时先计算指数。"""
    from osgeo import gdal

    gdal.UseExceptions()
    src = gdal.Open(input_path, gdal.GA_ReadOnly)
    if src is None:
        raise RuntimeError(f"无法打开栅格: {input_path}")
    band_count = src.RasterCount
    src = None

    if band_count == 1:
        return input_path, False

    output_dir = os.path.dirname(input_path)
    base = os.path.splitext(os.path.basename(input_path))[0]
    if index_name == "NDVI":
        from aqmi_ms.utils.gdal import compute_ndvi_raster, default_ndvi_output_path

        out_path = default_ndvi_output_path(input_path)
        if os.path.exists(out_path):
            print(f"NDVI 已存在，直接复用: {out_path}")
            return out_path, False
        compute_ndvi_raster(input_path, out_path)
        return out_path, True

    # NDRE / GNDVI / OSAVI: 复用 tests/run_vegetation_indices.py
    import run_vegetation_indices as rvi

    if index_name not in rvi.INDEX_FORMULAS:
        raise RuntimeError(
            f"未知指数: {index_name}; known={list(rvi.INDEX_FORMULAS)}"
        )
    out_path = os.path.join(output_dir, f"{base}_{rvi.INDEX_FORMULAS[index_name][0]}.tif")
    if os.path.exists(out_path):
        print(f"{index_name} 已存在，直接复用: {out_path}")
        return out_path, False
    src = gdal.Open(input_path, gdal.GA_ReadOnly)
    band_idx = {
        key: rvi._band_index_by_description(src, (key.lower(),))
        for key in rvi.INDEX_BANDS[index_name]
    }
    suffix, formula = rvi.INDEX_FORMULAS[index_name]
    rvi.compute_index(src, out_path, formula, index_name, band_idx)
    src = None
    from aqmi_ms.utils.gdal import mask_border_zeros_as_nodata

    mask_border_zeros_as_nodata(out_path, nodata_value=DEFAULT_NODATA)
    return out_path, True


def zonal_stats(index_path, gdf):
    """逐地块开窗栅格化, 统计 [均值, 有效像元数, 覆盖率]。

    返回的数组与 gdf 行序一一对应; 坐标系不一致时仅在内部重投影到
    影像坐标系, 不修改传入的 gdf(输出 shp 保持原坐标系)。
    """
    from osgeo import gdal, ogr, osr

    gdal.UseExceptions()
    ds = gdal.Open(index_path, gdal.GA_ReadOnly)
    band = ds.GetRasterBand(1)
    nodata = band.GetNoDataValue()
    gt = ds.GetGeoTransform()
    width, height = ds.RasterXSize, ds.RasterYSize
    srs = osr.SpatialReference()
    srs.ImportFromWkt(ds.GetProjection())
    authority = srs.GetAuthorityCode(None) if srs.IsProjected() or srs.IsGeographic() else None
    raster_crs = f"EPSG:{authority}" if authority else srs.ExportToWkt()

    if gdf.crs is not None and raster_crs and str(gdf.crs).upper() != str(raster_crs).upper():
        print(f"地块坐标系 {gdf.crs} 与影像 {raster_crs} 不一致，内部重投影...")
        gdf = gdf.to_crs(raster_crs)

    means = np.full(len(gdf), np.nan)
    pix_n = np.zeros(len(gdf), dtype=np.int64)
    pix_rate = np.full(len(gdf), np.nan)

    mem_driver = gdal.GetDriverByName("MEM")
    ogr_ds = ogr.GetDriverByName("Memory").CreateDataSource("zonal")
    layer = ogr_ds.CreateLayer("poly", srs=srs, geom_type=ogr.wkbUnknown)

    for i, geom in enumerate(gdf.geometry):
        minx, miny, maxx, maxy = geom.bounds
        col0 = max(0, int(math.floor((minx - gt[0]) / gt[1])))
        col1 = min(width, int(math.ceil((maxx - gt[0]) / gt[1])))
        row0 = max(0, int(math.floor((gt[3] - maxy) / -gt[5])))
        row1 = min(height, int(math.ceil((gt[3] - miny) / -gt[5])))
        win_w, win_h = col1 - col0, row1 - row0
        if win_w <= 0 or win_h <= 0:
            print(f"警告: 地块 {i + 1} 在影像范围外，跳过")
            continue

        target = mem_driver.Create("", win_w, win_h, 1, gdal.GDT_Byte)
        target.SetGeoTransform((
            gt[0] + col0 * gt[1], gt[1], 0.0,
            gt[3] + row0 * gt[5], 0.0, gt[5],
        ))
        feat = ogr.Feature(layer.GetLayerDefn())
        feat.SetGeometry(ogr.CreateGeometryFromWkb(geom.wkb))
        layer.CreateFeature(feat)
        gdal.RasterizeLayer(target, [1], layer, burn_values=[1])
        mask = target.GetRasterBand(1).ReadAsArray().astype(bool)
        target = None
        layer.DeleteFeature(feat.GetFID())

        values = ds.GetRasterBand(1).ReadAsArray(col0, row0, win_w, win_h).astype(np.float32)
        valid = mask & np.isfinite(values)
        if nodata is not None:
            valid &= values != float(nodata)
        # 项目约定: 精确 0 为白底/量化归零残留, 不参与统计
        valid &= values != 0

        parcel_pixels = int(mask.sum())
        valid_count = int(valid.sum())
        pix_n[i] = valid_count
        if parcel_pixels > 0:
            pix_rate[i] = valid_count / parcel_pixels
        if valid_count > 0:
            means[i] = float(values[valid].mean())
        if (i + 1) % 20 == 0 or i + 1 == len(gdf):
            print(f"  分区统计 {i + 1}/{len(gdf)}")

    return means, pix_n, pix_rate


def classify_levels(means, index_name, classes, mode, thresholds):
    """返回 (分级阈值数组, 等级数组)。等级 1..classes, 数值越大长势越好。"""
    valid = means[np.isfinite(means)]
    if mode == "quantile":
        qs = [100.0 * k / classes for k in range(1, classes)]
        th = np.percentile(valid, qs)
    else:
        if len(thresholds) != classes - 1:
            raise RuntimeError(
                f"{classes} 级需要 {classes - 1} 个阈值，收到 {len(thresholds)}: {thresholds}"
            )
        th = np.array(sorted(float(t) for t in thresholds), dtype=np.float64)
        if np.any(np.diff(th) <= 0):
            raise RuntimeError(f"阈值必须严格递增: {th}")
        if valid.size and (valid.min() < th[0] or valid.max() > th[-1]):
            print(f"警告: 存在阈值范围外的均值 [{valid.min():.4f}, {valid.max():.4f}]，"
                  "将被归入最低/最高等级")

    grades = np.zeros(len(means), dtype=np.int64)
    finite = np.isfinite(means)
    grades[finite] = np.searchsorted(th, means[finite], side="right") + 1
    if not _HIGHER_IS_BETTER[index_name]:
        positive = grades > 0
        grades[positive] = classes + 1 - grades[positive]
    return th, grades


def grade_labels(classes):
    if classes in _GRADE_LABELS:
        return _GRADE_LABELS[classes]
    raise RuntimeError(f"仅支持 3 或 5 级: {classes}")


def write_grade_raster(index_path, gdf, classes, out_tif, margin_px=16):
    """把地块长势等级栅格化到指数栅格网格, 输出 Byte 单波段 GeoTIFF。

    像元值 = 地块等级(1..classes); 无数据像元 = 0(声明为 NoData),
    包括: 地块外区域、指数无效像元对应区域、GRADE=0 的地块。
    不写内置色表, 交由 ArcGIS 唯一值符号化自行配色。
    范围取地块包络外扩 margin_px 像元。
    """
    from osgeo import gdal, ogr, osr

    gdal.UseExceptions()
    ds = gdal.Open(index_path, gdal.GA_ReadOnly)
    gt = ds.GetGeoTransform()
    proj = ds.GetProjection()
    width, height = ds.RasterXSize, ds.RasterYSize
    srs = osr.SpatialReference()
    srs.ImportFromWkt(proj)
    authority = srs.GetAuthorityCode(None) if srs.IsProjected() or srs.IsGeographic() else None
    raster_crs = f"EPSG:{authority}" if authority else srs.ExportToWkt()

    if gdf.crs is not None and raster_crs and str(gdf.crs).upper() != str(raster_crs).upper():
        gdf = gdf.to_crs(raster_crs)

    minx, miny, maxx, maxy = gdf.total_bounds
    col0 = max(0, int(math.floor((minx - gt[0]) / gt[1])) - margin_px)
    col1 = min(width, int(math.ceil((maxx - gt[0]) / gt[1])) + margin_px)
    row0 = max(0, int(math.floor((gt[3] - maxy) / -gt[5])) - margin_px)
    row1 = min(height, int(math.ceil((gt[3] - miny) / -gt[5])) + margin_px)
    win_w, win_h = col1 - col0, row1 - row0
    if win_w <= 0 or win_h <= 0:
        raise RuntimeError("地块范围与影像不相交，无法输出等级栅格")

    # GTiff Create 覆盖已有文件时会连 .ovr 一起删, 被占用时报错晦涩, 先自行清理
    ovr_path = out_tif + ".ovr"
    if os.path.exists(ovr_path):
        try:
            os.remove(ovr_path)
        except OSError as e:
            raise RuntimeError(
                f"无法删除旧金字塔 {ovr_path}，文件可能正被 ArcGIS 打开，"
                f"请先在 ArcGIS 中移除该图层后重试"
            ) from e

    dst = gdal.GetDriverByName("GTiff").Create(
        out_tif, win_w, win_h, 1, gdal.GDT_Byte,
        options=["TILED=YES", "COMPRESS=LZW", "SPARSE_OK=TRUE", "BIGTIFF=IF_SAFER"],
    )
    dst.SetGeoTransform((gt[0] + col0 * gt[1], gt[1], 0.0,
                         gt[3] + row0 * gt[5], 0.0, gt[5]))
    dst.SetProjection(proj)
    band = dst.GetRasterBand(1)
    band.SetNoDataValue(0)
    band.Fill(0)

    # 全部地块一次性写入内存图层, 用等级字段属性烧入
    ogr_ds = ogr.GetDriverByName("Memory").CreateDataSource("grade")
    layer = ogr_ds.CreateLayer("grade", srs=srs, geom_type=ogr.wkbUnknown)
    layer.CreateField(ogr.FieldDefn("grade", ogr.OFTInteger))
    for geom, grade in zip(gdf.geometry, gdf["GRADE"]):
        feat = ogr.Feature(layer.GetLayerDefn())
        feat.SetGeometry(ogr.CreateGeometryFromWkb(geom.wkb))
        feat.SetField("grade", int(grade))
        layer.CreateFeature(feat)
    gdal.RasterizeLayer(dst, [1], layer, options=["ATTRIBUTE=grade"])
    layer = None
    ogr_ds = None

    # 不写色表/类别名: 中文类别名会被 ArcGIS 按本地编码误读成乱码,
    # 只保留数值 0(nodata)/1..classes, 颜色与标注由用户在唯一值符号化中自行处理
    band.FlushCache()
    dst.FlushCache()
    dst = None
    ds = None
    print(f"长势等级栅格已生成: {out_tif} (值 1..{classes}, nodata=0)")


def print_summary(gdf, labels, th, mu_field="mu"):
    print(f"\n分级阈值: {[round(float(t), 4) for t in th]}")
    print(f"{'等级':<6}{'地块数':>6}{'面积(亩)':>12}{'平均指数':>10}")
    for grade in range(len(labels), 0, -1):
        sub = gdf[gdf["GRADE"] == grade]
        if sub.empty:
            continue
        area = f"{sub[mu_field].sum():.1f}" if mu_field in sub.columns else "-"
        print(f"{labels[grade - 1]:<6}{len(sub):>8}{area:>12}"
              f"{sub['MEAN'].mean():>10.4f}")
    nodata = gdf[gdf["GRADE"] == 0]
    if not nodata.empty:
        print(f"{'无数据':<6}{len(nodata):>8}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="地块长势检测: 植被指数分区统计 + 长势等级写回 shp")
    parser.add_argument("raster", help="多光谱正射或单波段植被指数栅格 (.tif)")
    parser.add_argument("parcels", help="地块 shapefile (.shp)")
    parser.add_argument("--index", default="NDVI",
                        choices=["NDVI", "NDRE", "GNDVI", "OSAVI"],
                        help="长势评价植被指数 (默认 NDVI)")
    parser.add_argument("--classes", type=int, default=5, choices=[3, 5],
                        help="长势等级数 (默认 5 级: 差/较差/中等/较好/好)")
    parser.add_argument("--mode", default="quantile", choices=["quantile", "fixed"],
                        help="quantile=按分位数相对分级(默认), fixed=按绝对阈值")
    parser.add_argument("--thresholds", type=float, nargs="*", default=None,
                        help="fixed 模式下的 classes-1 个递增阈值")
    parser.add_argument("--out", default=None, help="输出 shp 路径 (默认 <地块名>_growth.shp)")
    args = parser.parse_args(argv)

    index_name = args.index.upper()
    input_path = os.path.abspath(args.raster)
    parcels_path = os.path.abspath(args.parcels)
    if not os.path.exists(parcels_path):
        raise FileNotFoundError(parcels_path)

    import geopandas as gpd

    # 1. 植被指数栅格
    index_path, _ = resolve_index_raster(input_path, index_name)
    print(f"评价指数: {index_name} -> {index_path}")

    # 2. 分区统计
    gdf = gpd.read_file(parcels_path)
    print(f"地块: {len(gdf)} 个, 坐标系 {gdf.crs}")
    means, pix_n, pix_rate = zonal_stats(index_path, gdf)

    # 覆盖率过低的地块不参与分级(边界地块/影像外)
    low_cov = np.isfinite(pix_rate) & (pix_rate < MIN_COVERAGE)
    if low_cov.any():
        print(f"警告: {int(low_cov.sum())} 个地块有效像元覆盖率 < {MIN_COVERAGE:.0%}，"
              "均值仅供参考")

    # 3. 长势分级
    th, grades = classify_levels(means, index_name, args.classes, args.mode, args.thresholds)
    labels = grade_labels(args.classes)

    # 4. 写回 shp(另存, 保留原字段)
    gdf["MEAN"] = np.round(np.where(np.isfinite(means), means, DEFAULT_NODATA), 4)
    gdf["PIX_N"] = pix_n.astype(np.int64)
    gdf["PIX_RATE"] = np.round(np.where(np.isfinite(pix_rate), pix_rate, DEFAULT_NODATA), 4)
    gdf["GRADE"] = grades
    gdf["LEVEL"] = [
        labels[g - 1] if g > 0 else "无数据" for g in grades
    ]

    out_shp = args.out or os.path.splitext(parcels_path)[0] + "_growth.shp"
    out_shp = os.path.abspath(out_shp)
    if os.path.dirname(out_shp):
        os.makedirs(os.path.dirname(out_shp), exist_ok=True)
    gdf.to_file(out_shp, driver="ESRI Shapefile", encoding="utf-8")
    print(f"\n长势结果已写入: {out_shp}")
    print(f"新增字段: MEAN({index_name}均值) PIX_N(有效像元) PIX_RATE(覆盖率) GRADE(等级) LEVEL(等级名)")

    # 5. 等级栅格(Byte, 1..classes, nodata=0, 无色表) + 外置金字塔 + 汇总
    out_tif = os.path.splitext(out_shp)[0] + ".tif"
    write_grade_raster(index_path, gdf, args.classes, out_tif)
    try:
        from aqmi.utils.raster_preview import build_raster_pyramids

        build_raster_pyramids(out_tif)
    except Exception as e:
        print(f"警告: 等级栅格金字塔构建失败 {out_tif}: {e}")
    print_summary(gdf, labels, th)
    return 0


if __name__ == "__main__":
    sys.exit(main())
