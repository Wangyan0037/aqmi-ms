import Metashape
import time
import sys

def create_progress_callback(operation_name="点云生成"):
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
                return f"{minutes}分{secs:02d}秒"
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

def build_point_cloud(chunk, source_data=Metashape.DepthMapsData, point_colors=True,
                      points_spacing=0.1, show_progress=False):
    """
    生成点云

    Args:
        chunk: Metashape.Chunk 对象
        source_data: 点云数据源类型
        point_colors: 是否启用点颜色计算
        points_spacing: 期望的点间距（米），0.1为GUI/API默认精度
        show_progress: 是否显示进度条
    
    Returns:
        bool: 点云生成是否成功
    """
    try:
        if len(chunk.cameras) == 0:
            print("错误: 没有找到相机/照片，请先导入照片")
            return False
        
        # 检查深度图状态
        if not chunk.depth_maps:
            print("错误: 没有深度图，请先生成深度图")
            return False
        
        print(f"开始生成点云...")
        
        start_time = time.time()
        
        # 创建进度回调函数
        progress_callback = None
        if show_progress:
            progress_callback = create_progress_callback("点云生成")
        
        # 执行点云生成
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
            
            # 显示最终时间
            elapsed = time.time() - start_time
            minutes = int(elapsed // 60)
            seconds = int(elapsed % 60)
            if minutes > 0:
                final_time = f"{minutes}分{seconds:02d}秒"
            else:
                final_time = f"{seconds}秒"
            
            print(f"\n 点云生成完成，耗时: {final_time}")
            return True
                
        except Exception as build_error:
            elapsed = time.time() - start_time
            minutes = int(elapsed // 60)
            seconds = int(elapsed % 60)
            if minutes > 0:
                final_time = f"{minutes}分{seconds:02d}秒"
            else:
                final_time = f"{seconds}秒"
            
            print(f"\n 点云生成失败，耗时: {final_time}")
            print(f"错误信息: {str(build_error)}")
            return False
        
    except Exception as e:
        print(f"\n 生成点云时发生错误: {str(e)}")
        return False 