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

        if progress >= 100:
            print()

    return progress_callback


def align_cameras(chunk, cameras=None, point_clouds=None, min_image=3, adaptive_fitting=False,
                  reset_alignment=True, subdivide_task=True, show_progress=False):
    # 空列表=对齐全部相机(与原可变默认参等价, 但避免默认参数被共享)
    cameras = cameras if cameras is not None else []
    point_clouds = point_clouds if point_clouds is not None else []
    """
    对齐多光谱相机，计算相机位置和姿态

    adaptive_fitting 默认 False，与 Metashape GUI「对齐照片」默认一致。

    Args:
        chunk: Metashape.Chunk 对象
        cameras: 要对齐的相机列表
        point_clouds: 要对齐的点云列表
        min_image: 每个点的最小图像数量
        adaptive_fitting: 是否启用畸变系数的自适应拟合（GUI默认关）
        reset_alignment: 是否重置当前对齐（GUI默认开）
        subdivide_task: 是否启用细级任务细分
        show_progress: 是否显示进度条

    Returns:
        bool: 对齐是否成功
    """
    # import 放 try 外: 放 try 内时包路径异常会把整个对齐误判为失败
    from Metashape_Workflow.param_report import print_param_block

    try:
        if len(chunk.cameras) == 0:
            print("错误: 没有找到相机/照片，请先导入照片")
            return False

        print("开始对齐多光谱相机...")
        print_param_block(
            "相机对齐参数设置 (vs Metashape GUI默认)",
            [
                ("min_image", min_image, 2, "API默认2; 管线用3"),
                ("adaptive_fitting", adaptive_fitting, False, "GUI对齐照片默认关"),
                ("reset_alignment", reset_alignment, True, "GUI: 重置当前对齐=开"),
                ("subdivide_task", subdivide_task, True),
            ],
        )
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
            unaligned_cameras = [camera for camera in chunk.cameras if not camera.transform]
            print(f"警告: 有 {len(unaligned_cameras)} 个相机未能对齐，可考虑剔除后重新对齐:")
            for camera in unaligned_cameras:
                print(f"  未对齐: {camera.label}")

        return True

    except Exception as e:
        print(f"\n对齐多光谱相机时发生错误: {str(e)}")
        return False
