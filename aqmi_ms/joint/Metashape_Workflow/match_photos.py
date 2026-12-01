import Metashape
import time
import sys


def create_progress_callback(operation_name="照片匹配"):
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


def calculate_dynamic_limits(photo_count, downscale=2):
    """根据照片数量和精度等级动态计算关键点和连接点限制

    For multispectral data, higher thresholds are needed because:
    - Cross-band matching requires more feature points
    - Different spectral responses mean fewer shared features between bands
    - Guided matching needs a rich feature set to propagate matches
    """
    # Increased base limits for multispectral (was 80K/1200/8K)
    base_keypoint_limit = 120000
    base_keypoint_per_mpx = 1500
    base_tiepoint_limit = 15000

    if photo_count <= 100:
        photo_factor = 0.9
    elif photo_count <= 500:
        photo_factor = 1.3
    elif photo_count <= 1000:
        photo_factor = 1.8
    elif photo_count <= 2000:
        photo_factor = 2.2
    else:
        photo_factor = 3.0

    if downscale == 0:
        quality_factor = 2.0
    elif downscale == 1:
        quality_factor = 1.5
    elif downscale == 2:
        quality_factor = 1.0
    elif downscale == 4:
        quality_factor = 0.7
    else:
        quality_factor = 0.5

    keypoint_limit = int(base_keypoint_limit * photo_factor * quality_factor)
    keypoint_limit_per_mpx = int(base_keypoint_per_mpx * quality_factor)
    tiepoint_limit = int(base_tiepoint_limit * photo_factor * quality_factor)

    # Raised minimum and maximum bounds
    keypoint_limit = max(50000, min(400000, keypoint_limit))
    tiepoint_limit = max(5000, min(50000, tiepoint_limit))

    return keypoint_limit, keypoint_limit_per_mpx, tiepoint_limit


def match_photos(chunk, downscale=1, generic_preselection=True, reference_preselection=True,
                 filter_mask=False, mask_tiepoints=False, filter_stationary_points=False,
                 keypoint_limit=40000, keypoint_limit_per_mpx=1000, tiepoint_limit=4000,
                 keep_keypoints=False, guided_matching=False, reset_matches=False,
                 workitem_size_cameras=None, show_progress=False):
    """
    匹配多光谱照片，寻找特征点并建立匹配关系

    默认参数对齐 Metashape GUI「对齐照片」对话框默认值：
    downscale=1(High), keypoint_limit=40000, tiepoint_limit=4000, mask=无,
    不包括固定连接点=关, 指导图像匹配=关。

    Args:
        chunk: Metashape.Chunk 对象
        downscale: 图像对齐精度 (0=最高, 1=高, 2=中等, 4=低, 8=最低)
        generic_preselection: 是否启用通用预选择
        reference_preselection: 是否启用参考预选择
        filter_mask: 是否按掩码过滤点
        mask_tiepoints: 是否对连接点应用掩码过滤
        filter_stationary_points: 是否排除在图像间静止的连接点
        keypoint_limit: 关键点限制（None 表示按照片数自动计算）
        keypoint_limit_per_mpx: 每百万像素的关键点限制（None 表示自动）
        tiepoint_limit: 连接点限制（None 表示自动）
        keep_keypoints: 是否在项目中存储关键点
        guided_matching: 是否启用引导图像匹配
        reset_matches: 是否重置当前匹配
        workitem_size_cameras: 单个匹配任务的相机数上限 (Metashape 2.1+)，
            降低可显著减少峰值内存; None 表示使用 Metashape 默认
        show_progress: 是否显示进度条

    Returns:
        bool: 匹配是否成功
    """
    try:
        if len(chunk.cameras) == 0:
            print("错误: 没有找到相机/照片，请先导入照片")
            return False

        # None 时才自动计算；默认已对齐 GUI 40000 / 4000
        if keypoint_limit is None or keypoint_limit_per_mpx is None or tiepoint_limit is None:
            photo_count = len(chunk.cameras)
            auto_keypoint_limit, auto_keypoint_per_mpx, auto_tiepoint_limit = (
                calculate_dynamic_limits(photo_count, downscale)
            )

            if keypoint_limit is None:
                keypoint_limit = auto_keypoint_limit
            if keypoint_limit_per_mpx is None:
                keypoint_limit_per_mpx = auto_keypoint_per_mpx
            if tiepoint_limit is None:
                tiepoint_limit = auto_tiepoint_limit

            print(f"根据{photo_count}张多光谱照片自动计算参数:")
            print(f"   关键点限制: {keypoint_limit:,} (自动)")
            print(f"   每MPX关键点: {keypoint_limit_per_mpx:,} (自动)")
            print(f"   连接点限制: {tiepoint_limit:,} (自动)")

        print(f"开始匹配 {len(chunk.cameras)} 张多光谱照片...")
        from Metashape_Workflow.param_report import print_param_block

        print_param_block(
            "照片匹配参数设置 (vs Metashape GUI默认)",
            [
                ("downscale", downscale, 1, "GUI对齐精度默认 High=1; 签名默认已对齐, 管线显式传1"),
                ("generic_preselection", generic_preselection, True),
                ("reference_preselection", reference_preselection, True),
                ("guided_matching", guided_matching, False),
                ("filter_mask", filter_mask, False, "GUI: 将掩膜应用于=无"),
                ("mask_tiepoints", mask_tiepoints, False, "GUI: 将掩膜应用于=无"),
                ("filter_stationary_points", filter_stationary_points, False),
                ("keep_keypoints", keep_keypoints, False),
                ("reset_matches", reset_matches, False),
                ("keypoint_limit", keypoint_limit, 40000),
                ("keypoint_limit_per_mpx", keypoint_limit_per_mpx, 1000),
                ("tiepoint_limit", tiepoint_limit, 4000),
                ("workitem_size_cameras", workitem_size_cameras, None, "降低可减少峰值内存(Metashape 2.1+)"),
            ],
        )

        enabled_cameras = sum(1 for cam in chunk.cameras if cam.enabled)
        gps_cameras = sum(1 for cam in chunk.cameras if cam.reference.location)
        print(f"启用的照片数量: {enabled_cameras}，包含GPS信息的照片: {gps_cameras}")

        progress_callback = None
        if show_progress:
            progress_callback = create_progress_callback("照片匹配")

        print("正在执行多光谱照片匹配...")
        start_time = time.time()

        try:
            match_kwargs = {
                "downscale": downscale,
                "generic_preselection": generic_preselection,
                "reference_preselection": reference_preselection,
                "filter_mask": filter_mask,
                "mask_tiepoints": mask_tiepoints,
                "filter_stationary_points": filter_stationary_points,
                "keypoint_limit": keypoint_limit,
                "keypoint_limit_per_mpx": keypoint_limit_per_mpx,
                "tiepoint_limit": tiepoint_limit,
                "keep_keypoints": keep_keypoints,
                "guided_matching": guided_matching,
                "reset_matches": reset_matches,
            }
            if progress_callback is not None:
                match_kwargs["progress"] = progress_callback
            if workitem_size_cameras is not None:
                match_kwargs["workitem_size_cameras"] = workitem_size_cameras

            try:
                chunk.matchPhotos(**match_kwargs)
            except TypeError as exc:
                if workitem_size_cameras is None:
                    raise
                print(f"当前 Metashape 版本不支持 workitem_size_cameras，已忽略该参数: {exc}")
                match_kwargs.pop("workitem_size_cameras", None)
                chunk.matchPhotos(**match_kwargs)

            elapsed = time.time() - start_time
            minutes = int(elapsed // 60)
            seconds = int(elapsed % 60)
            if minutes > 0:
                final_time = f"{minutes}分{seconds:02d}秒"
            else:
                final_time = f"{seconds}秒"
            print(f"\nmatchPhotos调用完成，耗时: {final_time}")

        except Exception as match_error:
            print(f"\nmatchPhotos调用失败: {str(match_error)}")
            return False

        # 检查连接点
        if chunk.tie_points is not None:
            points = chunk.tie_points.points
            if points is not None:
                total_points = len(points)
                valid_points = sum(1 for point in points if point.valid)
                print(f"连接点数量: {valid_points}/{total_points} (有效/总计)")
        else:
            print("tie_points 对象未创建")

        print("多光谱照片匹配流程完成")
        return True

    except Exception as e:
        print(f"\n匹配多光谱照片时发生错误: {str(e)}")
        return False
