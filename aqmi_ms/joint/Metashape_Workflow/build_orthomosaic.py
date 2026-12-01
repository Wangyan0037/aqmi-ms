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

        if progress >= 100:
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
                      projection=None, fill_holes=True, refine_seamlines=False,
                      show_progress=False):
    """
    建立多光谱正射影像

    基于DEM生成多光谱正射镶嵌图。多光谱正射影像保留所有原始波段。

    Args:
        chunk: Metashape.Chunk 对象
        surface_data: 表面数据源类型 (ElevationData，基于DEM)
        resolution: 分辨率（米）。None表示使用Metashape自动估算的原生分辨率
        projection: 输出投影，None表示使用Metashape默认投影
        fill_holes: 是否填充空洞
        refine_seamlines: 是否优化拼接线; 多光谱(multiplane 相机组)开启会得到
            空接缝线拓扑, 直接报 "Empty orthomosaic"(2026-10-27 实测),
            保持默认关闭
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
        from Metashape_Workflow.param_report import print_param_block

        surface_name = "ElevationData"
        try:
            if surface_data == Metashape.ElevationData:
                surface_name = "ElevationData"
            elif surface_data == Metashape.ModelData:
                surface_name = "ModelData"
            elif surface_data == Metashape.PointCloudData:
                surface_name = "PointCloudData"
        except Exception:
            pass

        print_param_block(
            "正射影像参数设置 (vs Metashape默认)",
            [
                ("surface_data", surface_name, "ModelData", "API默认ModelData; 有DEM时管线用ElevationData"),
                ("fill_holes", fill_holes, True),
                ("refine_seamlines", refine_seamlines, False, "multiplane 开启致 Empty orthomosaic, 管线默认关"),
                ("resolution", "auto" if resolution is None else resolution, "auto"),
                ("blending_mode", "MosaicBlending", "MosaicBlending", "未显式传参, 走API默认"),
            ],
        )
        if projection is not None:
            print(f"  投影: {getattr(projection, 'crs', projection)}")
        else:
            print("  投影: 默认 (与项目坐标系一致)")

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
