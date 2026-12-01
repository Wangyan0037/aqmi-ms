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

        if progress >= 100:
            print()

    return progress_callback


def build_depth_maps(chunk, downscale=4, filter_mode=Metashape.MildFiltering,
                     workitem_size_cameras=None, show_progress=False):
    """
    生成多光谱深度图

    多光谱数据通常使用 Medium (downscale=4) 质量即可，
    精度要求更高时可降低 downscale 值（增加处理时间）。

    Args:
        chunk: Metashape.Chunk 对象
        downscale: 深度图质量 (1=超高, 2=高, 4=中等, 8=低, 16=最低)
        filter_mode: 深度图过滤模式 (MildFiltering 适合多光谱)
        workitem_size_cameras: 单个深度图任务的相机数上限 (Metashape 2.1+)，
            降低可显著减少峰值内存; None 表示使用 Metashape 默认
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
        from Metashape_Workflow.param_report import print_param_block

        filter_name = "MildFiltering"
        try:
            if filter_mode == Metashape.NoFiltering:
                filter_name = "NoFiltering"
            elif filter_mode == Metashape.MildFiltering:
                filter_name = "MildFiltering"
            elif filter_mode == Metashape.ModerateFiltering:
                filter_name = "ModerateFiltering"
            elif filter_mode == Metashape.AggressiveFiltering:
                filter_name = "AggressiveFiltering"
        except Exception:
            pass

        print_param_block(
            "深度图参数设置 (vs Metashape默认)",
            [
                ("downscale", downscale, 4, "1=Ultra/2=High/4=Medium/8=Low/16=Lowest; GUI默认Medium=4; 管线High=2"),
                ("filter_mode", filter_name, "MildFiltering", "API默认Mild; GUI默认Aggressive; 管线取Mild(细结构更保守)"),
            ],
        )
        print(f"  对齐的相机数量: {aligned_cameras}/{len(chunk.cameras)}")

        start_time = time.time()

        progress_callback = None
        if show_progress:
            progress_callback = create_progress_callback("深度图生成")

        build_kwargs = {"downscale": downscale, "filter_mode": filter_mode}
        if progress_callback:
            build_kwargs["progress"] = progress_callback
        if workitem_size_cameras is not None:
            build_kwargs["workitem_size_cameras"] = workitem_size_cameras

        try:
            try:
                chunk.buildDepthMaps(**build_kwargs)
            except TypeError as exc:
                if workitem_size_cameras is None:
                    raise
                print(f"当前 Metashape 版本不支持 workitem_size_cameras，已忽略该参数: {exc}")
                build_kwargs.pop("workitem_size_cameras", None)
                chunk.buildDepthMaps(**build_kwargs)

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
