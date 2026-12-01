import Metashape
import os
import re
import sys
import time


def create_progress_callback(operation_name="Import photos"):
    """Create a Metashape progress callback."""
    start_time = time.time()

    def progress_callback(progress):
        current_time = time.time()
        elapsed = current_time - start_time

        def format_time(seconds):
            if seconds < 0:
                return "0s"
            if seconds < 60:
                return f"{seconds:.0f}s"
            if seconds < 3600:
                minutes = int(seconds // 60)
                secs = int(seconds % 60)
                return f"{minutes}m{secs:02d}s"
            hours = int(seconds // 3600)
            minutes = int((seconds % 3600) // 60)
            return f"{hours}h{minutes}m"

        bar_length = 30
        progress_percent = progress / 100
        filled_length = int(bar_length * progress_percent)
        bar = "#" * filled_length + "-" * (bar_length - filled_length)
        progress_line = (
            f"{operation_name}: [{bar}] ({progress:6.2f}%) | elapsed: {format_time(elapsed)}"
        )
        sys.stdout.write("\r" + progress_line.ljust(120))
        sys.stdout.flush()

        if progress >= 100:
            print()

    return progress_callback


REFLECTANCE_IMAGE_EXTENSIONS = [".tif", ".tiff", ".dng"]

DJI_M3M_MS_PATTERN = re.compile(
    r"^(?P<prefix>.+)_MS_(?P<band>G|R|RE|NIR)\.(?:tif|tiff)$",
    re.IGNORECASE,
)
DJI_M3M_BAND_ORDER = ("G", "R", "RE", "NIR")

# 无 RTK 数据时的保守 GPS 精度（米），与可见光管线 aqmi/joint/Metashape_Workflow 一致
_FALLBACK_XY_ACCURACY = 5.0
_FALLBACK_Z_ACCURACY = 10.0


SKIP_INPUT_DIR_NAMES = {"rgb", "result", "results", "output", "outputs", "tmp", "temp"}


def _collect_image_paths(photo_folder_path):
    photo_list = []
    skipped_dirs = 0
    skipped_candidates = []
    for root, dirs, files in os.walk(photo_folder_path):
        dirs[:] = [d for d in dirs if d.lower() not in SKIP_INPUT_DIR_NAMES]
        skipped_dirs += len([d for d in dirs if d.lower() in SKIP_INPUT_DIR_NAMES])
        for file in files:
            ext = os.path.splitext(file)[1].lower()
            if ext not in REFLECTANCE_IMAGE_EXTENSIONS:
                continue

            full_path = os.path.join(root, file)
            if not DJI_M3M_MS_PATTERN.match(file):
                # 非 DJI M3M 四波段命名(*_MS_G/R/RE/NIR.tif)不会被导入;
                # 记录并警告, 避免其它机型数据被静默丢弃
                if len(skipped_candidates) < 5:
                    skipped_candidates.append(file)
                continue

            photo_list.append(full_path)

    if skipped_dirs:
        print(f"Skipped {skipped_dirs} non-raw input directories")
    if skipped_candidates:
        print(f"WARNING: {len(skipped_candidates)} 个候选影像不匹配 DJI M3M 多光谱命名"
              f"(*_MS_G/R/RE/NIR.tif), 已跳过(仅支持 M3M): {skipped_candidates}")
    return sorted(photo_list)


def _build_dji_m3m_filegroups(photo_list):
    groups = {}
    path_prefixes = {}
    for path in photo_list:
        match = DJI_M3M_MS_PATTERN.match(os.path.basename(path))
        if not match:
            continue
        prefix = os.path.join(os.path.dirname(path), match.group("prefix"))
        path_prefixes[path] = prefix
        groups.setdefault(prefix, {})[match.group("band").upper()] = path

    complete = []
    for prefix, band_paths in groups.items():
        if all(band in band_paths for band in DJI_M3M_BAND_ORDER):
            complete.append((prefix, band_paths))

    if not complete:
        return photo_list, None

    complete_prefixes = {prefix for prefix, _ in complete}
    grouped_paths = []
    filegroups = []
    for _, band_paths in sorted(complete):
        for band in DJI_M3M_BAND_ORDER:
            grouped_paths.append(band_paths[band])
        filegroups.append(len(DJI_M3M_BAND_ORDER))

    leftovers = [
        path for path in photo_list
        if path_prefixes.get(path) not in complete_prefixes
    ]
    if leftovers:
        print(f"Warning: skipped {len(leftovers)} multispectral files without complete DJI M3M band groups")

    return grouped_paths, filegroups


def _add_photos(chunk, photo_list, layout, filegroups, strip_extensions, load_reference,
                load_xmp_calibration, load_xmp_orientation, load_xmp_accuracy,
                load_xmp_antenna, load_rpc_txt, progress_callback):
    kwargs = {
        "filenames": photo_list,
        "strip_extensions": strip_extensions,
        "load_reference": load_reference,
        "load_xmp_calibration": load_xmp_calibration,
        "load_xmp_orientation": load_xmp_orientation,
        "load_xmp_accuracy": load_xmp_accuracy,
        "load_xmp_antenna": load_xmp_antenna,
        "load_rpc_txt": load_rpc_txt,
    }
    if layout is not None:
        kwargs["layout"] = layout
    if filegroups:
        kwargs["filegroups"] = filegroups
    if progress_callback:
        kwargs["progress"] = progress_callback

    try:
        chunk.addPhotos(**kwargs)
        return
    except TypeError as exc:
        print(f"Full addPhotos parameters are not supported by this Metashape version, retrying with compatible arguments: {exc}")

    fallback_kwargs = {"filenames": photo_list}
    if layout is not None:
        fallback_kwargs["layout"] = layout
    if filegroups:
        fallback_kwargs["filegroups"] = filegroups
    chunk.addPhotos(**fallback_kwargs)


def import_photos(chunk, photo_folder_path, layout=None, group=None,
                  strip_extensions=True, load_reference=True, load_xmp_calibration=True,
                  load_xmp_orientation=True, load_xmp_accuracy=True, load_xmp_antenna=True,
                  load_rpc_txt=False, show_progress=False):
    """Import multispectral photos into a Metashape chunk.

    For reflectance products, only raw four-band multispectral TIFF groups are imported.
    Existing mosaics, RGB companions, and result folders are ignored.
    """
    try:
        if not os.path.exists(photo_folder_path):
            print(f"Error: photo folder does not exist: {photo_folder_path}")
            return False

        photo_list = _collect_image_paths(photo_folder_path)
        if not photo_list:
            print(f"Error: no multispectral image files found: {photo_folder_path}")
            return False

        print(f"Found {len(photo_list)} multispectral image files")

        folders_found = {os.path.dirname(photo_path) for photo_path in photo_list}
        if len(folders_found) > 1:
            print(f"Found images in {len(folders_found)} subfolders")

        if layout is None:
            layout = getattr(Metashape, "MultiplaneLayout", None)

        photo_list, filegroups = _build_dji_m3m_filegroups(photo_list)
        if filegroups:
            print(f"Detected raw four-band multispectral naming; importing {len(filegroups)} four-band image groups")

        from Metashape_Workflow.param_report import print_param_block

        layout_name = "MultiplaneLayout" if layout else "UndefinedLayout"
        print_param_block(
            "导入参数设置 (chunk.addPhotos)",
            [
                ("layout", layout_name, "UndefinedLayout", "多光谱需 MultiplaneLayout"),
                ("filegroups", bool(filegroups), False, "DJI M3M 四波段编组" if filegroups else ""),
                ("strip_extensions", strip_extensions, True),
                ("load_reference", load_reference, True),
                ("load_xmp_calibration", load_xmp_calibration, True),
                ("load_xmp_orientation", load_xmp_orientation, True),
                ("load_xmp_accuracy", load_xmp_accuracy, False, "管线开启以提高 GPS 精度利用"),
                ("load_xmp_antenna", load_xmp_antenna, True),
                ("load_rpc_txt", load_rpc_txt, False),
            ],
        )

        progress_callback = create_progress_callback("Import photos") if show_progress else None
        _add_photos(
            chunk,
            photo_list,
            layout,
            filegroups,
            strip_extensions,
            load_reference,
            load_xmp_calibration,
            load_xmp_orientation,
            load_xmp_accuracy,
            load_xmp_antenna,
            load_rpc_txt,
            progress_callback,
        )

        print(f"Imported {len(chunk.cameras)} cameras/photos")
        enabled_cameras = sum(1 for camera in chunk.cameras if camera.enabled)
        print(f"Enabled cameras: {enabled_cameras}/{len(chunk.cameras)}")

        # Validate GPS/accuracy reference data
        ref_cameras = [c for c in chunk.cameras if c.reference.location]
        acc_cameras = [c for c in ref_cameras if c.reference.location_accuracy]
        if ref_cameras:
            print(f"Cameras with GPS reference: {len(ref_cameras)}/{len(chunk.cameras)}")
            if acc_cameras:
                avg_xy_acc = sum(c.reference.location_accuracy.x for c in acc_cameras) / len(acc_cameras)
                avg_z_acc = sum(c.reference.location_accuracy.z for c in acc_cameras) / len(acc_cameras)
                print(f"GPS accuracy (avg): XY={avg_xy_acc:.2f}m, Z={avg_z_acc:.2f}m")
            else:
                print("WARNING: No GPS accuracy values loaded — bundle adjustment may be poorly constrained")
        else:
            print("WARNING: No GPS reference data found — alignment will rely solely on image matching")

        sensors = list(getattr(chunk, "sensors", []) or [])
        if sensors:
            print(f"Detected sensors: {len(sensors)}")
            for sensor in sensors[:8]:
                bands_info = getattr(sensor, "bands", None)
                label = getattr(sensor, "label", "")
                if bands_info:
                    print(f"  Sensor {label}: {len(bands_info)} bands")
                else:
                    print(f"  Sensor {label}: single/unknown band")

        return True

    except Exception as e:
        print(f"Error importing multispectral photos: {e}")
        return False


def _get_accuracy_floor(photo_count):
    # 精度在 alignCameras 之后才写入，几何已稳定，可用接近原始 RTK 的紧约束
    # （少于一定张数时必须放宽，否则单航线/少照片场景 DEM 扭曲）
    if photo_count >= 15:
        return (0.05, 0.10)   # (xy, z) 米 — 接近原始 RTK 精度
    elif photo_count >= 10:
        return (0.10, 0.30)   # (xy, z) 米
    else:
        return (0.30, 0.60)   # (xy, z) 米


def _read_dji_rtk_accuracy(photo_path):
    """从 DJI 影像原始字节中读取 RTK 标准差（米）。

    与 ODM 相同口径：提取 drone-dji:RtkStdLon/Lat/Hgt。M3M 波段文件是 TIFF
    （XMP 挂在 tag 700），可见光管线的 JPEG APP1 解析器不适用；此处按
    calibrate_reflectance._read_sun_sensor_from_files 的先例直接对整文件
    字节做正则，容器无关（JPEG/TIFF 通吃）。失败返回 None。
    """
    if not photo_path or not os.path.isfile(photo_path):
        return None
    try:
        with open(photo_path, "rb") as f:
            raw = f.read()
    except OSError:
        return None
    if not raw:
        return None

    values = {}
    for key in (b"RtkStdLon", b"RtkStdLat", b"RtkStdHgt"):
        m = re.search(key + rb'="([+\-]?[0-9]*\.?[0-9]+(?:[eE][+\-]?[0-9]+)?)"', raw)
        if m:
            try:
                values[key.decode()] = float(m.group(1))
            except ValueError:
                pass

    std_lon = values.get("RtkStdLon")
    std_lat = values.get("RtkStdLat")
    std_hgt = values.get("RtkStdHgt")
    if std_lon is not None and std_lat is not None and std_lon > 0 and std_lat > 0:
        return (std_lon, std_lat, std_hgt or 0.05)
    return None


def apply_camera_accuracy(chunk):
    """逐相机设置 GPS 参考精度，确保光束法平差有正确的约束。

    移植自可见光管线 aqmi/joint/Metashape_Workflow/import_photos.py。
    Metashape 的 load_xmp_accuracy 可能不识别 DJI 私有 XMP 标签
    (drone-dji:RtkStdLon/Lat/Hgt)，因此显式从原始照片读取并设置。
    multiplane 布局下 GPS reference 挂在 station 级相机（即 chunk.cameras
    元素），逐相机设置即正确级别。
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

        # 从原始照片 XMP 读取 DJI RTK 精度（原始字节正则，JPEG/TIFF 通吃）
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
