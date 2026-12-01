"""Multispectral reflectance normalization helpers."""

import os
import shutil


def extract_multispectral_bands(input_path, output_path, bands=None):
    """Extract reflectance bands and remove RGB/alpha companions when present."""
    try:
        from aqmi_ms.utils.gdal import (
            extract_raster_bands,
            get_raster_band_count,
            resolve_multispectral_band_indices,
        )

        total_bands = get_raster_band_count(input_path)
        print("=" * 50)
        print("Extracting multispectral bands")
        print(f"Input band count: {total_bands}")

        if bands is None:
            bands = resolve_multispectral_band_indices(input_path)
        print(f"Bands to keep: {bands}")

        if bands == list(range(1, total_bands + 1)):
            print("Input already appears to contain only multispectral bands; copying without extraction")
            parent_dir = os.path.dirname(output_path)
            if parent_dir:
                os.makedirs(parent_dir, exist_ok=True)
            if os.path.abspath(input_path) != os.path.abspath(output_path):
                shutil.copy2(input_path, output_path)
            return True

        extract_raster_bands(input_path, output_path, bands=bands)
        print(f"Multispectral band extraction completed: {output_path}")
        return True

    except Exception as e:
        print(f"Multispectral band extraction failed: {e}")
        import traceback
        traceback.print_exc()
        return False


def normalize_reflectance_with_gdal(input_path, output_path, divisor=32768):
    """Normalize Metashape uint16 reflectance encoding to Float32 reflectance values."""
    try:
        from aqmi_ms.utils.gdal import normalize_multispectral_raster

        print("=" * 50)
        print("Starting multispectral reflectance normalization")
        print(f"\n--- 反射率归一化参数设置 ---")
        print(f"  归一化除数: {divisor} (对应16位传感器DN值范围 0-{divisor})")
        print(f"  输出类型: Float32 (0-1反射率值)")
        print(f"  输入: {input_path}")
        print(f"  输出: {output_path}")
        print(f"  说明: 如输入已为Float32反射率(≤1.0)，则直接转换格式不缩放")

        result = normalize_multispectral_raster(input_path, output_path, divisor=divisor)
        if result.get("action") == "copy_float32_already_normalized":
            print("Input already looks like normalized reflectance; copied as Float32 without scaling")
        else:
            print("Reflectance normalization completed")
        print("Output data type: Float32")
        return True

    except Exception as e:
        print(f"Reflectance normalization failed: {e}")
        return False


def get_normalized_orthomosaic_path(export_path):
    base, ext = os.path.splitext(export_path)
    return f"{base}_normalized{ext or '.tif'}"


def trim_border_allband_nodata(input_path):
    """Trim outer margins where all bands are NoData; keep interior holes.

    Always runs under the project venv (Metashape Python has no GDAL/NumPy).
    Replaces ``input_path`` in place on success. Returns True/False.
    """
    try:
        from aqmi_ms.utils.gdal import trim_allband_nodata_border_via_venv

        print("=" * 50)
        print("Trim outer all-band NoData margins")
        print(f"  输入/输出: {input_path}")
        print("  规则: 仅裁掉四周全波段NoData，中间全波段NoData空洞保留")
        print("  方式: 项目 venv")

        trim_allband_nodata_border_via_venv(input_path, output_path=None)

        print(f"边缘全波段NoData裁剪完成: {input_path}")
        return True

    except Exception as e:
        print(f"Border all-band NoData trim failed: {e}")
        import traceback
        traceback.print_exc()
        return False


def export_ndvi_with_gdal(input_path, output_path=None, red_band=None, nir_band=None):
    """Export NDVI GeoTIFF beside the multispectral reflectance product.

    Always runs under the project venv (Metashape Python has no GDAL/NumPy).
    """
    try:
        from aqmi_ms.utils.gdal import (
            compute_ndvi_raster_via_venv,
            default_ndvi_output_path,
        )

        if output_path is None:
            output_path = default_ndvi_output_path(input_path)

        print("=" * 50)
        print("Computing NDVI index")
        print(f"  输入: {input_path}")
        print(f"  输出: {output_path}")
        print("  公式: (NIR - Red) / (NIR + Red)")
        print("  后处理: 与边沿连通的0→NoData，中间0保留")
        print("  方式: 项目 venv")

        compute_ndvi_raster_via_venv(
            input_path,
            output_path,
            red_band=red_band,
            nir_band=nir_band,
        )

        print(f"NDVI 输出: {output_path}")
        return output_path

    except Exception as e:
        print(f"NDVI export failed: {e}")
        import traceback
        traceback.print_exc()
        return None
