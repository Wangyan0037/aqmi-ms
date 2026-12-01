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
    return os.path.join(get_project_root(), "lib", "gdal")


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


def find_gdalsrsinfo_executable():
    return find_gdal_executable("gdalsrsinfo")


def find_gdalinfo_executable():
    return find_gdal_executable("gdalinfo")


def _build_creation_options():
    return [
        "TILED=YES",
        "COMPRESS=LZW",
        "BIGTIFF=IF_SAFER",
    ]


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
    candidates = [
        os.environ.get("AQMI_GDAL_OUTPUT_ENCODING"),
        "utf-8-sig",
    ]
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
    return subprocess.CompletedProcess(
        result.args,
        result.returncode,
        stdout=stdout,
        stderr=stderr,
    )


def _get_raster_info_json(input_path):
    if not os.path.exists(input_path):
        raise FileNotFoundError(f"Input raster not found: {input_path}")

    executable = find_gdalinfo_executable()
    if executable is None:
        raise RuntimeError("GDAL info executable is unavailable.")

    result = _run_gdal_command([executable, "-json", input_path])

    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Unable to parse gdalinfo output for raster: {input_path}") from exc


def _get_raster_geotransform(input_path):
    info = _get_raster_info_json(input_path)
    geotransform = info.get("geoTransform")

    if geotransform is None:
        raise RuntimeError(f"Raster geotransform is unavailable: {input_path}")

    return geotransform


def get_raster_resolution(input_path):
    geotransform = _get_raster_geotransform(input_path)
    x_resolution = abs(float(geotransform[1]))
    y_resolution = abs(float(geotransform[5]))

    if x_resolution <= 0 or y_resolution <= 0:
        raise RuntimeError(f"Raster resolution is invalid: {input_path}")

    return {
        "x_resolution": x_resolution,
        "y_resolution": y_resolution,
        "resolution": (x_resolution + y_resolution) / 2.0,
    }


def is_raster_resolution_match(input_path, expected_resolution, tolerance=1e-4):
    resolution_info = get_raster_resolution(input_path)
    x_resolution = resolution_info["x_resolution"]
    y_resolution = resolution_info["y_resolution"]

    matched = (
        abs(x_resolution - expected_resolution) <= tolerance
        and abs(y_resolution - expected_resolution) <= tolerance
    )

    return matched, resolution_info


def validate_raster_resolution(input_path, expected_resolution, tolerance=1e-4):
    matched, resolution_info = is_raster_resolution_match(
        input_path,
        expected_resolution,
        tolerance=tolerance,
    )
    if not matched:
        raise ValueError(
            "Raster resolution does not match expected value: "
            f"expected={expected_resolution:.4f}, "
            f"actual_x={resolution_info['x_resolution']:.4f}, "
            f"actual_y={resolution_info['y_resolution']:.4f}, "
            f"path={input_path}"
        )

    return resolution_info


def get_raster_epsg(input_path):
    if not os.path.exists(input_path):
        raise FileNotFoundError(f"Input raster not found: {input_path}")

    executable = find_gdalsrsinfo_executable()
    if executable is None:
        return None

    cmd = [executable, "-o", "epsg", input_path]
    try:
        result = _run_gdal_command(cmd)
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


def warp_raster(
    input_path,
    output_path,
    source_epsg,
    target_epsg,
    target_resolution=None,
    resample_alg="bilinear",
):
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
        "-of",
        "GTiff",
        "-co",
        "TILED=YES",
        "-co",
        "COMPRESS=LZW",
        "-co",
        "BIGTIFF=IF_SAFER",
    ]
    if effective_target_epsg is not None:
        cmd.extend([
            "-t_srs",
            f"EPSG:{effective_target_epsg}",
        ])
    if target_resolution is not None:
        target_resolution = float(target_resolution)
        cmd.extend([
            "-tr",
            str(target_resolution),
            str(target_resolution),
            "-r",
            resample_alg,
        ])
    if used_source_epsg is not None:
        cmd.extend([
            "-s_srs",
            f"EPSG:{used_source_epsg}",
        ])

    cmd.extend([
        input_path,
        output_path,
    ])
    _run_gdal_command(cmd)

    _validate_output_file(output_path)
    return {
        "action": "reprojected",
        "source_epsg": detected_source_epsg,
        "target_epsg": effective_target_epsg,
        "used_source_epsg": used_source_epsg,
    }
