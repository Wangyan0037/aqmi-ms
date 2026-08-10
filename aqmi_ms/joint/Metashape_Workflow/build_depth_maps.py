import Metashape
import time
import sys


def create_progress_callback(operation_name="深度图生成"):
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
                return f"{int(seconds // 60)}分{int(seconds % 60):02d}秒"
            else:
                return f"{int(seconds // 3600)}小时{int((seconds % 3600) // 60)}分"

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


def build_depth_maps(chunk, downscale=4, filter_mode=Metashape.MildFiltering, show_progress=False):
    """
    生成多光谱深度图

    多光谱数据通常使用 Medium (downscale=4) 质量即可，
    精度要求更高时可降低 downscale 值（增加处理时间）。

    Args:
        chunk: Metashape.Chunk 对象
        downscale: 深度图质量 (1=超高, 2=高, 4=中等, 8=低, 16=最低)
        filter_mode: 深度图过滤模式 (MildFiltering 适合多光谱)
        show_progress: 是否显示进度条

    Returns:
        bool: 深度图生成是否成功
    """
    try:
        if len(chunk.cameras) == 0:
            print("错误: 没有找到相机/照片，请先导入照片")
            return False

        aligned_cameras = sum(1 for camera in chunk.cameras if camera.transform)
        if aligned_cameras == 0:
            print("错误: 没有相机被对齐，请先执行相机对齐")
            return False

        print(f"开始生成多光谱深度图...")
        print(f"\n--- 深度图参数设置 ---")
        print(f"  质量 (downscale): {downscale} (1=超高/2=高/4=中等/8=低/16=最低, Metashape默认: 4=中等)")
        print(f"  滤波模式: MildFiltering (Metashape默认: MildFiltering)")
        print(f"    可选: NoFiltering / MildFiltering / ModerateFiltering / AggressiveFiltering")
        print(f"  对齐的相机数量: {aligned_cameras}/{len(chunk.cameras)}")
        print(f"  数据源: 对齐的相机深度图")

        start_time = time.time()

        progress_callback = None
        if show_progress:
            progress_callback = create_progress_callback("深度图生成")

        try:
            if progress_callback:
                chunk.buildDepthMaps(
                    downscale=downscale,
                    filter_mode=filter_mode,
                    progress=progress_callback
                )
            else:
                chunk.buildDepthMaps(
                    downscale=downscale,
                    filter_mode=filter_mode
                )

            elapsed = time.time() - start_time
            minutes = int(elapsed // 60)
            seconds = int(elapsed % 60)
            if minutes > 0:
                final_time = f"{minutes}分{seconds:02d}秒"
            else:
                final_time = f"{seconds}秒"

            print(f"\n深度图生成完成，耗时: {final_time}")
            return True
        except Exception as build_error:
            print(f"\n深度图生成失败: {str(build_error)}")
            return False

    except Exception as e:
        print(f"\n生成深度图时发生错误: {str(e)}")
        return False
