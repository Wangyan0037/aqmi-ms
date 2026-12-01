import Metashape
import time
import sys

def create_progress_callback(operation_name="照片匹配"):
    """
    创建进度回调函数

    Args:
        operation_name: 操作名称，用于显示

    Returns:
        progress_callback: 进度回调函数
    """
    start_time = time.time()

    def progress_callback(progress):
        """
        进度回调函数

        Args:
            progress: 进度值 (0-100)
        """
        current_time = time.time()
        elapsed = current_time - start_time



        # 格式化时间显示
        def format_time(seconds):
            if seconds < 0:
                return "0秒"
            elif seconds < 60:
                return f"{seconds:.0f}秒"
            elif seconds < 3600:
                minutes = int(seconds // 60)
                secs = int(seconds % 60)
                return f"{seconds}分{secs:02d}秒"
            else:
                hours = int(seconds // 3600)
                minutes = int((seconds % 3600) // 60)
                return f"{hours}小时{minutes}分"

        # 显示进度条 - 使用正确的进度值 (0-100)
        bar_length = 30
        progress_percent = progress / 100   # 转换为0-100范围
        filled_length = int(bar_length * progress_percent)
        bar = '█' * filled_length + '░' * (bar_length - filled_length)

        # 清除当前行并显示进度（显示原始值和百分比）
        sys.stdout.write(f'\r{operation_name}: [{bar}]  ({progress:6.2f}%) | '
                        f'已用时间: {format_time(elapsed)}')
        sys.stdout.flush()

        # 如果完成，换行
        if progress >= 100:
            print()  # 换行

    return progress_callback

def calculate_dynamic_limits(photo_count, downscale=4):
    """
    根据照片数量和精度等级动态计算关键点和连接点限制

    Args:
        photo_count: 照片数量
        downscale: 图像对齐精度 (0=最高, 1=高, 2=中等, 4=低, 8=最低)

    Returns:
        tuple: (keypoint_limit, keypoint_limit_per_mpx, tiepoint_limit)
    """
    # 基础参数（基于中等质量）
    base_keypoint_limit = 80000
    base_keypoint_per_mpx = 1200
    base_tiepoint_limit = 8000

    # 根据照片数量调整
    if photo_count <= 100:
        # 小项目：减少限制以加快处理
        photo_factor = 0.8
    elif photo_count <= 500:
        # 中小项目：标准限制
        photo_factor = 1.2
    elif photo_count <= 1000:
        # 中项目：适当增加限制
        photo_factor = 1.8
    elif photo_count <= 2000:
        # 大项目：显著增加限制
        photo_factor = 2.1
    else:
        # 超大项目：大幅增加限制
        photo_factor = 2.8

    # 根据精度等级调整
    if downscale == 0:  # 最高精度
        quality_factor = 2.0
    elif downscale == 1:  # 高精度
        quality_factor = 1.5
    elif downscale == 2:  # 中等精度
        quality_factor = 1.0
    elif downscale == 4:  # 低精度
        quality_factor = 0.8
    else:  # 最低精度
        quality_factor = 0.6

    # 计算最终限制值
    keypoint_limit = int(base_keypoint_limit * photo_factor * quality_factor)
    keypoint_limit_per_mpx = int(base_keypoint_per_mpx * quality_factor)
    tiepoint_limit = int(base_tiepoint_limit * photo_factor * quality_factor)

    # 设置合理的上下限
    keypoint_limit = max(30000, min(300000, keypoint_limit))
    tiepoint_limit = max(2000, min(30000, tiepoint_limit))

    return keypoint_limit, keypoint_limit_per_mpx, tiepoint_limit

def match_photos(chunk, downscale=1, generic_preselection=True, reference_preselection=True,
                 filter_mask=False, mask_tiepoints=False, filter_stationary_points=False,
                 keypoint_limit=40000, keypoint_limit_per_mpx=1000, tiepoint_limit=4000,
                 keep_keypoints=False, guided_matching=False, reset_matches=False,
                 workitem_size_cameras=None, show_progress=False):
    """
    匹配照片，寻找特征点并建立匹配关系

    缺省值对齐 Metashape GUI 默认: High 精度、关键点 40000(1000/MPx)、
    连接点 4000、不排除静止点; 传 None 可回退按照片数动态计算。

    Args:
        chunk: Metashape.Chunk 对象
        downscale: 图像对齐精度 (0=最高, 1=高, 2=中等, 4=低, 8=最低)
        generic_preselection: 是否启用通用预选择
        reference_preselection: 是否启用参考预选择
        filter_mask: 是否按掩码过滤点
        mask_tiepoints: 是否对连接点应用掩码过滤
        filter_stationary_points: 是否排除在图像间静止的连接点
        keypoint_limit: 关键点限制（None表示自动计算）
        keypoint_limit_per_mpx: 每百万像素的关键点限制（None表示自动计算）
        tiepoint_limit: 连接点限制（None表示自动计算）
        keep_keypoints: 是否在项目中存储关键点
        guided_matching: 是否启用引导图像匹配
        reset_matches: 是否重置当前匹配
        workitem_size_cameras: 匹配单任务相机数上限 (Metashape 2.1+);
            None 表示使用 Metashape 默认; 不支持该参数的版本自动忽略
        show_progress: 是否显示进度条

    Returns:
        bool: 匹配是否成功
    """
    try:
        if len(chunk.cameras) == 0:
            print("错误: 没有找到相机/照片，请先导入照片")
            return False

        # 动态计算限制参数
        if keypoint_limit is None or keypoint_limit_per_mpx is None or tiepoint_limit is None:
            photo_count = len(chunk.cameras)
            auto_keypoint_limit, auto_keypoint_per_mpx, auto_tiepoint_limit = calculate_dynamic_limits(photo_count, downscale)

            if keypoint_limit is None:
                keypoint_limit = auto_keypoint_limit
            if keypoint_limit_per_mpx is None:
                keypoint_limit_per_mpx = auto_keypoint_per_mpx
            if tiepoint_limit is None:
                tiepoint_limit = auto_tiepoint_limit

            print(f"根据{photo_count}张照片自动计算参数:")
            print(f"   关键点限制: {keypoint_limit:,} (自动)")
            print(f"   每MPX关键点: {keypoint_limit_per_mpx:,} (自动)")
            print(f"   连接点限制: {tiepoint_limit:,} (自动)")
        else:
            print(f"使用手动指定参数:")
            print(f"   关键点限制: {keypoint_limit:,}")
            print(f"   每MPX关键点: {keypoint_limit_per_mpx:,}")
            print(f"   连接点限制: {tiepoint_limit:,}")

        print(f"开始匹配 {len(chunk.cameras)} 张照片...")
        print(f"参数设置: downscale={downscale}, generic_preselection={generic_preselection}, reference_preselection={reference_preselection}")

        # 检查照片状态
        enabled_cameras = sum(1 for cam in chunk.cameras if cam.enabled)

        # 检查是否有GPS信息
        gps_cameras = sum(1 for cam in chunk.cameras if cam.reference.location)
        
        print(f"启用的照片数量: {enabled_cameras}，包含GPS信息的照片: {gps_cameras}")

        # 创建进度回调函数
        progress_callback = None
        if show_progress:
            progress_callback = create_progress_callback("照片匹配")

        # 执行照片匹配
        print("正在执行照片匹配...")
        start_time = time.time()

        try:
            # 调用matchPhotos，传入进度回调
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
                # Metashape < 2.1 不支持 workitem_size_cameras, 降级重试
                if workitem_size_cameras is None:
                    raise
                print(f"当前 Metashape 版本不支持 workitem_size_cameras，已忽略该参数: {exc}")
                match_kwargs.pop("workitem_size_cameras", None)
                chunk.matchPhotos(**match_kwargs)

            # 显示最终时间
            elapsed = time.time() - start_time
            minutes = int(elapsed // 60)
            seconds = int(elapsed % 60)
            if minutes > 0:
                final_time = f"{minutes}分{seconds:02d}秒"
            else:
                final_time = f"{seconds}秒"

            print(f"\n matchPhotos调用完成，耗时: {final_time}")

        except Exception as match_error:
            elapsed = time.time() - start_time
            minutes = int(elapsed // 60)
            seconds = int(elapsed % 60)
            if minutes > 0:
                final_time = f"{minutes}分{seconds:02d}秒"
            else:
                final_time = f"{seconds}秒"

            print(f"\n matchPhotos调用失败，耗时: {final_time}")
            print(f"错误信息: {str(match_error)}")
            return False


        if chunk.tie_points is not None and chunk.tie_points.points is not None:
            points = chunk.tie_points.points
            total_points = len(points)
            valid_points = sum(1 for point in points if point.valid)
            print(f"连接点数量: {valid_points}/{total_points} (有效/总计)")

        # matchPhotos()调用成功就认为匹配成功
        # 实际的连接点数据会在控制台输出中显示
        print("照片匹配流程完成，连接点数据已生成")
        return True

    except Exception as e:
        print(f"\n 匹配照片时发生错误: {str(e)}")
        return False
