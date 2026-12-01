import Metashape
import time
import sys


def create_progress_callback(operation_name="DEM生成"):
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


def build_dem(chunk, source_data=Metashape.PointCloudData, resolution=None,
              projection=None, interpolation=None, show_progress=False,
              use_ground_points_only=False):
    """
    建立DEM (Digital Elevation Model)

    基于密集点云数据生成数字高程模型。
    针对多光谱正射纠正的几何精度要求：
    - 建议使用地面点分类后的点云（use_ground_points_only=True）
    - 可选的统计异常值过滤（在调用前通过 point_cloud_filter 模块完成）

    Args:
        chunk: Metashape.Chunk 对象
        source_data: 数据源 (PointCloudData 基于密集点云)
        resolution: 输出分辨率（米）。None表示使用Metashape自动估算的默认分辨率
        projection: 输出投影，None表示使用Metashape默认投影
        interpolation: 插值方式，None表示使用 Extrapolated
        show_progress: 是否显示进度条
        use_ground_points_only: 是否仅使用地面点生成 DEM（需要先执行地面分类）

    Returns:
        bool: DEM生成是否成功
    """
    try:
        if len(chunk.cameras) == 0:
            print("错误: 没有找到相机/照片，请先导入照片")
            return False

        if not chunk.point_cloud:
            print("错误: 没有点云，请先生成密集点云")
            return False

        # 检查点云是否为空 (Metashape 2.x: 用 point_count, points 属性已移除)
        try:
            if getattr(chunk.point_cloud, "point_count", None) == 0:
                print("错误: 点云为空，请检查点云生成质量")
                return False
        except:
            print("警告: 无法检查点云详细状态，继续执行...")

        # 若要求仅使用地面点，设置渲染类别为地面
        if use_ground_points_only and hasattr(chunk.point_cloud, 'renderClass'):
            try:
                # 先检查是否有地面分类点（使用 Reader）
                ground_class = 2
                try:
                    reader = Metashape.PointCloud.Reader()
                    reader.open(chunk.point_cloud)
                    sample_batch = reader.read(10000)
                    reader.close()
                    ground_count = sum(
                        1 for p in sample_batch if p.classification == ground_class
                    )
                except Exception:
                    ground_count = 0

                if ground_count > 0:
                    chunk.point_cloud.renderClass = ground_class
                    print(f"  点云渲染类别已设为: 地面 (class 2)")
                    print(f"  DEM 将仅使用地面点生成")
                else:
                    print("  未检测到地面分类点，使用全部有效点云生成 DEM")
                    print("  提示: 建议先运行 point_cloud_filter.filter_dense_cloud_for_dem()")
            except Exception as e:
                print(f"  地面点检测/设置失败（非致命），使用全部点云: {e}")

        print(f"开始建立DEM...")
        if interpolation is None:
            interpolation = getattr(Metashape, "Extrapolated", None)

        from Metashape_Workflow.param_report import print_param_block

        interp_name = str(interpolation)
        try:
            if interpolation == Metashape.Extrapolated:
                interp_name = "Extrapolated"
            elif interpolation == Metashape.EnabledInterpolation:
                interp_name = "Enabled"
            elif interpolation == Metashape.DisabledInterpolation:
                interp_name = "Disabled"
        except Exception:
            pass

        print_param_block(
            "DEM参数设置 (vs Metashape默认)",
            [
                ("source_data", "PointCloudData", "PointCloudData"),
                ("interpolation", interp_name, "Enabled", "GUI/API默认Enabled; 管线Extrapolated"),
                ("resolution", "auto" if resolution is None else resolution, "auto"),
                ("use_ground_points_only", use_ground_points_only, False),
            ],
        )
        if projection is not None:
            print(f"  投影: {getattr(projection, 'crs', projection)}")
        else:
            print("  投影: 默认 (与chunk坐标系一致)")

        start_time = time.time()

        progress_callback = None
        if show_progress:
            progress_callback = create_progress_callback("DEM生成")

        try:
            build_kwargs = {"source_data": source_data}
            if interpolation is not None:
                build_kwargs["interpolation"] = interpolation
            if resolution is not None:
                build_kwargs["resolution"] = resolution
            if projection is not None:
                build_kwargs["projection"] = projection
            if progress_callback:
                build_kwargs["progress"] = progress_callback

            chunk.buildDem(**build_kwargs)

            elapsed = time.time() - start_time
            minutes = int(elapsed // 60)
            seconds = int(elapsed % 60)
            if minutes > 0:
                final_time = f"{minutes}分{seconds:02d}秒"
            else:
                final_time = f"{seconds}秒"

            print(f"\nDEM生成完成，耗时: {final_time}")

            return True

        except Exception as build_error:
            print(f"\nDEM生成失败: {str(build_error)}")
            return False

    except Exception as e:
        print(f"\n建立DEM时发生错误: {str(e)}")
        return False
