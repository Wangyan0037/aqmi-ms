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
    """Return absolute path to the bundled GDAL runtime under the project."""
    project_root = get_project_root()
    candidates = [
        os.path.join(project_root, "lib", "gdal"),
        # Legacy layout used when aqmi_ms lived beside aqmi_service.
        os.path.join(project_root, "..", "aqmi_service", "lib", "gdal"),
    ]
    for candidate in candidates:
        resolved = os.path.abspath(candidate)
        if os.path.isdir(resolved):
            return resolved
    return os.path.abspath(candidates[0])


def build_gdal_runtime_env(base_env=None, include_plugins=True):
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

    if os.path.isdir(gdal_data):
        env["GDAL_DATA"] = gdal_data
    if os.path.isdir(proj_data):
        env["PROJ_LIB"] = proj_data

    if include_plugins and os.path.isdir(gdal_plugins):
        env["GDAL_DRIVER_PATH"] = gdal_plugins
    else:
        # Avoid forcing bundled plugins onto pip/venv GDAL (breaks NDVI worker).
        env.pop("GDAL_DRIVER_PATH", None)
    return env


def build_gdal_venv_env(base_env=None):
    """Env for project venv Python GDAL bindings.

    Do not reuse the bundled ``lib/gdal`` plugin directory — those DLLs are for
    the CLI tools and often fail under the pip/venv GDAL wheel (error 127 on
    ``gdal_FITS.dll``). Also strip Metashape-injected GDAL_* overrides and
    remove bundled GDAL dirs from PATH so the wheel is self-contained.
    """
    env = dict(base_env or os.environ)
    for key in ("GDAL_DRIVER_PATH", "GDAL_DATA", "PROJ_LIB", "PROJ_DATA"):
        env.pop(key, None)

    gdal_root = get_gdal_root_dir()
    drop = {
        os.path.normcase(os.path.abspath(gdal_root)),
        os.path.normcase(os.path.abspath(os.path.join(gdal_root, "gdalplugins"))),
    }
    path_parts = []
    for part in (env.get("PATH") or "").split(os.pathsep):
        if not part:
            continue
        try:
            normalized = os.path.normcase(os.path.abspath(part))
        except (OSError, ValueError):
            normalized = os.path.normcase(part)
        if normalized in drop:
            continue
        path_parts.append(part)
    env["PATH"] = os.pathsep.join(path_parts)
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
        # 0 是暗水面等真实反射率值, 不能声明为 NoData (Metashape 量程 32768=1.0,
        # 背景白 65535=2.0), 用 -9999 保留 0 值像元
        "-a_nodata", "-9999",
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
        # 与 copy_raster_as_float32 一致: 0 值是真实反射率, NoData 用 -9999
        "-a_nodata", "-9999",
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


def default_ndvi_output_path(ms_path):
    """Map ``*_ms.tif`` / ``*_ms1.tif`` -> ``*_ndvi.tif``; otherwise append ``_ndvi``."""
    base, ext = os.path.splitext(ms_path)
    ext = ext or ".tif"
    match = re.search(r"(?i)_ms\d*$", base)
    if match:
        return f"{base[:match.start()]}_ndvi{ext}"
    return f"{base}_ndvi{ext}"


def resolve_ndvi_band_indices(input_path, red_band=None, nir_band=None):
    """Resolve 1-based Red/NIR band indices on a multispectral GeoTIFF."""
    if red_band is not None and nir_band is not None:
        return int(red_band), int(nir_band)

    info = get_raster_info(input_path)
    bands = info.get("bands", [])
    total_bands = len(bands)
    if total_bands < 2:
        raise RuntimeError(f"NDVI needs at least 2 bands, got {total_bands}: {input_path}")

    classified = {}
    for idx, band in enumerate(bands, start=1):
        if _is_alpha_band(band):
            continue
        name = _classify_reflectance_band(band)
        if name in ("red", "nir") and name not in classified:
            classified[name] = idx

    if "red" in classified and "nir" in classified:
        return classified["red"], classified["nir"]

    non_alpha = [idx for idx, band in enumerate(bands, start=1) if not _is_alpha_band(band)]
    if len(non_alpha) >= 4:
        # Default product order: Green, Red, RedEdge, NIR
        return non_alpha[1], non_alpha[3]
    if len(non_alpha) == 2:
        return non_alpha[0], non_alpha[1]
    raise RuntimeError(
        f"Unable to resolve Red/NIR bands for NDVI on {input_path}; "
        f"bands={total_bands}. Pass red_band/nir_band explicitly."
    )


def compute_ndvi_raster(
    input_path,
    output_path,
    red_band=None,
    nir_band=None,
    nodata_value=-9999.0,
    block_rows=512,
):
    """Compute NDVI = (NIR - Red) / (NIR + Red) as Float32 GeoTIFF.

    Requires GDAL Python bindings and NumPy (project venv).
    """
    # Drop incompatible plugin path inherited from Metashape / CLI helpers.
    os.environ.pop("GDAL_DRIVER_PATH", None)

    import numpy as np
    from osgeo import gdal

    gdal.UseExceptions()

    if not os.path.exists(input_path):
        raise FileNotFoundError(f"Input raster not found: {input_path}")

    red_band, nir_band = resolve_ndvi_band_indices(
        input_path, red_band=red_band, nir_band=nir_band
    )
    parent_dir = os.path.dirname(output_path)
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)

    src = gdal.Open(input_path, gdal.GA_ReadOnly)
    if src is None:
        raise RuntimeError(f"Unable to open raster: {input_path}")

    try:
        width, height = src.RasterXSize, src.RasterYSize
        if red_band < 1 or red_band > src.RasterCount:
            raise RuntimeError(f"Invalid red band {red_band}; total={src.RasterCount}")
        if nir_band < 1 or nir_band > src.RasterCount:
            raise RuntimeError(f"Invalid NIR band {nir_band}; total={src.RasterCount}")

        red_src = src.GetRasterBand(red_band)
        nir_src = src.GetRasterBand(nir_band)
        red_nodata = red_src.GetNoDataValue()
        nir_nodata = nir_src.GetNoDataValue()

        driver = gdal.GetDriverByName("GTiff")
        dst = driver.Create(
            output_path,
            width,
            height,
            1,
            gdal.GDT_Float32,
            options=["TILED=YES", "COMPRESS=LZW", "BIGTIFF=IF_SAFER"],
        )
        if dst is None:
            raise RuntimeError(f"Unable to create NDVI raster: {output_path}")

        dst.SetGeoTransform(src.GetGeoTransform())
        dst.SetProjection(src.GetProjection())
        out_band = dst.GetRasterBand(1)
        out_band.SetNoDataValue(float(nodata_value))
        out_band.SetDescription("NDVI")

        for yoff in range(0, height, block_rows):
            rows = min(block_rows, height - yoff)
            red = red_src.ReadAsArray(0, yoff, width, rows).astype(np.float32, copy=False)
            nir = nir_src.ReadAsArray(0, yoff, width, rows).astype(np.float32, copy=False)

            valid = np.isfinite(red) & np.isfinite(nir)
            if red_nodata is not None:
                valid &= red != float(red_nodata)
            if nir_nodata is not None:
                valid &= nir != float(nir_nodata)
            # 任一波段量化归零(暗水面)时 NDVI 无意义: red==0 会算出 +1.0,
            # 会被下游阈值误判成茂密植被, 因此 red/nir 任一为 0 即视为无效
            valid &= (red != 0) & (nir != 0)

            denom = nir + red
            valid &= denom != 0

            ndvi = np.full(red.shape, float(nodata_value), dtype=np.float32)
            ndvi[valid] = (nir[valid] - red[valid]) / denom[valid]
            out_band.WriteArray(ndvi, 0, yoff)

        out_band.FlushCache()
        dst.FlushCache()
        dst = None
    finally:
        src = None

    mask_border_zeros_as_nodata(output_path, nodata_value=nodata_value)

    _validate_output_file(output_path)
    print(
        f"NDVI completed: Red=band{red_band}, NIR=band{nir_band} "
        f"-> {output_path}"
    )
    return {
        "action": "compute_ndvi",
        "red_band": red_band,
        "nir_band": nir_band,
        "output_path": output_path,
        "nodata": nodata_value,
    }


def mask_border_zeros_as_nodata(raster_path, nodata_value=-9999.0, zero_value=0.0):
    """Set zero pixels connected to the image border to NoData.

    Interior zeros (not edge-connected) are left unchanged. Uses 4-connectivity.
    """
    import numpy as np
    from osgeo import gdal
    from scipy import ndimage

    os.environ.pop("GDAL_DRIVER_PATH", None)
    gdal.UseExceptions()

    if not os.path.exists(raster_path):
        raise FileNotFoundError(f"Raster not found: {raster_path}")

    ds = gdal.Open(raster_path, gdal.GA_Update)
    if ds is None:
        raise RuntimeError(f"Unable to open raster for update: {raster_path}")

    try:
        total_masked = 0
        structure = ndimage.generate_binary_structure(2, 1)  # 4-connectivity
        for band_index in range(1, ds.RasterCount + 1):
            band = ds.GetRasterBand(band_index)
            arr = band.ReadAsArray()
            if arr is None:
                raise RuntimeError(f"Unable to read band {band_index}: {raster_path}")

            is_zero = arr == float(zero_value)
            existing_nodata = band.GetNoDataValue()
            if existing_nodata is not None and float(existing_nodata) != float(zero_value):
                is_zero &= arr != float(existing_nodata)

            if not is_zero.any():
                continue

            seed = np.zeros_like(is_zero, dtype=bool)
            seed[0, :] = is_zero[0, :]
            seed[-1, :] = is_zero[-1, :]
            seed[:, 0] |= is_zero[:, 0]
            seed[:, -1] |= is_zero[:, -1]
            if not seed.any():
                continue

            edge_zeros = ndimage.binary_propagation(
                seed, structure=structure, mask=is_zero
            )
            count = int(edge_zeros.sum())
            if count == 0:
                continue

            arr[edge_zeros] = float(nodata_value)
            band.WriteArray(arr)
            if band.GetNoDataValue() is None:
                band.SetNoDataValue(float(nodata_value))
            band.FlushCache()
            total_masked += count

        ds.FlushCache()
        if total_masked:
            print(f"  边缘0→NoData: {total_masked} 像素 (中间0保留)")
        else:
            print("  边缘0→NoData: 无需处理")
        return {"action": "mask_border_zeros_as_nodata", "masked_pixels": total_masked}
    finally:
        ds = None


def _find_project_venv_python():
    root = get_project_root()
    candidates = [
        os.path.join(root, ".venv", "Scripts", "python.exe"),
        os.path.join(root, ".venv", "bin", "python3"),
        os.path.join(root, ".venv", "bin", "python"),
    ]
    for candidate in candidates:
        if os.path.isfile(candidate):
            return os.path.abspath(candidate)
    return None


def _run_project_venv_code(code, purpose):
    """在项目 venv 里执行一段 Python 代码并转发其输出.

    Metashape 内嵌 Python 没有 numpy/GDAL 绑定, 依赖它们的栅格处理
    (NDVI、边缘裁剪、金字塔等)统一派发到项目 venv 子进程执行。
    """
    python_exe = _find_project_venv_python()
    if python_exe is None:
        raise RuntimeError(f"Project venv Python not found; cannot run {purpose}.")

    root = get_project_root()
    env = build_gdal_venv_env()
    # 子进程 stdout 统一 utf-8, 避免管道下中文按 cp936 编出乱码
    # (与 aqmi/utils/venv_runner.py 一致)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = os.pathsep.join(
        [root] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else [])
    )
    result = subprocess.run(
        [python_exe, "-c", code],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
        cwd=root,
        env=env,
    )
    stdout = _decode_process_output(result.stdout)
    stderr = _decode_process_output(result.stderr)
    if stdout.strip():
        print(stdout.strip())
    if result.returncode != 0:
        message = stderr.strip() or stdout.strip()
        raise RuntimeError(message or f"{purpose} venv worker failed ({result.returncode})")


def _band_is_nodata_array(values, nodata):
    """Return boolean mask: True where the sample is NoData / empty."""
    import numpy as np

    invalid = ~np.isfinite(values)
    if nodata is not None:
        invalid |= values == nodata
    # Normalized MS white background (~65535/32768) and raw 65535.
    if np.issubdtype(values.dtype, np.floating):
        invalid |= values >= 1.5
    else:
        invalid |= values >= 65535
    return invalid


def find_allband_nodata_border_window(input_path, block_rows=512):
    """Return srcWin ``(x, y, w, h)`` trimming outer all-band-NoData margins.

    A pixel is empty only when **all** bands are NoData. Interior empty
    holes are kept; only the outer bounding box of non-empty pixels is used.
    """
    import numpy as np
    from osgeo import gdal

    os.environ.pop("GDAL_DRIVER_PATH", None)
    gdal.UseExceptions()

    ds = gdal.Open(input_path, gdal.GA_ReadOnly)
    if ds is None:
        raise RuntimeError(f"Unable to open raster: {input_path}")

    try:
        width, height, bands = ds.RasterXSize, ds.RasterYSize, ds.RasterCount
        if bands <= 0 or width <= 0 or height <= 0:
            raise RuntimeError(f"Invalid raster size/bands: {input_path}")

        nodata_values = [ds.GetRasterBand(i).GetNoDataValue() for i in range(1, bands + 1)]
        min_x, min_y = width, height
        max_x, max_y = -1, -1

        for y0 in range(0, height, block_rows):
            rows = min(block_rows, height - y0)
            # True where at least one band has valid data.
            any_valid = np.zeros((rows, width), dtype=bool)
            for band_index in range(1, bands + 1):
                band = ds.GetRasterBand(band_index)
                values = band.ReadAsArray(0, y0, width, rows)
                if values is None:
                    raise RuntimeError(f"Unable to read band {band_index}: {input_path}")
                invalid = _band_is_nodata_array(values, nodata_values[band_index - 1])
                any_valid |= ~invalid

            if not any_valid.any():
                continue

            ys, xs = np.where(any_valid)
            min_x = min(min_x, int(xs.min()))
            max_x = max(max_x, int(xs.max()))
            min_y = min(min_y, int(ys.min()) + y0)
            max_y = max(max_y, int(ys.max()) + y0)

        if max_x < min_x or max_y < min_y:
            raise RuntimeError(f"No valid multispectral pixels found: {input_path}")

        x, y = min_x, min_y
        w, h = max_x - min_x + 1, max_y - min_y + 1
        return (x, y, w, h, width, height)
    finally:
        ds = None


def trim_allband_nodata_border(input_path, output_path=None):
    """Crop outer margins where all bands are NoData; keep interior holes.

    If ``output_path`` is None or equals ``input_path``, replaces the input
    in place via a temporary file.
    """
    import gc
    import time as _time
    from osgeo import gdal

    os.environ.pop("GDAL_DRIVER_PATH", None)
    gdal.UseExceptions()

    if not os.path.exists(input_path):
        raise FileNotFoundError(f"Input raster not found: {input_path}")

    replace_in_place = output_path is None or os.path.abspath(output_path) == os.path.abspath(input_path)
    if replace_in_place:
        base, ext = os.path.splitext(input_path)
        output_path = f"{base}.edge_trim_tmp{ext or '.tif'}"

    parent = os.path.dirname(output_path)
    if parent:
        os.makedirs(parent, exist_ok=True)

    x, y, w, h, full_w, full_h = find_allband_nodata_border_window(input_path)
    if x == 0 and y == 0 and w == full_w and h == full_h:
        print("  边缘全波段NoData裁剪: 无需裁剪，保留原图")
        if not replace_in_place and os.path.abspath(output_path) != os.path.abspath(input_path):
            shutil.copy2(input_path, output_path)
        elif replace_in_place and os.path.exists(output_path):
            try:
                os.remove(output_path)
            except OSError:
                pass
        return {
            "action": "trim_allband_nodata_border",
            "cropped": False,
            "srcWin": [0, 0, full_w, full_h],
            "output_path": input_path if replace_in_place else output_path,
        }

    print(
        f"  边缘全波段NoData裁剪: srcWin=[{x}, {y}, {w}, {h}] "
        f"(原图 {full_w}x{full_h} → {w}x{h})"
    )
    translated = gdal.Translate(
        output_path,
        input_path,
        srcWin=[x, y, w, h],
        creationOptions=["COMPRESS=LZW", "TILED=YES", "BIGTIFF=IF_SAFER"],
    )
    if translated is None:
        raise RuntimeError(f"Failed to trim border NoData: {input_path}")
    translated = None

    _validate_output_file(output_path)

    final_path = input_path if replace_in_place else output_path
    if replace_in_place:
        gc.collect()
        for attempt in range(5):
            try:
                os.replace(output_path, input_path)
                break
            except PermissionError:
                if attempt == 4:
                    raise
                _time.sleep(1.0)
                gc.collect()
        final_path = input_path

    print(f"  边缘全波段NoData裁剪完成: {final_path}")
    return {
        "action": "trim_allband_nodata_border",
        "cropped": True,
        "srcWin": [x, y, w, h],
        "output_path": final_path,
    }


def trim_allband_nodata_border_via_venv(input_path, output_path=None):
    """Run ``trim_allband_nodata_border`` under the project venv."""
    code = (
        "from aqmi_ms.utils.gdal import trim_allband_nodata_border; "
        "trim_allband_nodata_border("
        f"{input_path!r}, {output_path!r}"
        ")"
    )
    _run_project_venv_code(code, "border trim")
    target = output_path or input_path
    _validate_output_file(target)
    return {"action": "trim_allband_nodata_border_via_venv", "output_path": target}


def compute_ndvi_raster_via_venv(
    input_path,
    output_path,
    red_band=None,
    nir_band=None,
    nodata_value=-9999.0,
):
    """Run ``compute_ndvi_raster`` under the project venv (for Metashape process)."""
    code = (
        "from aqmi_ms.utils.gdal import compute_ndvi_raster; "
        "compute_ndvi_raster("
        f"{input_path!r}, {output_path!r}, "
        f"red_band={red_band!r}, nir_band={nir_band!r}, "
        f"nodata_value={float(nodata_value)!r}"
        ")"
    )
    _run_project_venv_code(code, "NDVI")
    _validate_output_file(output_path)
    return {
        "action": "compute_ndvi_via_venv",
        "output_path": output_path,
    }


# 金字塔最少保留的顶层尺寸，继续缩放意义不大 (与 aqmi/utils/raster_preview 一致)
_MIN_TOP_LEVEL_SIZE = 512


def build_raster_pyramids(raster_path, resampling="AVERAGE"):
    """构建外置金字塔 (.ovr)，大幅加快 ArcMap 全分辨率打开速度.

    复制自 aqmi/utils/raster_preview.py 的同名函数(仅依赖 osgeo, 延迟 import),
    消除 aqmi_ms 运行期对 aqmi 包的反向依赖.
    """
    from pathlib import Path
    from osgeo import gdal

    raster_path = Path(raster_path)
    ovr_path = raster_path.with_name(raster_path.name + ".ovr")
    if ovr_path.is_file():
        # 基础影像在金字塔生成之后又被更新过（如重跑填白/增强、alpha 置不透明），
        # 旧金字塔内容已失真，必须重建
        if ovr_path.stat().st_mtime >= raster_path.stat().st_mtime:
            print(f"金字塔已存在，跳过: {ovr_path}")
            return True
        print(f"金字塔已过期（基础影像更新过），重建: {ovr_path}")
        try:
            ovr_path.unlink()
        except OSError as e:
            print(f"警告: 无法删除过期金字塔 {ovr_path}: {e}")
            return False

    dataset = gdal.Open(str(raster_path), gdal.GA_ReadOnly)
    if dataset is None:
        print(f"警告: 无法打开栅格，跳过金字塔: {raster_path}")
        return False

    try:
        width, height = dataset.RasterXSize, dataset.RasterYSize
        levels = []
        level = 2
        while max(width, height) // level > _MIN_TOP_LEVEL_SIZE and len(levels) < 8:
            levels.append(level)
            level *= 2
        if not levels:
            print(f"栅格较小，无需金字塔: {raster_path}")
            return True

        gdal.SetConfigOption("COMPRESS_OVERVIEW", "LZW")
        print(f"构建金字塔 ({raster_path.name}, 级别 {levels}) ...")
        dataset.BuildOverviews(resampling, levels)
        print(f"金字塔已生成: {ovr_path} "
              f"({ovr_path.stat().st_size / (1024 ** 3):.2f} GB)")
        return True
    except Exception as e:
        print(f"警告: 金字塔构建失败 {raster_path}: {e}")
        return False
    finally:
        dataset = None


def build_raster_pyramids_via_venv(raster_path):
    """Run ``build_raster_pyramids`` under the project venv (for Metashape process).

    Metashape 内嵌 Python 没有 osgeo, 必须像 NDVI 一样派发到项目 venv 执行;
    函数本体已在本模块(aqmi_ms.utils.gdal), 不再跨包依赖 aqmi.utils.raster_preview。
    """
    code = (
        "from aqmi_ms.utils.gdal import build_raster_pyramids; "
        f"build_raster_pyramids({raster_path!r})"
    )
    _run_project_venv_code(code, "pyramid building")
    return {"action": "build_raster_pyramids_via_venv", "output_path": raster_path}

