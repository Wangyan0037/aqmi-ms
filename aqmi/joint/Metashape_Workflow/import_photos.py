import Metashape
import io
import os
import re
import struct
import sys
import time
import xml.etree.ElementTree as ET

from aqmi.constant import DJI_MS_BAND_PATTERN as _MS_BAND_PATTERN, DJI_RGB_PATTERN as _DJI_RGB_PATTERN

# DJI M3M 多光谱波段命名与 DJI 可见光命名模式统一定义在 aqmi/constant.py
# (上方 import 别名为本模块历史名), 可见光流程应跳过的子目录名:
_SKIP_DIR_NAMES = {"rgb", "result", "results", "output", "outputs", "tmp", "temp"}

# RTK 精度地板：原始 RTK 精度（~1cm）对单航线飞行几何来说过紧。
# 照片数越少、几何越弱，需要越宽松的约束。
# 15 张以上（如 80m 架次 16 张）可用较紧约束；
# 少于 15 张（如 120m 架次 11 张）必须放宽，否则 DEM 扭曲。
def _get_accuracy_floor(photo_count):
    # 精度在 alignCameras 之后才写入，几何已稳定，可用接近原始 RTK 的紧约束
    if photo_count >= 15:
        return (0.05, 0.10)   # (xy, z) 米 — 接近原始 RTK 精度
    elif photo_count >= 10:
        return (0.10, 0.30)   # (xy, z) 米
    else:
        return (0.30, 0.60)   # (xy, z) 米

# 非 RTK 相机的保守精度（DJI M3M 单点定位 ~3-5m）
_FALLBACK_XY_ACCURACY = 5.0
_FALLBACK_Z_ACCURACY = 10.0

# XMP 数据在 JPEG APP1 段中的标识头
_XMP_HEADER = b"http://ns.adobe.com/xap/1.0/\x00"


def _extract_xmp_from_jpeg(jpeg_path):
    """从 JPEG 文件的 APP1 段中提取 XMP 字节（纯标准库，无外部依赖）。

    Args:
        jpeg_path: JPEG 文件路径

    Returns:
        bytes | None: XMP 数据字节，未找到则返回 None
    """
    try:
        with open(jpeg_path, "rb") as f:
            if f.read(2) != b"\xff\xd8":  # SOI 标记
                return None
            while True:
                marker = f.read(2)
                if len(marker) < 2 or marker[0] != 0xFF:
                    return None
                # 跳过填充字节 0xFF
                while marker[1] == 0xFF:
                    marker = b"\xff" + f.read(1)
                mtype = marker[1]
                # 独立标记（无长度段）
                if mtype in (0xD8, 0xD9):
                    continue
                if mtype == 0xDA:  # SOS，图像数据开始，之后无 XMP
                    return None
                # 读取段长度（含长度字段本身 2 字节）
                seg_len = struct.unpack(">H", f.read(2))[0]
                if seg_len < 2:
                    return None
                seg_data = f.read(seg_len - 2)
                # APP1 且以 XMP 头开头
                if mtype == 0xE1 and seg_data.startswith(_XMP_HEADER):
                    return seg_data[len(_XMP_HEADER):]
    except Exception:
        pass
    return None


def _parse_xmp_namespaces(xmp_bytes):
    """解析 XMP 命名空间 URI → 前缀 映射。"""
    ns_map = {}
    try:
        for _, node in ET.iterparse(io.BytesIO(xmp_bytes), events=["start-ns"]):
            prefix, uri = node
            ns_map[uri] = prefix
    except Exception:
        pass
    return ns_map


def _read_dji_rtk_accuracy(photo_path):
    """从 DJI 照片 XMP 中读取 RTK 标准差（米）。

    与 ODM 相同做法：解析 XMP XML 提取 drone-dji:RtkStdLon/Lat/Hgt，
    不依赖 PIL 或 exiftool，纯标准库实现。

    Returns:
        tuple[float, float, float] | None: (std_lon, std_lat, std_hgt) 或 None（读取失败）
    """
    try:
        xmp_bytes = _extract_xmp_from_jpeg(photo_path)
        if not xmp_bytes:
            return None

        ns_map = _parse_xmp_namespaces(xmp_bytes)
        uri_to_prefix = {uri: prefix for uri, prefix in ns_map.items()}

        xmp_str = xmp_bytes.decode("utf-8", errors="replace")
        root = ET.fromstring(xmp_str)

        values = {}
        for desc in root.iter():
            if "Description" not in desc.tag:
                continue
            # 提取属性（RtkStdLon 等是 drone-dji:Description 的属性）
            for attr, value in desc.attrib.items():
                if "}" in attr and attr.startswith("{"):
                    uri, local_name = attr[1:].split("}", 1)
                    prefix = uri_to_prefix.get(uri, uri.rstrip("/").rsplit("/", 1)[-1])
                    key = f"{prefix}:{local_name}" if prefix else local_name
                else:
                    key = attr
                values[key] = value

        std_lon = values.get("drone-dji:RtkStdLon")
        std_lat = values.get("drone-dji:RtkStdLat")
        std_hgt = values.get("drone-dji:RtkStdHgt")

        std_lon = float(std_lon) if std_lon else None
        std_lat = float(std_lat) if std_lat else None
        std_hgt = float(std_hgt) if std_hgt else None

        if std_lon is not None and std_lat is not None and std_lon > 0 and std_lat > 0:
            return (std_lon, std_lat, std_hgt or 0.05)
    except Exception:
        pass
    return None


def apply_camera_accuracy(chunk):
    """逐相机设置 GPS 参考精度，确保光束法平差有正确的约束。

    Metashape 的 load_xmp_accuracy 可能不识别 DJI 私有 XMP 标签
    (drone-dji:RtkStdLon/Lat/Hgt)，因此显式从原始照片读取并设置。
    """
    # 统计有 GPS 的照片数，据此决定精度地板
    gps_cameras = [c for c in chunk.cameras if c.reference.location]
    photo_count = len(gps_cameras)
    min_xy, min_z = _get_accuracy_floor(photo_count)

    cameras_updated = 0
    rtk_cameras = 0
    fallback_cameras = 0

    for camera in chunk.cameras:
        if not camera.reference.location:
            continue

        # 确保 GPS 参考在优化中启用（load_reference=True 默认已启用，此处兜底）
        if not camera.reference.enabled:
            camera.reference.enabled = True
        if not camera.reference.location_enabled:
            camera.reference.location_enabled = True

        # 检查是否已有精度值（load_xmp_accuracy=True 可能已正确加载）
        existing_acc = camera.reference.location_accuracy
        if existing_acc is not None and existing_acc.x > 0 and existing_acc.x < min_xy:
            # 已有精度值比地板更紧，保留（Metashape 内部已正确处理）
            rtk_cameras += 1
            cameras_updated += 1
            continue

        # 从原始照片 XMP 读取 DJI RTK 精度（纯标准库解析）
        photo_path = camera.photo.path if hasattr(camera, "photo") and camera.photo else None
        rtk_acc = _read_dji_rtk_accuracy(photo_path) if photo_path else None

        if rtk_acc is not None:
            xy = max(rtk_acc[0], rtk_acc[1], min_xy)
            z = max(rtk_acc[2] or min_z, min_z)
            camera.reference.location_accuracy = Metashape.Vector([xy, xy, z])
            rtk_cameras += 1
        else:
            # 无 RTK 数据时使用保守估计
            camera.reference.location_accuracy = Metashape.Vector(
                [max(_FALLBACK_XY_ACCURACY, min_xy),
                 max(_FALLBACK_XY_ACCURACY, min_xy),
                 max(_FALLBACK_Z_ACCURACY, min_z)]
            )
            fallback_cameras += 1
        cameras_updated += 1

    if cameras_updated > 0:
        avg_xy = sum(
            c.reference.location_accuracy.x
            for c in chunk.cameras if c.reference.location and c.reference.location_accuracy
        ) / max(cameras_updated, 1)
        avg_z = sum(
            c.reference.location_accuracy.z
            for c in chunk.cameras if c.reference.location and c.reference.location_accuracy
        ) / max(cameras_updated, 1)
        print(f"已设置相机GPS精度: {cameras_updated}台 (共{photo_count}张GPS照片), "
              f"地板 XY={min_xy:.1f}m Z={min_z:.1f}m, 平均 XY={avg_xy:.3f}m Z={avg_z:.3f}m")
        if fallback_cameras > 0:
            print(f"  其中 RTK={rtk_cameras}, 保守值={fallback_cameras}")
    else:
        print("警告: 未设置任何相机GPS精度 — 光束法平差约束可能不足")


def _is_multispectral_band_file(filename):
    """判断是否为 DJI M3M 多光谱单波段文件，可见光流程应排除。"""
    return bool(_MS_BAND_PATTERN.search(filename))


def _is_dji_rgb_file(filename):
    """判断是否为 DJI 可见光相机文件（*_D.JPG）。"""
    return bool(_DJI_RGB_PATTERN.search(filename))

def create_progress_callback(operation_name="照片导入"):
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
        progress_percent = progress/100   # 转换为0-100范围
        filled_length = int(bar_length * progress_percent)
        bar = '█' * filled_length + '░' * (bar_length - filled_length)
        
        # 构建进度行并确保固定长度，避免闪烁和换行
        progress_line = f'{operation_name}: [{bar}]  ({progress:6.2f}%) | 已用时间: {format_time(elapsed)}'
        
        # 使用固定长度，避免行长度变化导致的闪烁
        progress_line = progress_line.ljust(120)
        
        # 清除当前行并显示进度
        sys.stdout.write(f'\r{progress_line}')
        sys.stdout.flush()
        
        # 如果完成，换行
        if progress >= 100:
            print()  # 换行
    
    return progress_callback

def import_photos(chunk, photo_folder_path, layout=None, group=None,
                  strip_extensions=True, load_reference=True, load_xmp_calibration=True,
                  load_xmp_orientation=True, load_xmp_accuracy=True, load_xmp_antenna=True,
                  load_rpc_txt=False, show_progress=False):
    """
    导入文件夹中的照片到 Metashape chunk
    
    Args:
        chunk: Metashape.Chunk 对象
        photo_folder_path: 包含照片的文件夹路径
        layout: 图像布局 (Metashape.ImageLayout)
        group: 相机组键值
        strip_extensions: 是否从相机标签中去除文件扩展名
        load_reference: 是否加载参考坐标
        load_xmp_calibration: 是否从XMP元数据加载标定
        load_xmp_orientation: 是否从XMP元数据加载方向
        load_xmp_accuracy: 是否从XMP元数据加载精度
        load_xmp_antenna: 是否从XMP元数据加载GNSS/INS偏移
        load_rpc_txt: 是否从辅助TXT文件加载卫星RPC数据
        show_progress: 是否显示进度条
    
    Returns:
        bool: 导入是否成功
    """
    try:
        if not os.path.exists(photo_folder_path):
            print(f"错误: 文件夹路径不存在: {photo_folder_path}")
            return False
        
        # 获取文件夹中的图像文件（包括子文件夹）
        # 可见光流程优先按 DJI *_D.JPG 命名识别可见光照片，排除多光谱单波段 TIFF
        image_extensions = ['.jpg', '.jpeg', '.png', '.tif', '.tiff', '.bmp']
        candidate_files = []   # 通过扩展名 + 非多光谱过滤的全部候选
        dji_rgb_files = []     # 其中命名符合 *_D.JPG 的 DJI 可见光照片
        skipped_ms = 0

        # 递归搜索所有子文件夹
        for root, dirs, files in os.walk(photo_folder_path):
            # 跳过非原始数据目录
            dirs[:] = [d for d in dirs if d.lower() not in _SKIP_DIR_NAMES]
            for file in files:
                if not any(file.lower().endswith(ext) for ext in image_extensions):
                    continue
                # 排除多光谱单波段文件（DJI M3M: *_MS_G.TIF 等）
                if _is_multispectral_band_file(file):
                    skipped_ms += 1
                    continue
                path = os.path.join(root, file)
                candidate_files.append(path)
                # 标记 DJI 可见光文件（*_D.JPG）
                if _is_dji_rgb_file(file):
                    dji_rgb_files.append(path)

        # 决策：优先 DJI 可见光；若目录无 _D.JPG 则回退导入全部候选
        if dji_rgb_files:
            photo_list = dji_rgb_files
            skipped_other = len(candidate_files) - len(dji_rgb_files)
        else:
            photo_list = candidate_files
            skipped_other = 0

        if not photo_list:
            print(f"错误: 在文件夹中未找到图像文件: {photo_folder_path}")
            return False

        if dji_rgb_files:
            print(f"识别到 {len(photo_list)} 张 DJI 可见光照片（*_D.JPG）", end="")
        else:
            print(f"未发现 *_D.JPG 命名文件，回退导入 {len(photo_list)} 张候选可见光照片", end="")
        if skipped_ms:
            print(f"（已自动跳过 {skipped_ms} 个多光谱单波段文件）", end="")
        if skipped_other:
            print(f"（已忽略 {skipped_other} 个非 _D 命名文件）", end="")
        print()

        # 显示搜索的子文件夹信息（简化版）
        folders_found = set()
        for photo_path in photo_list:
            folder = os.path.dirname(photo_path)
            folders_found.add(folder)

        if len(folders_found) > 1:
            print(f"在 {len(folders_found)} 个子文件夹中找到照片")
        
        print(f"参数设置: strip_extensions={strip_extensions}, load_reference={load_reference}")
        print(f"XMP设置: calibration={load_xmp_calibration}, orientation={load_xmp_orientation}, accuracy={load_xmp_accuracy}")
        
        # 创建进度回调函数
        progress_callback = None
        if show_progress:
            progress_callback = create_progress_callback("照片导入")
        
        # 批量导入照片: 组装完整参数单次调用; 老版本 Metashape 不认识个别
        # kwargs 时(TypeError) 降级为最小参数重试 —— 不会用相同参数原样重试,
        # 避免首次部分导入成功后叠加重复相机
        add_photos_kwargs = {
            "filenames": photo_list,
            "strip_extensions": strip_extensions,
            "load_reference": load_reference,
            "load_xmp_calibration": load_xmp_calibration,
            "load_xmp_orientation": load_xmp_orientation,
            "load_xmp_accuracy": load_xmp_accuracy,
            "load_xmp_antenna": load_xmp_antenna,
            "load_rpc_txt": load_rpc_txt,
        }
        if progress_callback:
            add_photos_kwargs["progress"] = progress_callback

        try:
            chunk.addPhotos(**add_photos_kwargs)
        except TypeError as e:
            print(f"完整参数导入不被支持({e})，降级为最小参数导入")
            chunk.addPhotos(photo_list)
        
        print(f"成功导入 {len(chunk.cameras)} 张照片")

        # 显示导入的照片信息
        enabled_cameras = sum(1 for camera in chunk.cameras if camera.enabled)
        print(f"启用的相机: {enabled_cameras}/{len(chunk.cameras)}")

        # GPS 精度不再在导入阶段设置（过早约束会导致单航线场景扭曲），
        # 改为在 align_cameras 之后、optimize_cameras 之前由 pipeline 调用。

        return True
        
    except Exception as e:
        print(f"导入照片时发生错误: {str(e)}")
        return False 