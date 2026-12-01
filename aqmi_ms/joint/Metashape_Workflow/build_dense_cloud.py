import Metashape
import time
import sys


def create_progress_callback(operation_name="密集点云生成"):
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


def build_dense_cloud(chunk, source_data=Metashape.DepthMapsData, point_colors=True,
                      points_spacing=0.1, show_progress=False):
    """
    建立密集点云（Build Dense Cloud）

    这是多光谱处理的关键步骤。通过密集点云生成高密度的3D点数据。
    一般航拍地形可先用 Medium 质量（对应 points_spacing 较大），
    精度要求更高但耗时更长时可降低间距。

    此函数整合了"Build Point Cloud"步骤，使用深度图数据源。

    Args:
        chunk: Metashape.Chunk 对象
        source_data: 点云数据源类型 (默认为 DepthMapsData)
        point_colors: 是否启用点颜色计算（多光谱建议开启）
        points_spacing: 期望的点间距（米），0.1为GUI/API默认精度
        show_progress: 是否显示进度条

    Returns:
        bool: 密集点云生成是否成功
    """
    try:
        if len(chunk.cameras) == 0:
            print("错误: 没有找到相机/照片，请先导入照片")
            return False

        # 检查深度图状态
        if not chunk.depth_maps:
            print("错误: 没有深度图，请先生成深度图")
            return False

        print(f"开始建立密集点云...")
        from Metashape_Workflow.param_report import print_param_block

        print_param_block(
            "密集点云参数设置 (vs Metashape默认)",
            [
                ("source_data", "DepthMapsData", "DepthMapsData"),
                ("point_colors", point_colors, True),
                ("points_spacing", points_spacing, 0.1, "GUI/API默认0.1m; 管线对齐默认"),
            ],
        )

        start_time = time.time()

        progress_callback = None
        if show_progress:
            progress_callback = create_progress_callback("密集点云生成")

        try:
            if progress_callback:
                chunk.buildPointCloud(
                    source_data=source_data,
                    point_colors=point_colors,
                    points_spacing=points_spacing,
                    progress=progress_callback
                )
            else:
                chunk.buildPointCloud(
                    source_data=source_data,
                    point_colors=point_colors,
                    points_spacing=points_spacing
                )

            elapsed = time.time() - start_time
            minutes = int(elapsed // 60)
            seconds = int(elapsed % 60)
            if minutes > 0:
                final_time = f"{minutes}分{seconds:02d}秒"
            else:
                final_time = f"{seconds}秒"

            print(f"\n密集点云生成完成，耗时: {final_time}")

            # 显示点云统计 (Metashape 2.x: 用 point_count, points 属性已移除)
            if chunk.point_cloud:
                point_count = getattr(chunk.point_cloud, "point_count", 0)
                if point_count:
                    print(f"密集点云包含 {point_count:,} 个点")
            return True

        except Exception as build_error:
            print(f"\n密集点云生成失败: {str(build_error)}")
            return False

    except Exception as e:
        print(f"\n建立密集点云时发生错误: {str(e)}")
        return False
