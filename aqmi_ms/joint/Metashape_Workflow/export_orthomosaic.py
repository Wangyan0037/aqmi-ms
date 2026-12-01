import Metashape
import time
import os


_TIFF_CLASSIC_LIMIT_BYTES = 4 * 1024 * 1024 * 1024
_TIFF_BIGTIFF_THRESHOLD_BYTES = int(_TIFF_CLASSIC_LIMIT_BYTES * 0.95)
_TIFF_ESTIMATE_BYTES_PER_PIXEL = 8  # 多光谱每个像素更多字节（多波段）
_TIFF_ESTIMATE_OVERHEAD_FACTOR = 1.05


def create_tiff_compression(enable_bigtiff=False):
    """创建TIFF压缩配置（多光谱版本，默认关闭alpha通道）"""
    compression_class = getattr(Metashape, "ImageCompression", None)
    if compression_class is None:
        return None

    compression = compression_class()

    if hasattr(compression, "tiff_big"):
        compression.tiff_big = enable_bigtiff

    if hasattr(compression, "tiff_tiled"):
        compression.tiff_tiled = True

    # 多光谱正射影像建议关闭 alpha 通道，避免GIS软件读取透明通道异常
    if hasattr(compression, "tiff_write_alpha"):
        compression.tiff_write_alpha = False

    lzw = getattr(compression_class, "TiffCompressionLZW", None)
    if lzw is not None and hasattr(compression, "tiff_compression"):
        compression.tiff_compression = lzw

    return compression


def _get_positive_number(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _get_resolution_value(value):
    resolution = _get_positive_number(value)
    if resolution is not None:
        return resolution

    if hasattr(value, "x") and hasattr(value, "y"):
        x_resolution = _get_positive_number(value.x)
        y_resolution = _get_positive_number(value.y)
        if x_resolution and y_resolution:
            return (x_resolution + y_resolution) / 2

    try:
        if len(value) >= 2:
            x_resolution = _get_positive_number(value[0])
            y_resolution = _get_positive_number(value[1])
            if x_resolution and y_resolution:
                return (x_resolution + y_resolution) / 2
    except (TypeError, IndexError):
        pass

    return None


def estimate_orthomosaic_export_size(chunk, resolution):
    orthomosaic = getattr(chunk, "orthomosaic", None)
    if orthomosaic is None:
        return None

    width = getattr(orthomosaic, "width", None)
    height = getattr(orthomosaic, "height", None)
    if width is None or height is None:
        return None

    try:
        width = int(width)
        height = int(height)
    except (TypeError, ValueError):
        return None

    if width <= 0 or height <= 0:
        return None

    export_resolution = _get_positive_number(resolution)
    native_resolution = _get_resolution_value(getattr(orthomosaic, "resolution", None))

    if export_resolution and native_resolution:
        scale = native_resolution / export_resolution
        width = max(1, int(width * scale))
        height = max(1, int(height * scale))

    pixel_count = width * height
    return int(pixel_count * _TIFF_ESTIMATE_BYTES_PER_PIXEL * _TIFF_ESTIMATE_OVERHEAD_FACTOR)


def should_enable_bigtiff(chunk, resolution):
    estimated_size = estimate_orthomosaic_export_size(chunk, resolution)
    if estimated_size is None:
        print("无法估算正射影像导出大小，先使用普通TIFF(LZW压缩)，必要时自动重试BigTIFF")
        return False, None

    enable_bigtiff = estimated_size >= _TIFF_BIGTIFF_THRESHOLD_BYTES
    size_gib = estimated_size / (1024 ** 3)
    # 这里的 普通/BigTIFF 只是容器选择(4GB 限制); TIFF 一律 LZW 压缩 + 分块存储
    mode = "BigTIFF" if enable_bigtiff else "普通TIFF"
    print(f"估算多光谱未压缩导出大小: {size_gib:.2f} GiB，容器: {mode} (LZW压缩)")
    return enable_bigtiff, estimated_size


def is_bigtiff_size_error(error):
    message = str(error).lower()
    markers = [
        "bigtiff", "big tiff", "4gb", "4 gb", "4g",
        "too large", "maximum tiff file size", "maximum file size",
        "tiff file size exceeded", "file too large", "larger than",
        "文件过大", "超过", "大于",
    ]
    return any(marker in message for marker in markers)


def is_unsupported_image_compression_error(error):
    message = str(error).lower()
    return "image_compression" in message and (
        "unexpected" in message
        or "invalid" in message
        or "unsupported" in message
        or "keyword" in message
    )


def remove_partial_output(path):
    if path and os.path.exists(path):
        try:
            os.remove(path)
        except OSError as e:
            print(f"无法删除未完成的导出文件，将尝试覆盖: {e}")


def get_orthomosaic_resolution(chunk):
    orthomosaic = getattr(chunk, "orthomosaic", None)
    if orthomosaic is None:
        return None
    return _get_resolution_value(getattr(orthomosaic, "resolution", None))


def normalize_export_projection(projection):
    if projection is None:
        return None

    ortho_projection_class = getattr(Metashape, "OrthoProjection", None)
    coordinate_system_class = getattr(Metashape, "CoordinateSystem", None)

    if ortho_projection_class is None:
        return projection

    if isinstance(projection, ortho_projection_class):
        return projection

    if coordinate_system_class is not None and isinstance(projection, coordinate_system_class):
        ortho_projection = ortho_projection_class()
        ortho_projection.crs = projection
        return ortho_projection

    return projection


# CGCS2000 3 度带(无带号) EPSG 映射: 中央子午线 75°E..135°E 对应 EPSG 4534..4554
# (与 aqmi/extract/predict.py 的提取链选带算法一致; 各自持有副本, metashape
#  运行时无法 import aqmi.extract.predict —— 它顶层 import torch)
CGCS2000_3DEG_CM_EPSG_START = 4534
CGCS2000_3DEG_CM_MIN_LONGITUDE = 75
CGCS2000_3DEG_CM_MAX_LONGITUDE = 135


def resolve_export_resolution(chunk, resolution):
    requested_resolution = _get_positive_number(resolution)
    if requested_resolution:
        return requested_resolution

    native_resolution = get_orthomosaic_resolution(chunk)
    if native_resolution:
        print(f"使用正射影像原生分辨率导出: {native_resolution:.4f} m/pix")
        return native_resolution

    print("无法读取正射影像原生分辨率，导出时使用Metashape默认分辨率")
    return None


def export_raster_with_optional_bigtiff(export_func, enable_bigtiff=False, **kwargs):
    compression = create_tiff_compression(enable_bigtiff)
    if compression is None:
        return export_func(**kwargs)

    try:
        return export_func(**kwargs, image_compression=compression)
    except TypeError as e:
        if not is_unsupported_image_compression_error(e):
            raise
        print(f"当前 Metashape API 不支持 image_compression 参数，使用兼容导出: {e}")
        return export_func(**kwargs)
    except Exception as e:
        if enable_bigtiff or not is_bigtiff_size_error(e):
            raise
        print(f"普通TIFF导出疑似超过4G限制，切换BigTIFF重试: {e}")
        remove_partial_output(kwargs.get("path"))
        bigtiff_compression = create_tiff_compression(True)
        if bigtiff_compression is None:
            raise
        return export_func(**kwargs, image_compression=bigtiff_compression)


def _chunk_center_lonlat(chunk):
    """相机 GPS 参考坐标的平均经纬度(转 WGS84); 无 GPS 数据返回 (None, None)。"""
    source_crs = (
        getattr(chunk, "camera_crs", None)
        or getattr(chunk, "crs", None)
        or Metashape.CoordinateSystem("EPSG::4326")
    )
    wgs84_crs = Metashape.CoordinateSystem("EPSG::4326")
    longitudes = []
    latitudes = []
    for camera in chunk.cameras:
        location = getattr(getattr(camera, "reference", None), "location", None)
        if location is None:
            continue
        try:
            wgs84_location = Metashape.CoordinateSystem.transform(location, source_crs, wgs84_crs)
            lon = float(wgs84_location.x)
            lat = float(wgs84_location.y)
            if -180 <= lon <= 180:
                longitudes.append(lon)
                latitudes.append(lat)
        except Exception:
            continue
    if not longitudes:
        return None, None
    return sum(longitudes) / len(longitudes), sum(latitudes) / len(latitudes)


def select_cgcs2000_3deg_cm_epsg(center_longitude):
    """按中心经度选 CGCS2000 三度带: CM=round(lon/3)*3 夹在 75..135°E。"""
    central_meridian = int(center_longitude / 3.0 + 0.5) * 3
    central_meridian = max(
        CGCS2000_3DEG_CM_MIN_LONGITUDE,
        min(CGCS2000_3DEG_CM_MAX_LONGITUDE, central_meridian),
    )
    epsg = CGCS2000_3DEG_CM_EPSG_START + (central_meridian - CGCS2000_3DEG_CM_MIN_LONGITUDE) // 3
    return epsg, central_meridian


def select_wgs84_utm_epsg(center_longitude, center_latitude):
    """按中心经纬度选 WGS84 UTM 带: 带号=floor(lon/6)+31(1..60);
    北半球 EPSG=32600+带号, 南半球=32700+带号。"""
    zone = max(1, min(60, int(center_longitude // 6.0) + 31))
    base = 32600 if center_latitude >= 0 else 32700
    return base + zone, zone


_RESOLVED_EXPORT_EPSG = []

def resolve_export_projection(chunk, epsg_arg):
    """解析导出投影参数 --epsg:

    - None/空: 不重投影, 按工程坐标系(无人机 GPS 为 WGS84)导出, 与历史行为一致
    - 'cgcs2000': 按测区相机平均经度自动选 CGCS2000 三度带 (EPSG 4534..4554)
    - 'wgs84' / 'wgs1984' / 'utm': 按平均经纬度自动选 WGS84 UTM 带 (北半球 326xx, 南半球 327xx)
    - 数字(如 4546): 显式指定 EPSG, 适合跨带测区或需复现固定带号

    返回 Metashape.CoordinateSystem 或 None(无法选带时回退并打印原因)。
    """
    if not epsg_arg:
        return None

    text = str(epsg_arg).strip()
    low = text.lower()
    if low == "auto":
        # 显式报错而非静默回退: 旧命令 --epsg auto 若被误用,
        # 静默不投影会产出与预期不符的 WGS84 成品
        raise ValueError(
            "--epsg auto 已移除: 请用 --epsg cgcs2000(自动选 CGCS2000 三度带) "
            "或 --epsg wgs84(自动选 WGS84 UTM 带), 或数字 EPSG")
    if low in ("cgcs2000", "cgcs 2000"):
        center_longitude, _ = _chunk_center_lonlat(chunk)
        if center_longitude is None:
            print("警告: 无法获取测区中心经度(GPS 缺失), CGCS2000 自动选带失败, 按工程坐标系导出")
            return None
        epsg, central_meridian = select_cgcs2000_3deg_cm_epsg(center_longitude)
        print(f"自动选带: 测区中心经度 {center_longitude:.4f}°E → "
              f"CGCS2000 三度带 CM {central_meridian}°E (EPSG:{epsg})")
    elif low in ("wgs84", "wgs1984", "utm"):
        center_longitude, center_latitude = _chunk_center_lonlat(chunk)
        if center_longitude is None:
            print("警告: 无法获取测区中心经纬度(GPS 缺失), WGS84 UTM 自动选带失败, 按工程坐标系导出")
            return None
        epsg, zone = select_wgs84_utm_epsg(center_longitude, center_latitude)
        hemisphere = "N" if center_latitude >= 0 else "S"
        print(f"自动选带: 测区中心 {center_longitude:.4f}°E, {center_latitude:.4f}° → "
              f"WGS84 / UTM {zone}{hemisphere} (EPSG:{epsg})")
    else:
        try:
            epsg = int(text)
        except ValueError:
            print(f"警告: 无效的 --epsg 值: {text!r}"
                  f"(应为 cgcs2000/wgs84 或数字), 按工程坐标系导出")
            return None

    _RESOLVED_EXPORT_EPSG[:] = [epsg]
    return Metashape.CoordinateSystem(f"EPSG::{epsg}")


def _parse_epsg_from_text(text):
    """从文本解析 EPSG 代码, 取最后一次命中。

    Metashape 的 WKT2 中基准面 ID(如 CGCS2000 的 EPSG:1024)排在
    坐标系 ID(EPSG:4546)之前, 取首个会拿到 datum 代码 —— 最外层
    坐标系的 ID 在文本最后, 故取最后一次命中。
    """
    if not text:
        return None
    found = None
    idx = text.find("EPSG")
    while idx >= 0:
        j = idx + len("EPSG")
        skipped = 0
        while j < len(text) and text[j] in ": '\"],[" and skipped < 4:
            j += 1
            skipped += 1
        digits = ""
        while j < len(text) and text[j].isdigit() and len(digits) < 6:
            digits += text[j]
            j += 1
        if len(digits) >= 4:
            found = int(digits)
        idx = text.find("EPSG", j)
    return found


def _epsg_code_from_projection(projection):
    """从 CoordinateSystem/OrthoProjection 解析 EPSG 代码; 失败返回 None。

    分层兜底: .crs 解包 -> .epsg 属性 -> .wkt 的 ID["EPSG",N] ->
    str() 文本解析(实测 Metashape CoordinateSystem 的 repr 形如
    "CGCS2000 / ... (EPSG::4546)", 兜底必然可解析)。
    """
    if _RESOLVED_EXPORT_EPSG:
        return _RESOLVED_EXPORT_EPSG[0]
    candidates = []
    crs = getattr(projection, "crs", None)
    if crs is not None:
        candidates.append(crs)
    candidates.append(projection)
    for obj in candidates:
        try:
            epsg = getattr(obj, "epsg", None)
            if isinstance(epsg, int) and epsg > 0:
                return epsg
        except Exception:
            pass
        for text in (getattr(obj, "wkt", None), str(obj)):
            try:
                if text:
                    epsg = _parse_epsg_from_text(text if isinstance(text, str) else str(text))
                    if epsg:
                        return epsg
            except Exception:
                continue
    return None


def _reproject_export_via_venv_gdal(src_path, dst_path, epsg, resolution_m=None):
    """派发项目 venv 用 GDAL 把导出成果重投影到目标 EPSG。

    Metashape 的 exportRaster 不做跨基准变换(工程 WGS84 → CGCS2000 时报
    "Unsupported datum transformation"); GDAL 对 WGS84<->CGCS2000 按零变换
    处理(两椭球差异厘米级), 与提取链一贯口径一致。
    """
    from aqmi_ms.utils.gdal import _run_project_venv_code

    res_args = (f", xRes={resolution_m!r}, yRes={resolution_m!r}"
                if resolution_m else "")
    code = (
        "from osgeo import gdal\n"
        "gdal.UseExceptions()\n"
        f"ds = gdal.Warp({dst_path!r}, {src_path!r}, dstSRS='EPSG:{epsg}', "
        f"resampleAlg='bilinear', format='GTiff', "
        f"creationOptions=['TILED=YES', 'COMPRESS=LZW', 'BIGTIFF=IF_SAFER']{res_args})\n"
        "assert ds is not None, 'gdal.Warp returned None'\n"
        "ds = None\n"
        f"print(f'GDAL 重投影完成: EPSG:{epsg}')\n"
    )
    _run_project_venv_code(code, f"export reprojection to EPSG:{epsg}")


def export_orthomosaic(chunk, output_path, resolution=None, projection=None,
                       write_alpha=False, raster_transform=Metashape.RasterTransformNone):
    """
    导出多光谱正射影像

    多光谱导出要点：
    - 如果要导出原始多波段正射影像，Raster Transform 选 None（RasterTransformNone）
    - 如果要导出归一化波段或指数结果，选 Index Value（RasterTransformValue）
    - 建议导出 GeoTIFF 格式
    - 建议关闭 Write alpha channel（write_alpha=False），避免GIS软件读取透明通道异常

    Args:
        chunk: Metashape.Chunk 对象
        output_path: 输出文件路径
        resolution: 分辨率（米）。None表示使用正射影像原生分辨率
        projection: 输出投影，None表示使用Metashape默认投影
        write_alpha: 是否写入Alpha通道（多光谱建议False）
        raster_transform: 栅格变换类型
            - RasterTransformNone: 导出原始DN值（默认，用于后续归一化）
            - RasterTransformValue: 导出反射率值

    Returns:
        bool: 导出是否成功
    """
    try:
        if len(chunk.cameras) == 0:
            print("错误: 没有找到相机/照片，请先导入照片")
            return False

        if not chunk.orthomosaic:
            print("错误: 没有正射影像，请先生成正射影像")
            return False

        output_dir = os.path.dirname(output_path)
        if output_dir and not os.path.exists(output_dir):
            os.makedirs(output_dir)

        print(f"开始导出多光谱正射影像...")
        export_resolution = resolve_export_resolution(chunk, resolution)
        enable_bigtiff, _ = should_enable_bigtiff(chunk, export_resolution)

        resolution_label = f"{export_resolution:.4f}m" if export_resolution else "Metashape默认"
        projection = normalize_export_projection(projection)
        print(f"\n--- 导出正射影像参数设置 ---")
        print(f"  分辨率: {resolution_label}")
        projection_label = (getattr(projection, 'crs', projection) if projection is not None
                            else f"{getattr(chunk, 'crs', '工程坐标系')} (工程CRS)")
        print(f"  坐标系: {projection_label}")
        print(f"  格式: GeoTIFF (Tiled, LZW压缩)")
        print(f"  BigTIFF: {'自动启用' if enable_bigtiff else '普通TIFF (如超过4GB自动切换)'}")
        print(f"  Alpha通道: {write_alpha} (多光谱建议关闭)")
        print(f"  RasterTransform: {raster_transform} (None=原始DN值, Value=反射率值)")

        start_time = time.time()

        if not output_path.lower().endswith(('.tif', '.tiff')):
            output_path = os.path.splitext(output_path)[0] + '.tif'
            print(f"自动添加.tif扩展名: {output_path}")

        try:
            if hasattr(chunk, 'exportRaster'):
                export_kwargs = {
                    "path": output_path,
                    "source_data": Metashape.OrthomosaicData,
                    "format": Metashape.RasterFormatTiles,
                    "image_format": Metashape.ImageFormatTIFF,
                    "raster_transform": raster_transform,
                }
                if export_resolution is not None:
                    export_kwargs["resolution"] = export_resolution
                if projection is not None:
                    export_kwargs["projection"] = projection

                try:
                    export_raster_with_optional_bigtiff(
                        chunk.exportRaster,
                        enable_bigtiff=enable_bigtiff,
                        **export_kwargs,
                    )
                except Exception as export_error:
                    if "Unsupported datum transformation" not in str(export_error):
                        raise
                    # 工程坐标系(WGS84基准)与目标基准不同, Metashape 拒绝变换:
                    # 降级为 原生WGS84导出 -> 项目venv GDAL 重投影
                    print(f"Metashape 不支持该基准变换({export_error})")
                    epsg = _epsg_code_from_projection(projection)
                    if epsg is None:
                        print("降级失败: 无法从投影对象解析 EPSG 代码")
                        raise
                    print(f"降级: 原生WGS84导出 + venv GDAL 重投影至 EPSG:{epsg}")
                    native_tmp = output_path + ".native_wgs84_tmp.tif"
                    native_kwargs = dict(export_kwargs)
                    native_kwargs.pop("projection", None)
                    native_kwargs["path"] = native_tmp
                    export_raster_with_optional_bigtiff(
                        chunk.exportRaster,
                        enable_bigtiff=enable_bigtiff,
                        **native_kwargs,
                    )
                    try:
                        _reproject_export_via_venv_gdal(
                            native_tmp, output_path, epsg,
                            resolution_m=export_resolution)
                    finally:
                        # 重投影失败也要清掉原生临时文件, 避免残留
                        try:
                            os.remove(native_tmp)
                        except OSError:
                            pass
            else:
                export_kwargs = {
                    "path": output_path,
                    "source_data": Metashape.OrthomosaicData,
                    "format": Metashape.RasterFormatTiles,
                    "image_format": Metashape.ImageFormatTIFF,
                    "raster_transform": raster_transform,
                    "chunk": chunk,
                }
                if export_resolution is not None:
                    export_kwargs["resolution"] = export_resolution
                if projection is not None:
                    export_kwargs["projection"] = projection

                export_raster_with_optional_bigtiff(
                    chunk.document.exportRaster,
                    enable_bigtiff=enable_bigtiff,
                    **export_kwargs
                )

            elapsed = time.time() - start_time
            minutes = int(elapsed // 60)
            seconds = int(elapsed % 60)
            if minutes > 0:
                final_time = f"{minutes}分{seconds:02d}秒"
            else:
                final_time = f"{seconds}秒"

            print(f"\n多光谱正射影像导出完成，耗时: {final_time}")
            print(f"输出文件: {output_path}")
            return True

        except Exception as export_error:
            print(f"\n多光谱正射影像导出失败: {str(export_error)}")
            return False

    except Exception as e:
        print(f"\n导出多光谱正射影像时发生错误: {str(e)}")
        return False
