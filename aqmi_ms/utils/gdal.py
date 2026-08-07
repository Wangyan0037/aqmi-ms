import os
import re
import shutil
import subprocess
import json
import locale


def get_project_root():
    utils_dir = os.path.dirname(os.path.abspath(__file__))
    return os.path.abspath(os.path.join(utils_dir, "..", ".."))


def get_gdal_root_dir():
    gdal_root = os.path.join(get_project_root(), "..", "aqmi_service", "lib", "gdal")
    if not os.path.isdir(gdal_root):
        gdal_root = os.path.join(get_project_root(), "lib", "gdal")
    return gdal_root


def build_gdal_runtime_env(base_env=None):
    env = dict(base_env or os.environ)
    gdal_root = get_gdal_root_dir()
    gdal_data = os.path.join(gdal_root, "gdal-data")
    proj_data = os.path.join(gdal_root, "projlib")
    gdal_plugins = os.path.join(gdal_root, "gdalplugins")

    if os.path.isdir(gdal_root):
        path_entries = [gdal_root]
        existing_path = env.get("PATH")
        if existing_path:
            path_entries.append(existing_path)
        env["PATH"] = os.pathsep.join(path_entries)

    if gdal_data:
        env["GDAL_DATA"] = gdal_data
    if proj_data:
        env["PROJ_LIB"] = proj_data
    if os.path.isdir(gdal_plugins):
        env["GDAL_DRIVER_PATH"] = gdal_plugins
    return env


def _iter_executable_name_variants(executable_name):
    base_name, ext = os.path.splitext(executable_name)
    candidates = [executable_name]
    if ext:
        candidates.append(base_name)
    elif os.name == "nt":
        candidates.append(f"{executable_name}.exe")
    seen = set()
    for candidate in candidates:
        if candidate and candidate not in seen:
            seen.add(candidate)
            yield candidate


def find_gdal_executable(executable_name):
    gdal_root = get_gdal_root_dir()
    runtime_env = build_gdal_runtime_env()
    search_path = runtime_env.get("PATH")
    candidates = []
    for name_variant in _iter_executable_name_variants(executable_name):
        if os.path.isdir(gdal_root):
            candidates.append(os.path.join(gdal_root, name_variant))
        candidates.append(name_variant)
    for name in candidates:
        if os.path.isabs(name) and os.path.exists(name):
            return name
        executable = shutil.which(name, path=search_path)
        if executable:
            return executable
    return None


def find_gdalwarp_executable():
    return find_gdal_executable("gdalwarp")


def find_gdal_translate_executable():
    return find_gdal_executable("gdal_translate")


def find_gdalinfo_executable():
    return find_gdal_executable("gdalinfo")


def _validate_output_file(output_path):
    if not os.path.exists(output_path):
        raise RuntimeError(f"Output file was not created: {output_path}")
    if os.path.getsize(output_path) <= 0:
        raise RuntimeError(f"Output file is empty: {output_path}")


def _normalize_epsg(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _extract_epsg_from_text(text):
    if not text:
        return None
    match = re.search(r"EPSG\s*:\s*(\d+)", text, re.IGNORECASE)
    if match:
        return _normalize_epsg(match.group(1))
    match = re.search(r"(\d+)", text)
    if match:
        return _normalize_epsg(match.group(1))
    return None


def _iter_output_encodings():
    candidates = [os.environ.get("AQMI_GDAL_OUTPUT_ENCODING"), "utf-8-sig"]
    if os.name == "nt":
        candidates.extend(["cp936", "gbk", "mbcs"])
    candidates.append(locale.getpreferredencoding(False))
    candidates.append("utf-8")
    seen = set()
    for encoding in candidates:
        if not encoding:
            continue
        encoding = encoding.split(":", 1)[0].strip()
        key = encoding.lower()
        if key and key not in seen:
            seen.add(key)
            yield encoding


def _decode_process_output(data):
    if not data:
        return ""
    for encoding in _iter_output_encodings():
        try:
            return data.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode("utf-8", errors="replace")


def _run_gdal_command(command):
    result = subprocess.run(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
        env=build_gdal_runtime_env(),
    )
    stdout = _decode_process_output(result.stdout)
    stderr = _decode_process_output(result.stderr)
    if result.returncode != 0:
        message = stderr.strip() or stdout.strip()
        raise RuntimeError(message or f"GDAL command failed with exit code {result.returncode}")
    return subprocess.CompletedProcess(result.args, result.returncode, stdout=stdout, stderr=stderr)


def get_raster_info(input_path, compute_stats=False):
    if not os.path.exists(input_path):
        raise FileNotFoundError(f"Input raster not found: {input_path}")
    executable = find_gdalinfo_executable()
    if executable is None:
        raise RuntimeError("GDAL info executable is unavailable.")
    cmd = [executable, "-json"]
    if compute_stats:
        cmd.append("-stats")
    cmd.append(input_path)
    result = _run_gdal_command(cmd)
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Unable to parse gdalinfo output for raster: {input_path}") from exc


def get_raster_resolution(input_path):
    info = get_raster_info(input_path)
    geotransform = info.get("geoTransform")
    if geotransform is None:
        raise RuntimeError(f"Raster geotransform is unavailable: {input_path}")
    x_resolution = abs(float(geotransform[1]))
    y_resolution = abs(float(geotransform[5]))
    if x_resolution <= 0 or y_resolution <= 0:
        raise RuntimeError(f"Raster resolution is invalid: {input_path}")
    return {
        "x_resolution": x_resolution,
        "y_resolution": y_resolution,
        "resolution": (x_resolution + y_resolution) / 2.0,
    }


def validate_raster_resolution(input_path, expected_resolution, tolerance=1e-4):
    resolution_info = get_raster_resolution(input_path)
    x_resolution = resolution_info["x_resolution"]
    y_resolution = resolution_info["y_resolution"]
    matched = (
        abs(x_resolution - expected_resolution) <= tolerance
        and abs(y_resolution - expected_resolution) <= tolerance
    )
    if not matched:
        raise ValueError(
            "Raster resolution does not match expected value: "
            f"expected={expected_resolution:.4f}, actual_x={x_resolution:.4f}, "
            f"actual_y={y_resolution:.4f}, path={input_path}"
        )
    return resolution_info


def get_raster_epsg(input_path):
    if not os.path.exists(input_path):
        raise FileNotFoundError(f"Input raster not found: {input_path}")
    executable = find_gdal_executable("gdalsrsinfo")
    if executable is None:
        return None
    try:
        result = _run_gdal_command([executable, "-o", "epsg", input_path])
    except RuntimeError:
        return None
    return _extract_epsg_from_text(result.stdout.strip())


def _copy_raster(input_path, output_path):
    parent_dir = os.path.dirname(output_path)
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)
    if os.path.exists(output_path):
        os.remove(output_path)
    shutil.copy2(input_path, output_path)
    _validate_output_file(output_path)


def warp_raster(input_path, output_path, source_epsg, target_epsg, target_resolution=None, resample_alg="bilinear"):
    if not os.path.exists(input_path):
        raise FileNotFoundError(f"Input raster not found: {input_path}")
    if os.path.abspath(input_path) == os.path.abspath(output_path):
        raise ValueError("Input and output paths must be different for reprojection.")

    target_epsg = _normalize_epsg(target_epsg)
    explicit_source_epsg = _normalize_epsg(source_epsg)
    detected_source_epsg = get_raster_epsg(input_path)
    effective_target_epsg = target_epsg if target_epsg is not None else detected_source_epsg or explicit_source_epsg

    if (
        target_resolution is None
        and detected_source_epsg is not None
        and effective_target_epsg is not None
        and detected_source_epsg == effective_target_epsg
    ):
        _copy_raster(input_path, output_path)
        return {
            "action": "copied",
            "source_epsg": detected_source_epsg,
            "target_epsg": effective_target_epsg,
            "used_source_epsg": detected_source_epsg,
        }

    used_source_epsg = detected_source_epsg if detected_source_epsg is not None else explicit_source_epsg
    if effective_target_epsg is None and target_resolution is None:
        raise RuntimeError("Unable to determine target CRS for raster reprojection.")

    executable = find_gdalwarp_executable()
    if executable is None:
        raise RuntimeError("GDAL is unavailable. Ensure lib/gdal contains gdalwarp and its runtime data.")

    cmd = [
        executable,
        "-of", "GTiff",
        "-co", "TILED=YES",
        "-co", "COMPRESS=LZW",
        "-co", "BIGTIFF=IF_SAFER",
    ]
    if effective_target_epsg is not None:
        cmd.extend(["-t_srs", f"EPSG:{effective_target_epsg}"])
    if target_resolution is not None:
        target_resolution = float(target_resolution)
        cmd.extend(["-tr", str(target_resolution), str(target_resolution), "-r", resample_alg])
    if used_source_epsg is not None:
        cmd.extend(["-s_srs", f"EPSG:{used_source_epsg}"])
    cmd.extend([input_path, output_path])
    _run_gdal_command(cmd)
    _validate_output_file(output_path)
    return {
        "action": "reprojected",
        "source_epsg": detected_source_epsg,
        "target_epsg": effective_target_epsg,
        "used_source_epsg": used_source_epsg,
    }


# This service handles four multispectral reflectance bands only.
MULTISPECTRAL_BAND_INDICES = [1, 2, 3, 4]
REFLECTANCE_BAND_ORDER = ("green", "red", "rededge", "nir")


def get_raster_band_count(input_path):
    info = get_raster_info(input_path)
    return len(info.get("bands", []))


def _normalize_band_name(text):
    text = (text or "").lower()
    text = text.replace("red edge", "rededge")
    text = text.replace("red-edge", "rededge")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return f" {text.strip()} "


def _band_metadata_text(band):
    parts = [
        str(band.get("description", "")),
        str(band.get("colorInterpretation", "")),
    ]
    metadata = band.get("metadata") or {}
    if isinstance(metadata, dict):
        for value in metadata.values():
            if isinstance(value, dict):
                parts.extend(str(v) for v in value.values())
            else:
                parts.append(str(value))
    return _normalize_band_name(" ".join(parts))


def _is_alpha_band(band):
    text = _band_metadata_text(band)
    return " alpha " in text or " mask " in text


def _classify_reflectance_band(band):
    text = _band_metadata_text(band)
    if " rededge " in text or " red edge " in text:
        return "rededge"
    if " nir " in text or " near infrared " in text:
        return "nir"
    if " green " in text or " 560 " in text:
        return "green"
    if " red " in text or " 650 " in text:
        return "red"
    return None


def resolve_multispectral_band_indices(input_path, desired_order=REFLECTANCE_BAND_ORDER):
    """Resolve the four reflectance band indices from GeoTIFF metadata."""
    info = get_raster_info(input_path)
    bands = info.get("bands", [])
    total_bands = len(bands)
    if total_bands == 0:
        raise RuntimeError(f"Raster contains no bands: {input_path}")

    classified = {}
    for idx, band in enumerate(bands, start=1):
        if _is_alpha_band(band):
            continue
        band_name = _classify_reflectance_band(band)
        if band_name and band_name not in classified:
            classified[band_name] = idx

    if all(name in classified for name in desired_order):
        resolved = [classified[name] for name in desired_order]
        print(f"Resolved multispectral bands from metadata: {dict(zip(desired_order, resolved))}")
        return resolved

    non_alpha = [idx for idx, band in enumerate(bands, start=1) if not _is_alpha_band(band)]
    if len(non_alpha) <= 6:
        print(f"No reliable RGB companion bands detected; keeping all non-alpha bands: {non_alpha}")
        return non_alpha

    raise RuntimeError(
        f"Unable to resolve four multispectral bands for {input_path}; total bands={total_bands}. "
        "Pass --ms-bands explicitly if this file intentionally contains extra bands."
    )


def extract_raster_bands(input_path, output_path, bands=None):
    if bands is None:
        bands = resolve_multispectral_band_indices(input_path)
    if not bands:
        raise ValueError("bands must not be empty")
    if not os.path.exists(input_path):
        raise FileNotFoundError(f"Input raster not found: {input_path}")

    parent_dir = os.path.dirname(output_path)
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)

    executable = find_gdal_translate_executable()
    if executable is None:
        raise RuntimeError("GDAL translate executable is unavailable.")

    info = get_raster_info(input_path)
    bands_info = info.get("bands", [])
    total_bands = len(bands_info)
    valid_bands = [b for b in bands if 1 <= b <= total_bands]
    alpha_band = next(
        (idx for idx, band in enumerate(bands_info, start=1) if _is_alpha_band(band)),
        None,
    )
    if len(valid_bands) != len(bands):
        skipped = set(bands) - set(valid_bands)
        print(f"Warning: skipped out-of-range band indices {skipped}; total bands={total_bands}")
    if not valid_bands:
        raise RuntimeError(f"No valid band indices requested: {bands}; total bands={total_bands}")

    cmd = [
        executable,
        "-of", "GTiff",
        "-co", "TILED=YES",
        "-co", "COMPRESS=LZW",
        "-co", "BIGTIFF=IF_SAFER",
    ]
    for band_idx in valid_bands:
        cmd.extend(["-b", str(band_idx)])
    if alpha_band is not None and alpha_band not in valid_bands:
        cmd.extend(["-mask", str(alpha_band)])
        print(f"Using alpha band {alpha_band} as output validity mask")
    cmd.extend([input_path, output_path])
    _run_gdal_command(cmd)
    _validate_output_file(output_path)
    print(f"Band extraction completed: {valid_bands} from {total_bands} bands -> {output_path}")
    return {
        "action": "extract_bands",
        "input_bands": total_bands,
        "extracted_bands": valid_bands,
        "output_bands": len(valid_bands),
    }


def _band_maximum(band):
    for key in ("computedMax", "maximum"):
        value = band.get(key)
        if value is not None:
            try:
                return float(value)
            except (TypeError, ValueError):
                pass
    metadata = band.get("metadata") or {}
    if isinstance(metadata, dict):
        for group in metadata.values():
            if isinstance(group, dict):
                for key in ("STATISTICS_MAXIMUM", "STATISTICS_MAX"):
                    if key in group:
                        try:
                            return float(group[key])
                        except (TypeError, ValueError):
                            pass
    return None


def raster_looks_normalized_reflectance(input_path, max_allowed=2.0):
    info = get_raster_info(input_path, compute_stats=True)
    bands = info.get("bands", [])
    if not bands:
        return False
    float_bands = [str(band.get("type", "")).lower().startswith("float") for band in bands]
    maxima = [_band_maximum(band) for band in bands]
    known_maxima = [value for value in maxima if value is not None]
    if not known_maxima:
        return False
    return all(float_bands) and max(known_maxima) <= max_allowed


def copy_raster_as_float32(input_path, output_path):
    parent_dir = os.path.dirname(output_path)
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)
    executable = find_gdal_translate_executable()
    if executable is None:
        raise RuntimeError("GDAL translate executable is unavailable.")
    cmd = [
        executable,
        "-of", "GTiff",
        "-ot", "Float32",
        "-a_nodata", "0",
        "-co", "TILED=YES",
        "-co", "COMPRESS=LZW",
        "-co", "BIGTIFF=IF_SAFER",
        input_path,
        output_path,
    ]
    _run_gdal_command(cmd)
    _validate_output_file(output_path)


def normalize_multispectral_raster(input_path, output_path, divisor=32768):
    if not os.path.exists(input_path):
        raise FileNotFoundError(f"Input raster not found: {input_path}")
    parent_dir = os.path.dirname(output_path)
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)

    if raster_looks_normalized_reflectance(input_path):
        copy_raster_as_float32(input_path, output_path)
        return {
            "action": "copy_float32_already_normalized",
            "divisor": divisor,
            "scale": 1.0,
        }

    executable = find_gdal_translate_executable()
    if executable is None:
        raise RuntimeError("GDAL translate executable is unavailable.")

    scale_value = 1.0 / float(divisor)
    cmd = [
        executable,
        "-of", "GTiff",
        "-ot", "Float32",
        "-scale", "0", str(divisor), "0", "1",
        "-a_nodata", "0",
        "-co", "TILED=YES",
        "-co", "COMPRESS=LZW",
        "-co", "BIGTIFF=IF_SAFER",
        input_path,
        output_path,
    ]
    _run_gdal_command(cmd)
    _validate_output_file(output_path)
    print(f"Reflectance normalization completed: values / {divisor} -> Float32")
    return {
        "action": "normalize_reflectance",
        "divisor": divisor,
        "scale": scale_value,
    }


def verify_band_georeference_consistency(input_path):
    """验证多光谱 GeoTIFF 中所有波段的地理参考一致性。

    虽然单个 GeoTIFF 的所有波段天然共享同一个地理变换矩阵，
    但此函数通过显式检查 GeoTransform 和 CRS 来确保数据完整性。
    同时检查各波段是否有异常偏移（通常由导出过程中的错误引起）。

    Args:
        input_path: GeoTIFF 文件路径

    Returns:
        dict: 包含一致性和诊断信息的字典
    """
    import json
    import subprocess

    if not os.path.exists(input_path):
        return {
            "consistent": False,
            "error": f"Input raster not found: {input_path}",
        }

    # 通过 gdalinfo 获取完整的栅格信息
    info = get_raster_info(input_path)
    bands = info.get("bands", [])
    geotransform = info.get("geoTransform")
    crs_wkt = info.get("coordinateSystem", {}).get("wkt", "")
    epsg_code = get_raster_epsg(input_path)

    total_bands = len(bands)
    if total_bands == 0:
        return {
            "consistent": False,
            "error": "No bands found in raster",
        }

    result = {
        "consistent": True,
        "total_bands": total_bands,
        "epsg": epsg_code,
        "geotransform": geotransform,
        "warnings": [],
        "band_details": [],
    }

    # 检查地理变换矩阵
    if geotransform is None:
        result["consistent"] = False
        result["warnings"].append("Missing geotransform (no georeferencing)")
    else:
        px_size_x = abs(geotransform[1])
        px_size_y = abs(geotransform[5])
        result["pixel_size_x"] = px_size_x
        result["pixel_size_y"] = px_size_y
        result["origin_x"] = geotransform[0]
        result["origin_y"] = geotransform[3]

        # 检查像素是否为正方形（非正方形像素会引起几何变形）
        aspect_ratio = px_size_x / px_size_y if px_size_y > 0 else 0
        if aspect_ratio < 0.99 or aspect_ratio > 1.01:
            result["warnings"].append(
                f"Non-square pixels: {px_size_x:.6f} x {px_size_y:.6f} "
                f"(aspect ratio: {aspect_ratio:.4f})"
            )

        # 检查是否有旋转（非零旋转项会引起变形）
        rotation_x = geotransform[2]
        rotation_y = geotransform[4]
        if abs(rotation_x) > 1e-10 or abs(rotation_y) > 1e-10:
            result["warnings"].append(
                f"Geotransform contains rotation: "
                f"rot_x={rotation_x:.10f}, rot_y={rotation_y:.10f}"
            )

    # 检查 CRS
    if epsg_code is None:
        result["warnings"].append("No EPSG code detected — CRS may be undefined")
    else:
        result["epsg"] = epsg_code

    # 检查每个波段的基本信息
    for idx, band in enumerate(bands, start=1):
        band_info = {
            "index": idx,
            "type": band.get("type", "unknown"),
            "color_interpretation": band.get("colorInterpretation", "unknown"),
        }

        # 检查是否有波段级别的偏移/缩放（不应存在于标准正射影像）
        if band.get("offset") and band.get("offset") != 0:
            result["warnings"].append(
                f"Band {idx} has non-zero offset: {band['offset']}"
            )
        if band.get("scale") and band.get("scale") != 1:
            result["warnings"].append(
                f"Band {idx} has non-unit scale: {band['scale']}"
            )

        # 检查 NoData 值一致性
        nodata = band.get("noDataValue")
        band_info["nodata"] = nodata

        result["band_details"].append(band_info)

    # 输出诊断信息
    print(f"\n--- 波段地理参考一致性检查 ---")
    print(f"  波段数: {total_bands}")
    print(f"  EPSG: {epsg_code or '未定义'}")
    if geotransform:
        print(f"  像素大小: {result.get('pixel_size_x', '?'):.4f} x {result.get('pixel_size_y', '?'):.4f}")
        print(f"  原点: ({result.get('origin_x', '?'):.2f}, {result.get('origin_y', '?'):.2f})")
    for warning in result["warnings"]:
        print(f"  ⚠️  {warning}")
    if not result["warnings"]:
        print(f"  ✓ 所有波段地理参考一致")

    return result

