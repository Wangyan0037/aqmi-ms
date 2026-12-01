"""栅格重采样(独立脚本): 重采样到指定分辨率, 可选赋/换投影.

后处理工具, 与裁剪(run_shp_crop)/匀光(run_enhance)并列。典型用途:
原生 2.4cm 的正射降到 10cm 交付; 无投影的影像补坐标系并投影到分带。

用法::

    # 降到 10cm (米/像素)
    uv run python tests/run_resample.py -r 0.1 --raster output/xxx/rgb.tif

    # 无投影输入: 用户指定投影, 自动按中心经度算带号
    uv run python tests/run_resample.py -r 0.1 --epsg cgcs2000 --raster no_crs.tif
    uv run python tests/run_resample.py -r 0.1 --epsg wgs84     --raster no_crs.tif

    # 只换投影不重采样
    uv run python tests/run_resample.py --epsg 4546 --raster output/xxx/rgb.tif

说明:
- --epsg 语义与管线一致: cgcs2000=自动选 CGCS2000 三度带(EPSG 4534-4554),
  wgs84/wgs1984/utm=自动选 WGS84 UTM 带, 数字=显式 EPSG; 'auto' 不存在
- 输入没有投影时: 坐标按 CGCS2000 经纬度(EPSG:4490)理解(会做量级校验)
  并补赋坐标系;
  再按 --epsg 投影。已有投影的输入直接重投影到 --epsg
- -r 缺省保持源分辨率; 默认单位米(经纬度坐标系栅格自动按中心纬度换算)
- 降采样建议 average(默认, 像元聚合抗混叠)或 cubic; 近邻会丢细节出锯齿
- 波段数/nodata 保持不变, 输出 GTiff (TILED+LZW)
"""

import argparse
import math
import sys
from pathlib import Path

# 脚本方式运行时 sys.path[0] 是 tests/, 需补仓库根才能 import aqmi.*
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from osgeo import gdal, osr

gdal.UseExceptions()

try:
    sys.stdout.reconfigure(errors="replace")
except Exception:
    pass

RESAMPLE_ALGS = ["near", "bilinear", "cubic", "cubicspline", "lanczos",
                 "average", "mode", "sum", "rms"]

# CGCS2000 3 度带: EPSG 4534-4554 对应中央经线 75-135E
CGCS2000_3DEG_EPSG_START = 4534
CGCS2000_3DEG_CM_MIN = 75
CGCS2000_3DEG_CM_MAX = 135


def select_cgcs2000_3deg_epsg(lon):
    cm = int(math.floor(lon / 3.0 + 0.5) * 3)
    cm = max(CGCS2000_3DEG_CM_MIN, min(CGCS2000_3DEG_CM_MAX, cm))
    return CGCS2000_3DEG_EPSG_START + (cm - CGCS2000_3DEG_CM_MIN) // 3, cm


def select_wgs84_utm_epsg(lon, lat):
    zone = int(math.floor((lon + 180) / 6) + 1)
    return (32600 if lat >= 0 else 32700) + zone, zone


def resolve_target_epsg(epsg_arg, center_lon, center_lat):
    """与管线 export_orthomosaic.resolve_export_projection 同语义(本脚本自包含)。"""
    low = str(epsg_arg).strip().lower()
    if low == "cgcs2000":
        epsg, cm = select_cgcs2000_3deg_epsg(center_lon)
        return epsg, f"CGCS2000 三度带(中央经线 {cm}°E, EPSG:{epsg}, 测区中心 {center_lon:.4f}°E)"
    if low in ("wgs84", "wgs1984", "utm"):
        epsg, zone = select_wgs84_utm_epsg(center_lon, center_lat)
        return epsg, f"WGS84 UTM {zone}{'N' if center_lat >= 0 else 'S'}(EPSG:{epsg}, 测区中心 {center_lon:.4f}°E)"
    if low == "auto":
        raise SystemExit("[错误] --epsg auto 已移除: 用 cgcs2000(自动选三度带)或 wgs84(自动选 UTM 带)")
    if low.isdigit():
        return int(low), f"显式 EPSG:{low}"
    raise SystemExit(f"[错误] 无法识别的 --epsg 值: {epsg_arg!r}"
                     "(支持 cgcs2000 / wgs84 / wgs1984 / utm / 数字)")


def raster_center_lonlat_wgs84(ds, assumed_geographic=False):
    """栅格中心的 WGS84 经纬度(用于自动算带号)。"""
    gt = ds.GetGeoTransform()
    cx = gt[0] + ds.RasterXSize * gt[1] / 2
    cy = gt[3] + ds.RasterYSize * gt[5] / 2
    wkt = ds.GetProjection()
    if not wkt and assumed_geographic:
        return cx, cy, True
    srs = osr.SpatialReference(wkt=wkt)
    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    wgs = osr.SpatialReference()
    wgs.ImportFromEPSG(4326)
    wgs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)  # 保证返回 (lon, lat)
    lon, lat, _ = osr.CoordinateTransformation(srs, wgs).TransformPoint(cx, cy)
    return lon, lat, False


def looks_like_degrees(ds):
    """无投影栅格的坐标量级是否像经纬度(中国范围放宽到全球合法域)。"""
    gt = ds.GetGeoTransform()
    minx = gt[0]
    maxx = gt[0] + ds.RasterXSize * gt[1]
    maxy = gt[3]
    miny = gt[3] + ds.RasterYSize * gt[5]
    return (-180 <= minx < maxx <= 180) and (-90 <= miny < maxy <= 90) \
        and abs(gt[1]) < 1 and abs(gt[5]) < 1


def resolution_in_crs_units(ds, resolution_metres, unit, target_srs_wkt):
    """把米制分辨率换算成输出 CRS 单位(投影直接用米, 经纬度按中心纬度换算)。"""
    if unit == "deg":
        return resolution_metres, resolution_metres  # 调用方已声明单位是度
    srs = osr.SpatialReference(wkt=target_srs_wkt) if target_srs_wkt else \
        osr.SpatialReference(wkt=ds.GetProjection())
    if not srs.IsGeographic():
        return resolution_metres, resolution_metres
    lon, lat, _ = raster_center_lonlat_wgs84(ds, assumed_geographic=not ds.GetProjection())
    m_per_deg_lat = 111132.0
    m_per_deg_lon = 111320.0 * math.cos(math.radians(lat))
    return resolution_metres / m_per_deg_lon, resolution_metres / m_per_deg_lat


def resample_raster(raster_path, output_path, resolution=None, unit="m",
                    resample_alg="average", epsg=None, build_pyramids=True):
    src = gdal.Open(str(raster_path), gdal.GA_ReadOnly)
    if src is None:
        raise RuntimeError(f"无法打开栅格: {raster_path}")

    src_wkt = src.GetProjection()
    has_crs = bool(src_wkt)
    notes = []

    # 源 CRS: 无投影时按 CGCS2000 经纬度理解并补赋
    src_srs_override = None
    if not has_crs:
        if not looks_like_degrees(src):
            src.Close()
            raise SystemExit(
                "[错误] 输入没有投影且坐标不像经纬度(无法自动定位):\n"
                "       请先给影像配准/赋坐标系, 或确认坐标确实是 CGCS2000 经纬度度数")
        src_srs_override = "EPSG:4490"
        notes.append("输入无投影: 坐标按 CGCS2000 经纬度理解并补赋 EPSG:4490")

    # 目标 CRS
    dst_srs = None
    if epsg is not None:
        lon, lat, _ = raster_center_lonlat_wgs84(src, assumed_geographic=not has_crs)
        target_epsg, desc = resolve_target_epsg(epsg, lon, lat)
        dst_srs = f"EPSG:{target_epsg}"
        notes.append(f"投影: {desc}")

    src_nodata = src.GetRasterBand(1).GetNoDataValue()
    src_gt = src.GetGeoTransform()
    src_info = {
        "size": (src.RasterXSize, src.RasterYSize),
        "res": (abs(src_gt[1]), abs(src_gt[5])),
        "bands": src.RasterCount,
    }

    warp_kwargs = {}
    if resolution is not None:
        # 分辨率换算以"输出 CRS"为准: 投影直接用米, 输出是经纬度才换度
        if dst_srs is not None:
            out_srs = osr.SpatialReference()
            out_srs.ImportFromEPSG(int(dst_srs.replace("EPSG:", "")))
            out_wkt = out_srs.ExportToWkt()
        elif not has_crs:
            cgcs = osr.SpatialReference()
            cgcs.ImportFromEPSG(4490)
            out_wkt = cgcs.ExportToWkt()
        else:
            out_wkt = src_wkt
        x_res, y_res = resolution_in_crs_units(src, resolution, unit, out_wkt)
        warp_kwargs["xRes"], warp_kwargs["yRes"] = x_res, y_res

    out = gdal.Warp(
        str(output_path), src,
        resampleAlg=resample_alg,
        dstSRS=dst_srs,
        srcSRS=src_srs_override,
        dstNodata=float(src_nodata) if src_nodata is not None else None,
        multithread=True,
        creationOptions=["TILED=YES", "COMPRESS=LZW", "BIGTIFF=IF_SAFER"],
        **warp_kwargs,
    )
    if out is None:
        raise RuntimeError("gdal.Warp 重采样失败")
    out_gt = out.GetGeoTransform()
    out_info = {
        "size": (out.RasterXSize, out.RasterYSize),
        "res": (abs(out_gt[1]), abs(out_gt[5])),
        "bands": out.RasterCount,
        "crs": osr.SpatialReference(wkt=out.GetProjection()).GetAuthorityCode(None),
        "nodata": out.GetRasterBand(1).GetNoDataValue(),
    }
    out.Close()
    src.Close()

    if build_pyramids:
        try:
            # 仓库标准: 外置 .ovr 金字塔(带新鲜度检查), ArcMap 直读
            from aqmi.utils.raster_preview import build_raster_pyramids
            build_raster_pyramids(str(output_path))
        except Exception as e:
            print(f"[警告] 金字塔构建失败: {e}")

    return src_info, out_info, notes


def main():
    ap = argparse.ArgumentParser(description="栅格重采样/赋投影到指定分辨率")
    ap.add_argument("--raster", required=True, help="输入栅格 TIFF")
    ap.add_argument("-r", "--resolution", type=float, default=None,
                    help="目标分辨率, 缺省保持源分辨率; 默认单位米"
                         "(经纬度栅格自动换算成度)")
    ap.add_argument("--unit", choices=["m", "deg"], default="m",
                    help="resolution 的单位: m=米(默认), deg=栅格度数")
    ap.add_argument("--epsg", default=None,
                    help="cgcs2000=自动选CGCS2000三度带; wgs84/utm=自动选WGS84 "
                         "UTM带; 数字=显式EPSG; 缺省不换投影(无投影输入按"
                         "CGCS2000经纬度补赋4490)")
    ap.add_argument("-m", "--resample", choices=RESAMPLE_ALGS, default="average",
                    help="重采样核, 默认 average(降采样推荐; 近邻会丢细节)")
    ap.add_argument("-o", "--output", default=None,
                    help="输出 TIFF; 缺省 <栅格名>_resampled.tif")
    ap.add_argument("--build-pyramids", action=argparse.BooleanOptionalAction,
                    default=True, help="为输出构建金字塔 (.ovr)")
    args = ap.parse_args()

    raster = Path(args.raster)
    if not raster.is_file():
        sys.exit(f"[错误] 栅格不存在: {raster}")
    if args.resolution is not None and args.resolution <= 0:
        sys.exit("[错误] 分辨率必须为正数")
    output = Path(args.output) if args.output else raster.with_name(
        f"{raster.stem}_resampled{raster.suffix or '.tif'}")
    if output.resolve() == raster.resolve():
        sys.exit("[错误] 输出路径不能与输入相同")
    output.parent.mkdir(parents=True, exist_ok=True)

    print(f"输入: {raster}")
    if args.resolution is not None:
        print(f"目标分辨率: {args.resolution} {args.unit} | 重采样核: {args.resample}")
    else:
        print(f"保持源分辨率 | 重采样核: {args.resample}")
    src_info, out_info, notes = resample_raster(
        raster, output, resolution=args.resolution, unit=args.unit,
        resample_alg=args.resample, epsg=args.epsg,
        build_pyramids=args.build_pyramids)
    for note in notes:
        print(f"  · {note}")

    sw, sh = src_info["size"]
    ow, oh = out_info["size"]
    sx, sy = src_info["res"]
    ox, oy = out_info["res"]
    print(f"[OK] 完成: {output}")
    print(f"  {sw}x{sh} ({sx:.6g}) → {ow}x{oh} ({ox:.6g}) | "
          f"波段 {out_info['bands']} | EPSG:{out_info['crs']} | nodata {out_info['nodata']}")
    # 单位一致(同为度/同为米)时缩放倍率才有意义
    same_unit = (sx < 0.01) == (ox < 0.01)
    if same_unit and ox and sx:
        print(f"  缩放倍率: x{sx/ox:.2f}")


if __name__ == "__main__":
    main()
