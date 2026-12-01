import Metashape
import time
import sys

def create_progress_callback(operation_name="深度图生成"):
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
        
        def format_time(seconds):
            if seconds < 0: return "0秒"
            elif seconds < 60: return f"{seconds:.0f}秒"
            elif seconds < 3600: return f"{int(seconds // 60)}分{int(seconds % 60):02d}秒"
            else: return f"{int(seconds // 3600)}小时{int((seconds % 3600) // 60)}分"
        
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



def build_depth_maps(chunk, downscale=4, filter_mode=Metashape.AggressiveFiltering,
                     workitem_size_cameras=None, show_progress=False):
    """
    生成深度图

    Args:
        chunk: Metashape.Chunk 对象
        downscale: 深度图质量 (1=超高, 2=高, 4=中等, 8=低, 16=最低)
        filter_mode: 深度图过滤模式
        workitem_size_cameras: 深度图单任务相机数上限 (Metashape 2.1+);
            None 表示使用 Metashape 默认; 不支持该参数的版本自动忽略
        show_progress: 是否显示进度条

    Returns:
        bool: 深度图生成是否成功
    """
    try:
        if len(chunk.cameras) == 0:
            print("错误: 没有找到相机/照片，请先导入照片")
            return False
        
        # 检查相机对齐状态
        aligned_cameras = sum(1 for camera in chunk.cameras if camera.transform)
        if aligned_cameras == 0:
            print("错误: 没有相机被对齐，请先执行相机对齐")
            return False
        
        print(f"开始生成深度图...")
        print(f"参数设置: downscale={downscale}, filter_mode={filter_mode}")
        print(f"对齐的相机数量: {aligned_cameras}/{len(chunk.cameras)}")
        
        start_time = time.time()
        
        # 创建进度回调函数
        progress_callback = None
        if show_progress:
            progress_callback = create_progress_callback("深度图生成")
        
        # 执行深度图生成
        build_kwargs = {"downscale": downscale, "filter_mode": filter_mode}
        if progress_callback:
            build_kwargs["progress"] = progress_callback
        if workitem_size_cameras is not None:
            build_kwargs["workitem_size_cameras"] = workitem_size_cameras

        try:
            try:
                chunk.buildDepthMaps(**build_kwargs)
            except TypeError as exc:
                # Metashape < 2.1 不支持 workitem_size_cameras, 降级重试
                if workitem_size_cameras is None:
                    raise
                print(f"当前 Metashape 版本不支持 workitem_size_cameras，已忽略该参数: {exc}")
                build_kwargs.pop("workitem_size_cameras", None)
                chunk.buildDepthMaps(**build_kwargs)
            
            # 显示最终时间
            elapsed = time.time() - start_time
            minutes = int(elapsed // 60)
            seconds = int(elapsed % 60)
            if minutes > 0:
                final_time = f"{minutes}分{seconds:02d}秒"
            else:
                final_time = f"{seconds}秒"
            
            print(f"\n 深度图生成完成，耗时: {final_time}")
            print(f"使用质量: downscale={downscale}，过滤模式: {filter_mode}")
            return True
        except Exception as build_error:
            elapsed = time.time() - start_time
            minutes = int(elapsed // 60)
            seconds = int(elapsed % 60)
            if minutes > 0:
                final_time = f"{minutes}分{seconds:02d}秒"
            else:
                final_time = f"{seconds}秒"
            
            print(f"\n 深度图生成失败，耗时: {final_time}")
            print(f"错误信息: {str(build_error)}")
            return False
        
    except Exception as e:
        print(f"\n 生成深度图时发生错误: {str(e)}")
        return False 