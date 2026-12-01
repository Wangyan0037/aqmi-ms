"""按研究区 shapefile 或参考栅格范围裁剪栅格(独立脚本, 只跑裁剪).

与 smart crop(点云置信度生长)和后处理留边裁切互补: 本脚本按用户提供的
边界裁剪, 边界完全由 shp 或参考 tif 决定。

用法::

    # 按研究区 shp 裁剪(默认多边形掩膜; --extent-only 只裁外接矩形)
    uv run python tests/run_shp_crop.py \
        --raster output/xxx/rgb.tif \
        --shp F:/bounds/study_area.shp \
        --output output/xxx/rgb_shpcrop.tif

    # 按另一个 tif 的范围裁剪(如把 ms.tif 裁到 rgb.tif 的范围)
    uv run python tests/run_shp_crop.py \
        --raster output/xxx/ms.tif \
        --like output/xxx/rgb.tif

说明:
- --shp 默认按多边形掩膜裁剪(多边形外像元置 nodata); --extent-only 只裁
  shp 外接矩形; --like 恒为范围裁剪(矩形)
- shp/参考tif 与栅格坐标系不同时自动重投影: 范围模式走四角包络变换;
  掩膜模式先重投影成临时 shapefile 再作 cutline
- shp 缺 .prj 时必须用 --shp-epsg 声明坐标系(否则报错), 例如 CGCS2000
  三度带 4546; 有 .prj 但与实际不符时也可用它覆盖
- 分辨率/坐标系/波段数保持源栅格不变, 输出 GTiff (TILED+LZW)
- --like 范围超出源栅格的部分输出为 nodata(会有提示), 不做缩放对齐
"""

import argparse
import sys
from pathlib import Path

# 脚本方式运行时 sys.path[0] 是 tests/, 需补仓库根才能 import aqmi.*
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from osgeo import gdal, ogr, osr

gdal.UseExceptions()

# GBK 控制台下避免个别字符崩溃
try:
    sys.stdout.reconfigure(errors="replace")
except Exception:
    pass


def open_cutline_layer(shp_path, layer_name=None):
    ds = ogr.Open(str(shp_path))
    if ds is None:
        raise RuntimeError(f"无法打开 shapefile: {shp_path}")
    if layer_name:
        layer = ds.GetLayerByName(layer_name)
        if layer is None:
            names = [ds.GetLayer(i).GetName() for i in range(ds.GetLayerCount())]
            raise RuntimeError(f"shp 中没有图层 {layer_name!r}; 现有: {names}")
    else:
        layer = ds.GetLayer(0)
    if not layer.GetFeatureCount():
        raise RuntimeError(f"shp 图层 {layer.GetName()!r} 没有要素")
    return ds, layer


def layer_envelope(layer):
    """图层所有要素的外接矩形 (minx, miny, maxx, maxy)。"""
    layer.ResetReading()
    minx = miny = float("inf")
    maxx = maxy = float("-inf")
    for feat in layer:
        env = feat.GetGeometryRef().GetEnvelope()
        minx, maxx = min(minx, env[0]), max(maxx, env[1])
        miny, maxy = min(miny, env[2]), max(maxy, env[3])
    return minx, miny, maxx, maxy


def raster_envelope(ds):
    """栅格外接矩形 (minx, miny, maxx, maxy)。"""
    gt = ds.GetGeoTransform()
    minx, maxy = gt[0], gt[3]
    maxx, miny = minx + ds.RasterXSize * gt[1], maxy + ds.RasterYSize * gt[5]
    return min(minx, maxx), min(miny, maxy), max(minx, maxx), max(miny, maxy)


def reproject_envelope(env, src_srs, dst_srs):
    """外接矩形四角变换到目标坐标系后再取包络(角点变换, 非边界采样)。"""
    # 统一传统 GIS 轴序(x, y), 避免 shapefile/EPSG 权威轴序差异导致 x/y 互换
    src_srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    dst_srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    ct = osr.CoordinateTransformation(src_srs, dst_srs)
    minx, miny, maxx, maxy = env
    xs, ys = [], []
    for x, y in ((minx, miny), (minx, maxy), (maxx, miny), (maxx, maxy)):
        px, py, _ = ct.TransformPoint(x, y)
        xs.append(px)
        ys.append(py)
    return min(xs), min(ys), max(xs), max(ys)


def srs_authority(srs):
    return srs.GetAuthorityCode(None) if srs else None


def _warp_crop(src, output_path, warp_kwargs, dst_nodata, build_pyramids):
    """共用 gdal.Warp 裁剪: 锁定源分辨率, 输出 TILED+LZW, 可选金字塔。"""
    out = gdal.Warp(
        str(output_path), src,
        dstNodata=float(dst_nodata),
        xRes=abs(src.GetGeoTransform()[1]),   # 锁定源分辨率
        yRes=abs(src.GetGeoTransform()[5]),
        multithread=True,
        creationOptions=["TILED=YES", "COMPRESS=LZW", "BIGTIFF=IF_SAFER"],
        **warp_kwargs,
    )
    if out is None:
        raise RuntimeError("gdal.Warp 裁剪失败")
    info = {
        "size": (out.RasterXSize, out.RasterYSize),
        "bands": out.RasterCount,
        "gt": out.GetGeoTransform(),
        "crs": osr.SpatialReference(wkt=out.GetProjection()).GetAuthorityCode(None),
        "nodata": out.GetRasterBand(1).GetNoDataValue(),
    }
    out.Close()

    if build_pyramids:
        try:
            # 仓库标准: 外置 .ovr 金字塔(带新鲜度检查), ArcMap 直读
            from aqmi.utils.raster_preview import build_raster_pyramids
            build_raster_pyramids(str(output_path))
        except Exception as e:  # 金字塔失败不影响成果
            print(f"[警告] 金字塔构建失败: {e}")

    return info


def _effective_nodata(src, nodata):
    src_nodata = src.GetRasterBand(1).GetNoDataValue()
    return nodata if nodata is not None else (src_nodata if src_nodata is not None else 0.0)


def _check_overlap(env, raster_env, what):
    """裁剪范围与源栅格完全不重叠时报明确错误(否则 GDAL 会给出
    'File too large regarding tile size' 之类的费解报错)。"""
    if (env[0] > raster_env[2] or env[2] < raster_env[0]
            or env[1] > raster_env[3] or env[3] < raster_env[1]):
        raise RuntimeError(
            f"{what}与源栅格范围完全不重叠: 裁剪 {env} vs 栅格 {raster_env}。"
            f"多半是 shp 坐标系不对(缺 .prj 或 .prj 有误), 用 --shp-epsg 声明")


def reproject_cutline_to_shp(shp_path, layer_name, src_srs, target_srs, tmp_dir):
    """把 shp 要素重投影到目标坐标系, 输出临时 shapefile 并返回路径。

    用于 --shp-epsg 声明坐标系(或 .prj 与栅格不一致)时的 cutline 模式:
    GDAL 的 cutline 自动重投影只认 .prj, 无 .prj 时会把 shp 坐标当成
    栅格坐标系使用, 米制坐标被当经纬度会裁出天文数字大的范围。
    src_srs 传入声明/--prj 解析出的坐标系(不能再从图层读, 缺 .prj 时为 None)。
    """
    ds, layer = open_cutline_layer(shp_path, layer_name)
    src_srs = src_srs.Clone()
    src_srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    target_srs = target_srs.Clone()
    target_srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    ct = osr.CoordinateTransformation(src_srs, target_srs)

    drv = ogr.GetDriverByName("ESRI Shapefile")
    out_ds = drv.CreateDataSource(str(tmp_dir))
    out_lyr = out_ds.CreateLayer("cutline", target_srs,
                                 layer.GetGeomType())
    for feat in layer:
        geom = feat.GetGeometryRef().Clone()
        geom.Transform(ct)
        out = ogr.Feature(out_lyr.GetLayerDefn())
        out.SetGeometry(geom)
        out_lyr.CreateFeature(out)
    out_ds.Close()
    ds.Close()
    return str(Path(tmp_dir) / "cutline.shp")


def crop_by_shp(raster_path, shp_path, output_path, layer_name=None,
                extent_only=False, nodata=None, build_pyramids=True,
                shp_epsg=None):
    src = gdal.Open(str(raster_path), gdal.GA_ReadOnly)
    if src is None:
        raise RuntimeError(f"无法打开栅格: {raster_path}")
    dst_nodata = _effective_nodata(src, nodata)

    shp_ds, layer = open_cutline_layer(shp_path, layer_name)
    shp_srs = layer.GetSpatialRef()
    if shp_epsg is not None:
        declared = osr.SpatialReference()
        declared.ImportFromEPSG(int(shp_epsg))
        shp_srs = declared
    raster_srs = osr.SpatialReference()
    raster_srs.ImportFromWkt(src.GetProjection())
    raster_env = raster_envelope(src)

    if shp_srs is None:
        shp_ds.Close()
        raise RuntimeError(
            "shp 没有坐标系信息(缺 .prj): 用 --shp-epsg 声明, "
            "例如 CGCS2000 三度带 --shp-epsg 4546")

    codes_differ = (srs_authority(shp_srs) != srs_authority(raster_srs))

    if extent_only:
        env = layer_envelope(layer)
        # 用权威 EPSG 码判等: IsSame() 会因 shapefile 轴序标注差异把
        # 同一坐标系判为不同, 再经变换把外接矩形 x/y 弄反
        if codes_differ:
            env = reproject_envelope(env, shp_srs, raster_srs)
        _check_overlap(env, raster_env, "shp 外接矩形")
        warp_kwargs = dict(outputBounds=tuple(env))
    else:
        # 掩膜模式也先校验重叠: 不重叠时 GDAL 的报错非常费解
        env = layer_envelope(layer)
        if codes_differ:
            env = reproject_envelope(env, shp_srs, raster_srs)
        _check_overlap(env, raster_env, "shp 范围")

        # cutline 模式: 坐标系一致时 GDAL 自动处理; 不一致(含 --shp-epsg
        # 声明)时先重投影成临时 shapefile 再作 cutline
        # (Python API 关键字是 cutlineDSName, CLI 的 -cutline 才叫 DSN)
        cutline_src = shp_path
        if codes_differ:
            import tempfile
            with tempfile.TemporaryDirectory() as td:
                cutline_src = reproject_cutline_to_shp(
                    shp_path, layer_name, shp_srs, raster_srs, td)
                cutline = {"cutlineDSName": str(cutline_src),
                           "cropToCutline": True}
                shp_ds.Close()
                info = _warp_crop(src, output_path, cutline,
                                  dst_nodata, build_pyramids)
                src.Close()
                return info
        cutline = {"cutlineDSName": str(cutline_src)}
        if layer_name and not codes_differ:
            cutline["cutlineLayer"] = layer_name
        warp_kwargs = dict(cropToCutline=True, **cutline)

    shp_ds.Close()
    info = _warp_crop(src, output_path, warp_kwargs, dst_nodata, build_pyramids)
    src.Close()
    return info


def crop_by_tif_extent(raster_path, ref_tif_path, output_path,
                       nodata=None, build_pyramids=True):
    """按参考栅格的范围裁剪(范围裁到源栅格坐标系; 超出部分输出 nodata)。"""
    src = gdal.Open(str(raster_path), gdal.GA_ReadOnly)
    if src is None:
        raise RuntimeError(f"无法打开栅格: {raster_path}")
    ref = gdal.Open(str(ref_tif_path), gdal.GA_ReadOnly)
    if ref is None:
        raise RuntimeError(f"无法打开参考栅格: {ref_tif_path}")

    dst_nodata = _effective_nodata(src, nodata)
    raster_srs = osr.SpatialReference()
    raster_srs.ImportFromWkt(src.GetProjection())
    ref_srs = osr.SpatialReference()
    ref_srs.ImportFromWkt(ref.GetProjection())

    bounds = raster_envelope(ref)
    if srs_authority(ref_srs) != srs_authority(raster_srs):
        bounds = reproject_envelope(bounds, ref_srs, raster_srs)

    # 范围超出源栅格: 保留参考范围(补 nodata), 但要提示
    src_env = raster_envelope(src)
    if (bounds[0] < src_env[0] or bounds[1] < src_env[1]
            or bounds[2] > src_env[2] or bounds[3] > src_env[3]):
        print("[提示] 参考范围超出源栅格, 超出部分将填充 nodata")

    ref.Close()
    info = _warp_crop(src, output_path, dict(outputBounds=tuple(bounds)),
                      dst_nodata, build_pyramids)
    src.Close()
    return info


def main():
    ap = argparse.ArgumentParser(
        description="按研究区 shapefile 或参考栅格范围裁剪(只跑裁剪)")
    ap.add_argument("--raster", required=True, help="输入栅格 TIFF")
    src_group = ap.add_mutually_exclusive_group(required=True)
    src_group.add_argument("--shp", help="研究区边界 shapefile")
    ap.add_argument("--shp-epsg", type=int, default=None,
                    help="声明 shp 的坐标系(缺 .prj 或 .prj 有误时用), "
                         "如 CGCS2000 三度带 4546、WGS84 经纬度 4326")
    src_group.add_argument("--like", help="参考栅格 TIFF: 裁到它的范围")
    ap.add_argument("--output", "-o", default=None,
                    help="输出 TIFF; 缺省 <栅格名>_shpcrop.tif / _tifcrop.tif")
    ap.add_argument("--layer", default=None, help="shp 图层名; 缺省第 0 层")
    ap.add_argument("--extent-only", action="store_true",
                    help="只裁 shp 外接矩形, 不按多边形掩膜")
    ap.add_argument("--nodata", type=float, default=None,
                    help="掩膜/范围外像元值; 缺省沿用源栅格 nodata(无则 0)")
    ap.add_argument("--build-pyramids", action=argparse.BooleanOptionalAction,
                    default=True, help="为输出构建金字塔 (.ovr)")
    args = ap.parse_args()

    raster = Path(args.raster)
    if not raster.is_file():
        sys.exit(f"[错误] 栅格不存在: {raster}")

    suffix = "_tifcrop" if args.like else "_shpcrop"
    output = Path(args.output) if args.output else raster.with_name(
        f"{raster.stem}{suffix}{raster.suffix or '.tif'}")
    if output.resolve() == raster.resolve():
        sys.exit("[错误] 输出路径不能与输入相同")
    output.parent.mkdir(parents=True, exist_ok=True)

    print(f"输入栅格: {raster}")
    if args.like:
        ref = Path(args.like)
        if not ref.is_file():
            sys.exit(f"[错误] 参考栅格不存在: {ref}")
        print(f"参考范围: {ref}")
        info = crop_by_tif_extent(raster, ref, output,
                                  nodata=args.nodata,
                                  build_pyramids=args.build_pyramids)
    else:
        shp = Path(args.shp)
        if not shp.is_file():
            sys.exit(f"[错误] shapefile 不存在: {shp}")
        print(f"研究区 shp: {shp}" + (f" (图层 {args.layer})" if args.layer else ""))
        print(f"裁剪方式: {'外接矩形' if args.extent_only else '多边形掩膜'}")
        info = crop_by_shp(raster, shp, output, layer_name=args.layer,
                           extent_only=args.extent_only, nodata=args.nodata,
                           build_pyramids=args.build_pyramids,
                           shp_epsg=args.shp_epsg)

    w, h = info["size"]
    gt = info["gt"]
    print(f"[OK] 裁剪完成: {output}")
    print(f"  尺寸: {w} x {h} px | 波段: {info['bands']} | EPSG:{info['crs']}")
    print(f"  分辨率: {abs(gt[1]):.6g} x {abs(gt[5]):.6g} | nodata: {info['nodata']}")


if __name__ == "__main__":
    main()
