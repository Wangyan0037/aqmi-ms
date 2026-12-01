import re

import Metashape


SUN_SENSOR_META_MARKERS = (
    "sun", "dls", "irradiance", "solar", "vignetting", "blackcurrent",
)
THERMAL_LABEL_MARKERS = ("thermal", "lwir", "longwave")

_CAMERA_IRRADIANCE_RE = re.compile(
    rb"<Camera:Irradiance>([^<]{1,32})</Camera:Irradiance>"
)


def _iter_sensors(chunk):
    sensors = getattr(chunk, "sensors", None)
    if sensors:
        return list(sensors)

    seen = []
    for camera in getattr(chunk, "cameras", []) or []:
        sensor = getattr(camera, "sensor", None)
        if sensor is not None and sensor not in seen:
            seen.append(sensor)
    return seen


def _sensor_label(sensor):
    label = getattr(sensor, "label", "") or ""
    bands = getattr(sensor, "bands", None) or []
    band_text = " ".join(str(band) for band in bands)
    return f"{label} {band_text}".lower()


def _is_thermal_sensor(sensor):
    text = _sensor_label(sensor)
    return any(marker in text for marker in THERMAL_LABEL_MARKERS)


def enable_band_sensitivity_normalization(chunk):
    """Enable Metashape's per-band sensitivity normalization where available."""
    changed = 0
    for sensor in _iter_sensors(chunk):
        if _is_thermal_sensor(sensor):
            continue
        for target in (sensor, getattr(sensor, "calibration", None)):
            if target is None or not hasattr(target, "normalize_sensitivity"):
                continue
            try:
                setattr(target, "normalize_sensitivity", True)
                changed += 1
                break
            except Exception as exc:
                print(f"Warning: unable to enable normalize_sensitivity for sensor {getattr(sensor, 'label', '')}: {exc}")
    if changed:
        print(f"Enabled Normalize band sensitivity on {changed} sensor(s)")
    else:
        print("Normalize band sensitivity property was not exposed by this Metashape API")
    return changed


def _has_sun_sensor_metadata(chunk):
    checked = 0
    for camera in getattr(chunk, "cameras", []) or []:
        photo = getattr(camera, "photo", None)
        meta = getattr(photo, "meta", None) or {}
        if not meta:
            continue
        checked += 1
        keys = " ".join(str(key).lower() for key in meta.keys())
        if any(marker in keys for marker in SUN_SENSOR_META_MARKERS):
            return True
        if checked >= 20:
            break
    return False


def _read_sun_sensor_from_files(chunk, max_samples=8):
    """直接读原始照片 XMP 检查日照传感器数据, 返回 (是否找到, Irradiance样本值).

    Metashape 导入 M3M 后 photo.meta 不暴露 Camera:Irradiance/SunSensor
    等日照字段 (只把 BlackCurrent 映射为 Pix4D/BlackCurrent), 查 API meta
    会误报缺失; 而 calibrateReflectance(use_sun_sensor=True) 内部直接解析
    原始文件的 XMP, 检测也必须对原始文件做同样的检查。
    """
    cameras = list(getattr(chunk, "cameras", []) or [])
    if not cameras:
        return False, None

    # 抽样覆盖架次首尾, 确认整架次都带日照数据
    half = max(max_samples // 2, 1)
    sample_slots = cameras[:half] + (cameras[-half:] if len(cameras) > half else [])
    checked = 0
    for camera in sample_slots:
        photo = getattr(camera, "photo", None)
        path = getattr(photo, "path", None) if photo else None
        if not path:
            continue
        try:
            with open(path, "rb") as handle:
                data = handle.read()
        except OSError:
            continue
        match = _CAMERA_IRRADIANCE_RE.search(data)
        if match:
            try:
                value = float(match.group(1))
            except ValueError:
                value = 0.0
            if value > 0:
                return True, value
        checked += 1

    if checked == 0:
        # 原始文件全部不可读时退回 API meta 检查 (有误报可能, 但聊胜于无)
        return _has_sun_sensor_metadata(chunk), None
    return False, None


def _run_calibrate_reflectance(chunk, use_reflectance_panels, use_sun_sensor):
    if hasattr(chunk, "calibrateReflectance"):
        return chunk.calibrateReflectance(
            use_reflectance_panels=use_reflectance_panels,
            use_sun_sensor=use_sun_sensor,
        )

    tasks = getattr(Metashape, "Tasks", None)
    task_cls = getattr(tasks, "CalibrateReflectance", None) if tasks else None
    if task_cls is None:
        raise AttributeError("Metashape reflectance calibration API is unavailable")

    task = task_cls()
    if hasattr(task, "use_reflectance_panels"):
        task.use_reflectance_panels = use_reflectance_panels
    if hasattr(task, "use_sun_sensor"):
        task.use_sun_sensor = use_sun_sensor
    return task.apply(chunk)


def calibrate_reflectance(chunk, use_reflectance_panels=False, use_sun_sensor=True):
    """Calibrate multispectral reflectance with sun/light sensor metadata."""
    try:
        if len(chunk.cameras) == 0:
            print("Error: no cameras/photos found; import multispectral photos first")
            return False

        print("=" * 50)
        print("Starting multispectral reflectance calibration")
        from Metashape_Workflow.param_report import print_param_block

        print_param_block(
            "反射率校准参数设置 (vs Metashape默认)",
            [
                ("use_reflectance_panels", use_reflectance_panels, True, "API默认开面板; 管线关"),
                ("use_sun_sensor", use_sun_sensor, False, "API默认关阳光传感器; 管线开"),
                ("normalize_sensitivity", True, True, "非热红外波段灵敏度归一化"),
            ],
        )

        sensor_count = len(_iter_sensors(chunk))
        print(f"Detected sensor count: {sensor_count}")
        enable_band_sensitivity_normalization(chunk)

        sun_sensor_ok = True
        if use_sun_sensor:
            sun_sensor_ok, irradiance_sample = _read_sun_sensor_from_files(chunk)
            if sun_sensor_ok:
                sample = (f"{irradiance_sample:.2f}"
                          if irradiance_sample is not None else "?")
                print(f"日照传感器数据已确认 (原始照片XMP Camera:Irradiance 样本值 {sample}); "
                      f"Metashape 将按每张照片的实测辐照度做光照归一化")
            else:
                # 日照传感器数据缺失时 use_sun_sensor 不产生任何光照补偿,
                # 必须让操作者在日志里一眼看到, 否则会被误认为已做辐照度归一化
                print()
                print("!" * 60)
                print("!! 警告: 原始照片XMP中未找到日照传感器数据")
                print("!! (期望字段: Camera:Irradiance / Camera:SunSensor)")
                print("!! use_sun_sensor=True 本次不会产生实际光照补偿,")
                print("!! 校准仅包含: 波段灵敏度归一化 + 相机响应/暗角校正。")
                print("!! 影响: 架次内光照波动不补偿; 跨架次NDVI对比请固定")
                print("!!       拍摄时段与天气, 或改用反射率面板定标。")
                print("!" * 60)
                print()

        _run_calibrate_reflectance(chunk, use_reflectance_panels, use_sun_sensor)
        enable_band_sensitivity_normalization(chunk)

        if use_sun_sensor and not sun_sensor_ok:
            print("Reflectance calibration completed "
                  "(灵敏度归一化 only; 无日照传感器补偿 — 元数据缺失)")
        else:
            print("Reflectance calibration completed")
        return True

    except Exception as e:
        print(f"Reflectance calibration failed: {e}")
        print("Hint: verify that the image set contains valid light/sun sensor metadata, or skip this step deliberately")
        return False
