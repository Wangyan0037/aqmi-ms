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
        print("无法估算正射影像导出大小，先使用普通TIFF，必要时自动重试BigTIFF")
        return False, None

    enable_bigtiff = estimated_size >= _TIFF_BIGTIFF_THRESHOLD_BYTES
    size_gib = estimated_size / (1024 ** 3)
    mode = "BigTIFF" if enable_bigtiff else "普通TIFF"
    print(f"估算多光谱未压缩导出大小: {size_gib:.2f} GiB，选择: {mode}")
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


def export_preview_image(chunk, output_path, resolution):
    preview_resolution = _get_positive_number(resolution)
    if preview_resolution is None:
        print("无法生成预览图：未获取到有效导出分辨率")
        return

    preview_image_output_path = os.path.splitext(output_path)[0] + '.jpeg'
    try:
        chunk.exportRaster(
            path=preview_image_output_path,
            source_data=Metashape.OrthomosaicData,
            resolution=preview_resolution * 5,
            format=Metashape.RasterFormatTiles,
            image_format=Metashape.ImageFormatJPEG
        )
    except Exception as e:
        print(f"预览图导出失败，继续导出TIFF: {e}")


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
        print(f"  坐标系: {'WGS84 (EPSG:4326)' if projection is None else getattr(projection, 'crs', projection)}")
        print(f"  格式: GeoTIFF (Tiled, LZW压缩)")
        print(f"  BigTIFF: {'自动启用' if enable_bigtiff else '普通TIFF (如超过4GB自动切换)'}")
        print(f"  Alpha通道: {write_alpha} (多光谱建议关闭)")
        print(f"  RasterTransform: {raster_transform} (None=原始DN值, Value=反射率值)")
        print(f"  预览图: 生成 (分辨率 x5)")

        start_time = time.time()

        if not output_path.lower().endswith(('.tif', '.tiff')):
            output_path = os.path.splitext(output_path)[0] + '.tif'
            print(f"自动添加.tif扩展名: {output_path}")

        try:
            if hasattr(chunk, 'exportRaster'):
                # 导出预览图
                export_preview_image(chunk, output_path, export_resolution)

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

                export_raster_with_optional_bigtiff(
                    chunk.exportRaster,
                    enable_bigtiff=enable_bigtiff,
                    **export_kwargs,
                )
            elif hasattr(chunk, 'exportOrthophotos'):
                export_kwargs = {"path": output_path}
                if export_resolution is not None:
                    export_kwargs["resolution"] = export_resolution
                chunk.exportOrthophotos(**export_kwargs)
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
