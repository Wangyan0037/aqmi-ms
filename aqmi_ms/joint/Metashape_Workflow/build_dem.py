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

        if progress >= 10000:
            print()

    return progress_callback


def _validate_dem_elevation(chunk):
    """验证 DEM 高程范围，检测可能的异常值。

    返回 (min_elev, max_elev, has_outliers)。
    如果检测到明显的异常高程（如单个像素的尖峰），
    说明密集点云中仍存在未被过滤的异常点。
    """
    if not chunk.elevation:
        return None, None, False

    try:
        elevation = chunk.elevation
        width = elevation.width
        height = elevation.height

        if width <= 0 or height <= 0:
            return None, None, False

        # 采样读取 DEM 高程值
        import statistics
        sample_positions = [
            (int(width * 0.25), int(height * 0.25)),
            (int(width * 0.50), int(height * 0.50)),
            (int(width * 0.75), int(height * 0.75)),
        ]

        sample_elevations = []
        for x, y in sample_positions:
            try:
                alt = elevation.altitude(x, y)
                if alt is not None:
                    sample_elevations.append(alt)
            except Exception:
                pass

        # 也尝试获取 DEM 统计信息（如果 API 支持）
        min_elev = None
        max_elev = None
        try:
            if hasattr(elevation, 'statistics'):
                stats = elevation.statistics()
                if hasattr(stats, 'min'):
                    min_elev = stats.min
                if hasattr(stats, 'max'):
                    max_elev = stats.max
        except Exception:
            pass

        if min_elev is not None and max_elev is not None:
            elev_range = max_elev - min_elev
            print(f"DEM 高程范围: [{min_elev:.2f}m, {max_elev:.2f}m] (范围: {elev_range:.2f}m)")

            # 检查是否有极端的高程范围
            if elev_range > 500:
                print(f"  ⚠️  DEM 高程范围过大 ({elev_range:.0f}m)，可能存在异常高点")
                print(f"  建议: 检查密集点云中是否有飞行物（鸟、无人机影子）或反射伪影")
                return min_elev, max_elev, True
        elif sample_elevations:
            print(f"DEM 采样高程: {[f'{e:.2f}m' for e in sample_elevations]}")

        return min_elev, max_elev, False

    except Exception as e:
        print(f"DEM 高程验证失败（非致命）: {e}")
        return None, None, False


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

        # 检查点云是否为空
        try:
            if hasattr(chunk.point_cloud, 'points') and len(chunk.point_cloud.points) == 0:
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

        print(f"\n--- DEM参数设置 ---")
        print(f"  数据源: PointCloudData (基于密集点云, Metashape默认)")
        print(f"    可选: PointCloudData / DenseCloudData / DepthMapsData")
        print(f"  分辨率: {'自动 (Metashape默认)' if resolution is None else f'{resolution}m'}")
        print(f"  插值方式: {'Extrapolated (Metashape默认)' if interpolation == Metashape.Extrapolated else str(interpolation)}")
        print(f"    可选: Extrapolated / Interpolated / Disabled")
        if projection is not None:
            print(f"  投影: {getattr(projection, 'crs', projection)}")
        else:
            print(f"  投影: 默认 (WGS84 EPSG:4326)")
        print(f"  仅地面点: {use_ground_points_only} (需要先执行地面点分类)")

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

            # DEM 质量验证
            _validate_dem_elevation(chunk)

            return True

        except Exception as build_error:
            print(f"\nDEM生成失败: {str(build_error)}")
            return False

    except Exception as e:
        print(f"\n建立DEM时发生错误: {str(e)}")
        return False
