import Metashape


SUN_SENSOR_META_MARKERS = (
    "sun", "dls", "irradiance", "solar", "vignetting", "black_level",
)
THERMAL_LABEL_MARKERS = ("thermal", "lwir", "longwave")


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
        print(f"\n--- 反射率校准参数设置 ---")
        print(f"  使用反射面板: {use_reflectance_panels} (Metashape默认: 关闭)")
        print(f"  使用太阳/光照传感器: {use_sun_sensor} (Metashape默认: 启用)")
        print(f"  波段灵敏度归一化: 启用 (normalize_sensitivity=True, Metashape默认)")
        print(f"  热红外传感器: 自动排除")

        sensor_count = len(_iter_sensors(chunk))
        print(f"Detected sensor count: {sensor_count}")
        enable_band_sensitivity_normalization(chunk)

        if use_sun_sensor and not _has_sun_sensor_metadata(chunk):
            print("Warning: no obvious sun/light sensor metadata keys were found in sampled photos")

        _run_calibrate_reflectance(chunk, use_reflectance_panels, use_sun_sensor)
        enable_band_sensitivity_normalization(chunk)

        print("Reflectance calibration completed")
        return True

    except Exception as e:
        print(f"Reflectance calibration failed: {e}")
        print("Hint: verify that the image set contains valid light/sun sensor metadata, or skip this step deliberately")
        return False
