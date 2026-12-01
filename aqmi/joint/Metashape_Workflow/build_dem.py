import Metashape
import time
import sys

def create_progress_callback(operation_name="DEM生成"):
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

def build_dem(chunk, source_data=Metashape.PointCloudData, resolution=None, projection=None, show_progress=False):
    """
    生成DEM
    
    Args:
        chunk: Metashape.Chunk 对象
        source_data: 数据源 (PointCloudData)
        resolution: 输出分辨率（米）。None表示使用Metashape自动估算的默认分辨率
        projection: 输出投影，None表示使用Metashape默认投影
        show_progress: 是否显示进度条
    
    Returns:
        bool: DEM生成是否成功
    """
    try:
        if len(chunk.cameras) == 0:
            print("错误: 没有找到相机/照片，请先导入照片")
            return False
        
        # 检查点云状态
        if not chunk.point_cloud:
            print("错误: 没有点云，请先生成点云")
            return False
        
        # 检查点云是否为空 (Metashape 2.x: 用 point_count, points 属性已移除)
        try:
            if getattr(chunk.point_cloud, "point_count", None) == 0:
                print("错误: 点云为空，请检查点云生成质量")
                return False
        except:
            print("警告: 无法检查点云详细状态，继续执行...")
        
        print(f"开始生成DEM...")
        if resolution is None:
            print(f"参数设置: source_data={source_data}, resolution=自动")
        else:
            print(f"参数设置: source_data={source_data}, resolution={resolution}")
        if projection is not None:
            print(f"输出投影: {projection.crs}")
        
        start_time = time.time()
        
        # 创建进度回调函数
        progress_callback = None
        if show_progress:
            progress_callback = create_progress_callback("DEM生成")
        
        # 执行DEM生成
        try:
            build_kwargs = {
                "source_data": source_data,
            }
            if resolution is not None:
                build_kwargs["resolution"] = resolution
            if projection is not None:
                build_kwargs["projection"] = projection
            if progress_callback:
                build_kwargs["progress"] = progress_callback

            chunk.buildDem(**build_kwargs)
            
            # 显示最终时间
            elapsed = time.time() - start_time
            minutes = int(elapsed // 60)
            seconds = int(elapsed % 60)
            if minutes > 0:
                final_time = f"{minutes}分{seconds:02d}秒"
            else:
                final_time = f"{seconds}秒"
            
            print(f"\n DEM生成完成，耗时: {final_time}")
            return True
                
        except Exception as build_error:
            elapsed = time.time() - start_time
            minutes = int(elapsed // 60)
            seconds = int(elapsed % 60)
            if minutes > 0:
                final_time = f"{minutes}分{seconds:02d}秒"
            else:
                final_time = f"{seconds}秒"
            
            print(f"\n DEM生成失败，耗时: {final_time}")
            print(f"错误信息: {str(build_error)}")
            return False
        
    except Exception as e:
        print(f"\n 生成DEM时发生错误: {str(e)}")
        return False 
