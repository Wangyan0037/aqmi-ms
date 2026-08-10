import Metashape
import time
import sys


def create_progress_callback(operation_name="相机对齐"):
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


def align_cameras(chunk, cameras=[], point_clouds=[], min_image=3, adaptive_fitting=True,
                  reset_alignment=True, subdivide_task=True, show_progress=False):
    """
    对齐多光谱相机，计算相机位置和姿态

    针对多光谱数据，min_image 参数需要适当调整，
    确保不同波段的相机能够正确对齐。
    min_image=3 ensures only robust tie points seen in at least 3 images are used.
    adaptive_fitting=True enables automatic selection of camera calibration parameters.

    Args:
        chunk: Metashape.Chunk 对象
        cameras: 要对齐的相机列表
        point_clouds: 要对齐的点云列表
        min_image: 每个点的最小图像数量 (3 for multispectral to ensure robustness)
        adaptive_fitting: 是否启用畸变系数的自适应拟合 (recommended for self-calibration)
        reset_alignment: 是否重置当前对齐
        subdivide_task: 是否启用细级任务细分
        show_progress: 是否显示进度条

    Returns:
        bool: 对齐是否成功
    """
    try:
        if len(chunk.cameras) == 0:
            print("错误: 没有找到相机/照片，请先导入照片")
            return False

        print("开始对齐多光谱相机...")
        print(f"\n--- 相机对齐参数设置 ---")
        print(f"  最少匹配点数 (min_image): {min_image} (Metashape默认: 3)")
        print(f"  自适应拟合 (adaptive_fitting): {adaptive_fitting} (Metashape默认: 启用)")
        print(f"  重置对齐 (reset_alignment): {reset_alignment} (Metashape默认: 启用)")
        print(f"  细分任务 (subdivide_task): {subdivide_task} (Metashape默认: 启用)")
        if cameras:
            print(f"  指定相机数: {len(cameras)}")
        else:
            print(f"  相机范围: 全部 ({len(chunk.cameras)} 张)")

        start_time = time.time()

        progress_callback = None
        if show_progress:
            progress_callback = create_progress_callback("相机对齐")

        # 执行相机对齐
        if progress_callback:
            chunk.alignCameras(
                cameras=cameras,
                point_clouds=point_clouds,
                min_image=min_image,
                adaptive_fitting=adaptive_fitting,
                reset_alignment=reset_alignment,
                subdivide_task=subdivide_task,
                progress=progress_callback
            )
        else:
            chunk.alignCameras(
                cameras=cameras,
                point_clouds=point_clouds,
                min_image=min_image,
                adaptive_fitting=adaptive_fitting,
                reset_alignment=reset_alignment,
                subdivide_task=subdivide_task
            )

        # 检查对齐结果
        aligned_cameras = 0
        for camera in chunk.cameras:
            if camera.transform:
                aligned_cameras += 1

        elapsed = time.time() - start_time
        minutes = int(elapsed // 60)
        seconds = int(elapsed % 60)
        if minutes > 0:
            final_time = f"{minutes}分{seconds:02d}秒"
        else:
            final_time = f"{seconds}秒"

        print(f"\n多光谱相机对齐完成，成功对齐 {aligned_cameras}/{len(chunk.cameras)} 个相机，耗时: {final_time}")

        if aligned_cameras == 0:
            print("错误: 没有相机被成功对齐")
            return False
        elif aligned_cameras < len(chunk.cameras):
            print(f"警告: 有 {len(chunk.cameras) - aligned_cameras} 个相机未能对齐，可考虑剔除后重新对齐")

        return True

    except Exception as e:
        print(f"\n对齐多光谱相机时发生错误: {str(e)}")
        return False
