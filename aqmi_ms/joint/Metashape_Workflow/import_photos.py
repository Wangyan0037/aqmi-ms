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


MULTISPECTRAL_IMAGE_EXTENSIONS = [
    ".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp",
    ".raw", ".cr2", ".nef", ".arw", ".dng",
]

REFLECTANCE_IMAGE_EXTENSIONS = [".tif", ".tiff", ".dng"]

DJI_M3M_MS_PATTERN = re.compile(
    r"^(?P<prefix>.+)_MS_(?P<band>G|R|RE|NIR)\.(?:tif|tiff)$",
    re.IGNORECASE,
)
DJI_M3M_BAND_ORDER = ("G", "R", "RE", "NIR")


def _is_probable_rgb_companion(path):
    name = os.path.basename(path).lower()
    ext = os.path.splitext(name)[1]
    if ext in (".jpg", ".jpeg", ".png", ".bmp"):
        return True
    return bool(re.search(r"_(rgb|vis|visible|d)\.(?:tif|tiff|dng)$", name))


SKIP_INPUT_DIR_NAMES = {"rgb", "result", "results", "output", "outputs", "tmp", "temp"}


def _collect_image_paths(photo_folder_path, include_rgb=False):
    photo_list = []
    skipped_dirs = 0
    for root, dirs, files in os.walk(photo_folder_path):
        dirs[:] = [d for d in dirs if d.lower() not in SKIP_INPUT_DIR_NAMES]
        skipped_dirs += len([d for d in dirs if d.lower() in SKIP_INPUT_DIR_NAMES])
        for file in files:
            ext = os.path.splitext(file)[1].lower()
            if ext not in REFLECTANCE_IMAGE_EXTENSIONS:
                continue

            full_path = os.path.join(root, file)
            if not DJI_M3M_MS_PATTERN.match(file):
                continue
            if not include_rgb and _is_probable_rgb_companion(full_path):
                continue

            photo_list.append(full_path)

    if skipped_dirs:
        print(f"Skipped {skipped_dirs} non-raw input directories")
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
                  load_rpc_txt=False, show_progress=False, include_rgb=False):
    """Import multispectral photos into a Metashape chunk.

    For reflectance products, only raw four-band multispectral TIFF groups are imported.
    Existing mosaics, RGB companions, and result folders are ignored.
    """
    try:
        if not os.path.exists(photo_folder_path):
            print(f"Error: photo folder does not exist: {photo_folder_path}")
            return False

        photo_list = _collect_image_paths(photo_folder_path, include_rgb=include_rgb)
        if not photo_list:
            print(f"Error: no multispectral image files found: {photo_folder_path}")
            return False

        print(f"Found {len(photo_list)} multispectral image files")
        print(f"Include RGB/visible companion images: {include_rgb}")

        folders_found = {os.path.dirname(photo_path) for photo_path in photo_list}
        if len(folders_found) > 1:
            print(f"Found images in {len(folders_found)} subfolders")

        if layout is None:
            layout = getattr(Metashape, "MultiplaneLayout", None)

        photo_list, filegroups = _build_dji_m3m_filegroups(photo_list)
        if filegroups:
            print(f"Detected raw four-band multispectral naming; importing {len(filegroups)} four-band image groups")

        print(f"\n--- 导入参数设置 ---")
        print(f"  布局: {'MultiplaneLayout (多光谱多平面, Metashape默认)' if layout else '默认'}")
        print(f"  去除扩展名: {strip_extensions}")
        print(f"  加载GPS参考: {load_reference} (Metashape默认: 启用)")
        print(f"  加载XMP校准: {load_xmp_calibration} (Metashape默认: 启用)")
        print(f"  加载XMP方位: {load_xmp_orientation} (Metashape默认: 启用)")
        print(f"  加载XMP精度: {load_xmp_accuracy} (Metashape默认: 启用)")
        print(f"  加载XMP天线: {load_xmp_antenna} (Metashape默认: 启用)")
        print(f"  加载RPC: {load_rpc_txt} (Metashape默认: 关闭)")
        print(f"  包含可见光RGB: {include_rgb}")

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
