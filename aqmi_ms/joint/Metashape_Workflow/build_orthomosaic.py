import Metashape
import time
import sys


def create_progress_callback(operation_name="正射影像生成"):
    """创建进度回调函数"""
    start_time = time.time()

    def progress_callback(progress):
        current_time = time.time()
        elapsed = current_time - start_time

        def format_time(seconds):
            if seconds < 0:
                return "0秒"
            elif seconds < 60:
                return f"{seconds:.0f}秒"
            elif seconds < 3600:
                minutes = int(seconds // 60)
                secs = int(seconds % 60)
                return f"{minutes}分{secs:02d}秒"
            else:
                hours = int(seconds // 3600)
                minutes = int((seconds % 3600) // 60)
                return f"{hours}小时{minutes}分"

        bar_length = 30
        progress_percent = progress / 100
        filled_length = int(bar_length * progress_percent)
        bar = '█' * filled_length + '░' * (bar_length - filled_length)

        sys.stdout.write(f'\r{operation_name}: [{bar}]  ({progress:6.2f}%) | '
                         f'已用时间: {format_time(elapsed)}')
        sys.stdout.flush()

        if progress >= 10000:
            print()

    return progress_callback


def _get_resolution_value(value):
    try:
        resolution = float(value)
        if resolution > 0:
            return resolution
    except (TypeError, ValueError):
        pass

    if hasattr(value, "x") and hasattr(value, "y"):
        try:
            x_resolution = float(value.x)
            y_resolution = float(value.y)
            if x_resolution > 0 and y_resolution > 0:
                return (x_resolution + y_resolution) / 2
        except (TypeError, ValueError):
            pass

    try:
        if len(value) >= 2:
            x_resolution = float(value[0])
            y_resolution = float(value[1])
            if x_resolution > 0 and y_resolution > 0:
                return (x_resolution + y_resolution) / 2
    except (TypeError, ValueError, IndexError):
        pass

    return None


def build_orthomosaic(chunk, surface_data=Metashape.ElevationData, resolution=None,
                      projection=None, fill_holes=True, refine_seamlines=True,
                      show_progress=False):
    """
    建立多光谱正射影像

    基于DEM生成多光谱正射镶嵌图。多光谱正射影像保留所有原始波段。
    Seamline refinement is enabled by default to improve blending quality
    and reduce ghosting artifacts at mosaic boundaries.

    Args:
        chunk: Metashape.Chunk 对象
        surface_data: 表面数据源类型 (ElevationData，基于DEM)
        resolution: 分辨率（米）。None表示使用Metashape自动估算的原生分辨率
        projection: 输出投影，None表示使用Metashape默认投影
        fill_holes: 是否填充空洞
        refine_seamlines: 是否优化拼接线 (improves blending in multispectral mosaics)
        show_progress: 是否显示进度条

    Returns:
        bool: 正射影像生成是否成功
    """
    try:
        if len(chunk.cameras) == 0:
            print("错误: 没有找到相机/照片，请先导入照片")
            return False

        if not chunk.elevation:
            print("错误: 没有DEM，请先生成DEM")
            return False

        print(f"开始建立多光谱正射影像...")
        print(f"\n--- 正射影像参数设置 ---")
        print(f"  表面数据源: ElevationData (基于DEM, Metashape默认)")
        print(f"    可选: ElevationData / ModelData / PointCloudData")
        print(f"  分辨率: {'自动 (Metashape默认, 使用DEM原生分辨率)' if resolution is None else f'{resolution}m'}")
        if projection is not None:
            print(f"  投影: {getattr(projection, 'crs', projection)}")
        else:
            print(f"  投影: 默认 (与项目坐标系一致)")
        print(f"  填充空洞: {fill_holes} (Metashape默认: 启用)")
        print(f"  优化拼接线: {refine_seamlines} (Metashape默认: 启用)")

        start_time = time.time()

        progress_callback = None
        if show_progress:
            progress_callback = create_progress_callback("正射影像生成")

        try:
            build_kwargs = {
                "surface_data": surface_data,
                "fill_holes": fill_holes,
                "refine_seamlines": refine_seamlines,
            }
            if resolution is not None:
                build_kwargs["resolution"] = resolution
            if projection is not None:
                build_kwargs["projection"] = projection
            if progress_callback:
                build_kwargs["progress"] = progress_callback

            chunk.buildOrthomosaic(**build_kwargs)

            elapsed = time.time() - start_time
            minutes = int(elapsed // 60)
            seconds = int(elapsed % 60)
            if minutes > 0:
                final_time = f"{minutes}分{seconds:02d}秒"
            else:
                final_time = f"{seconds}秒"

            print(f"\n多光谱正射影像生成完成，耗时: {final_time}")
            if chunk.orthomosaic is not None:
                orthomosaic_resolution = _get_resolution_value(getattr(chunk.orthomosaic, "resolution", None))
                if orthomosaic_resolution:
                    print(f"正射影像原生分辨率: {orthomosaic_resolution:.4f} m/pix")
            return True

        except Exception as build_error:
            print(f"\n多光谱正射影像生成失败: {str(build_error)}")
            return False

    except Exception as e:
        print(f"\n建立多光谱正射影像时发生错误: {str(e)}")
        return False
