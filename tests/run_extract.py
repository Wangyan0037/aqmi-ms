r"""One-shot land parcel extraction from Metashape photos.

Runs the full chain in a single command:
1. Metashape joint pipeline (orthomosaic)
2. NoData crop of rgb.tif (aligned)
3. Land parcel extraction (downsampled 3m + CGCS2000 reprojection happens inside)

Extraction-only: pass --tif <..._rgb.tif> to start from an existing
orthomosaic. The script writes extract_3m.tif (CGCS2000 3-degree zone,
3 m/pixel, next to the input) and runs parcel extraction on that raster;
*_rgb_extract.tif is neither required nor produced.

Usage (PowerShell):
    .venv\Scripts\python.exe tests\run_extract.py --tif F:\Metashape\aqmi_service\output\test_20260911\80_rgb.tif
    .venv\Scripts\python.exe tests\run_extract.py --input F:\Project\Test20260709\80
    .venv\Scripts\python.exe tests\run_extract.py --input F:\Project\Test20260709\80 `
        --metashape-path F:\MetashapePro223-21752\metashape.exe
"""
import argparse
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path


def ensure_project_root_on_path():
    script_path = Path(__file__).resolve()
    project_root = script_path.parents[1]
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))
    return project_root


PROJECT_ROOT = ensure_project_root_on_path()

from aqmi.joint.run_pipeline_runner import process as run_joint_pipeline
from aqmi.extract.predict import (
    get_cgcs2000_3deg_cm_epsg,
    process as run_extract_process,
)
from aqmi.config import Config
from aqmi.postprocess.workflow import default_enhanced_path, default_extract_path, postprocess_joint_outputs

EXTRACT_3M_TIF_NAME = "extract_3m.tif"
EXTRACT_TARGET_RES_M = 3.0



def run_orthomosaic(input_dir: Path, output_tif: Path, args) -> Path:
    """Steps 1-2: joint pipeline + NoData crop + white fill + enhancement.

    Returns the extract tif path (parcel extraction input); the tif itself
    is produced by the pipeline via its extract_path argument.
    """
    enhanced_path = (
        Path(args.enhanced_output)
        if args.enhanced_output
        else default_enhanced_path(output_tif)
    )
    extract_tif = default_extract_path(output_tif)

    output_tif.parent.mkdir(parents=True, exist_ok=True)
    enhanced_path.parent.mkdir(parents=True, exist_ok=True)

    print("=== Step 1/2: Metashape joint pipeline ===")
    success = run_joint_pipeline(
        str(input_dir),
        str(output_tif),
        timeout=args.timeout,
        metashape_path=args.metashape_path,
        extract_path=str(extract_tif),
    )
    if not success:
        raise SystemExit("Metashape joint pipeline failed")

    if not output_tif.is_file():
        raise SystemExit(f"Joint output TIFF was not created: {output_tif}")

    print("=== Step 2/2: NoData crop + enhancement ===")
    result = postprocess_joint_outputs(
        output_tif,
        extract_path=extract_tif,
        enhanced_path=enhanced_path,
        crop_margins=tuple(args.crop_margins),
    )

    if result.extract_path is None:
        raise SystemExit(f"Extract TIFF not created by pipeline: {extract_tif}")
    return result.extract_path


def _ensure_pyramids(tif_path: Path) -> None:
    try:
        from aqmi.utils.raster_preview import build_raster_pyramids

        build_raster_pyramids(tif_path)
    except Exception as e:
        print(f"警告: 金字塔构建失败 {tif_path}: {e}")


def prepare_extract_3m(rgb_tif: Path, extract_3m_tif: Path) -> Path:
    """Warp an uncropped rgb.tif to the persistent extraction raster.

    CGCS2000 3-degree zone (chosen from the raster center) at 3 m/pixel,
    matching the temporary VRT that predict.process() builds internally,
    but kept on disk as extract_3m.tif instead of being discarded.
    """
    from osgeo import gdal, osr

    gdal.DontUseExceptions()

    if extract_3m_tif.is_file():
        print(f"extract_3m 已存在，直接复用: {extract_3m_tif}")
        _ensure_pyramids(extract_3m_tif)
        return extract_3m_tif

    ds = gdal.Open(str(rgb_tif))
    if ds is None:
        raise SystemExit(f"cannot open tif: {rgb_tif}")
    geotransform = ds.GetGeoTransform()
    center_x = geotransform[0] + ds.RasterXSize * geotransform[1] / 2
    center_y = geotransform[3] + ds.RasterYSize * geotransform[5] / 2
    src_srs = osr.SpatialReference(wkt=ds.GetProjection())
    ds = None

    if src_srs.IsProjected():
        dst_srs = src_srs
        print("输入已是投影坐标系，仅降采样到 3 米/像素")
    else:
        src_srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        wgs84_srs = osr.SpatialReference()
        wgs84_srs.ImportFromEPSG(4326)
        wgs84_srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        try:
            center_lon, center_lat, _ = osr.CoordinateTransformation(
                src_srs, wgs84_srs).TransformPoint(center_x, center_y, 0)
        except Exception:
            center_lon, center_lat = center_x, center_y
        target_epsg, central_meridian = get_cgcs2000_3deg_cm_epsg(center_lon)
        dst_srs = osr.SpatialReference()
        dst_srs.ImportFromEPSG(target_epsg)
        print(f"重投影+降采样: CGCS2000 / 3-degree Gauss-Kruger CM {central_meridian}E "
              f"(EPSG:{target_epsg}), {EXTRACT_TARGET_RES_M:g} 米/像素")

    warped = gdal.Warp(
        str(extract_3m_tif), str(rgb_tif), dstSRS=dst_srs, format="GTiff",
        xRes=EXTRACT_TARGET_RES_M, yRes=EXTRACT_TARGET_RES_M,
        resampleAlg="bilinear", creationOptions=["COMPRESS=DEFLATE"],
    )
    if warped is None:
        raise SystemExit(f"gdal.Warp failed: {rgb_tif} -> {extract_3m_tif}")
    warped = None
    print(f"已输出提取影像: {extract_3m_tif}")

    _ensure_pyramids(extract_3m_tif)
    return extract_3m_tif


def run_extraction(extract_tif: Path, extract_output_dir: Path) -> Path:
    """Run land parcel extraction on the 3 m extraction raster (extract_3m.tif).

    predict.process() consumes a folder of tifs; copy the tif into a temp
    input folder, run, and return the output shapefile path.
    """
    config = Config.get_config()
    model_path = (
        config.model.dry_land_model_path
        if config.model and config.model.dry_land_model_path
        else str(PROJECT_ROOT / "Model-dry_land.pt")
    )
    if not os.path.exists(model_path):
        raise SystemExit(f"dry-land model file does not exist: {model_path}")

    tmp_in = None
    try:
        tmp_in = tempfile.mkdtemp(prefix="aqmi_extract_", dir=config.tmp_path)
        dst = Path(tmp_in) / extract_tif.name
        shutil.copy2(extract_tif, dst)
        print(f"extraction input:  {dst}")
        print(f"extraction output: {extract_output_dir}")

        start = time.time()
        ok = run_extract_process(tmp_in, str(extract_output_dir))
        elapsed = time.time() - start
    finally:
        if tmp_in is not None:
            shutil.rmtree(tmp_in, ignore_errors=True)

    if not ok:
        raise SystemExit("land parcel extraction failed")

    shp_files = sorted(extract_output_dir.glob("*.shp"))
    if not shp_files:
        raise SystemExit(f"no shapefile produced in {extract_output_dir}")
    print(f"\nland parcel extraction finished in {elapsed:.1f}s")
    for shp in shp_files:
        print(f"  {shp}")
    return shp_files[0]


def parse_args():
    parser = argparse.ArgumentParser(
        description="One-shot: Metashape orthomosaic + land parcel extraction "
                    "(or extract from an existing rgb_extract.tif via --tif)."
    )
    parser.add_argument("--input", help="Input photo folder, e.g. F:/Project/.../80")
    parser.add_argument(
        "--tif",
        help="Existing rgb.tif to extract parcels from directly; writes "
             "extract_3m.tif next to it and skips the Metashape joint + crop steps.",
    )
    parser.add_argument(
        "--output",
        help="Orthomosaic GeoTIFF path (required with --input, "
             "defaults to output/<basename(input)>_rgb.tif).",
    )
    parser.add_argument("--enhanced-output", help="Enhanced GeoTIFF path (optional).")
    parser.add_argument("--extract-output", help="Shapefile output dir "
                        "(defaults to <output or tif dir>/<basename>_extract_land).")
    parser.add_argument("--metashape-path", help="metashape.exe path, "
                                                "falls back to config.toml.")
    parser.add_argument("--timeout", type=int, default=240 * 60 * 60,
                        help="Metashape timeout seconds, 0 for unlimited (default 240h).")
    parser.add_argument("--crop-margins", type=int, nargs=4,
                        metavar=("TOP", "BOTTOM", "LEFT", "RIGHT"),
                        default=(800, 800, 1200, 1200),
                        help="Extra crop pixels after NoData trimming. "
                             "Default: 800 800 1200 1200.")
    args = parser.parse_args()

    if not args.tif and not args.input:
        parser.error("either --input (photo folder) or --tif (rgb_extract.tif) is required")
    if args.tif and args.input:
        parser.error("--tif and --input are mutually exclusive")

    if args.tif:
        tif_path = Path(args.tif)
        if not tif_path.is_file():
            raise SystemExit(f"TIFF not found: {tif_path}")
        return args, tif_path

    args.output = args.output or str(PROJECT_ROOT / "output" / f"{Path(args.input).name}_rgb.tif")
    return args, default_extract_path(Path(args.output))


def main():
    args, tif_path = parse_args()

    if args.tif:
        extract_3m_tif = tif_path.parent / EXTRACT_3M_TIF_NAME
        prepare_extract_3m(tif_path, extract_3m_tif)
        extract_tif = extract_3m_tif
        default_output_dir = tif_path.parent / f"{tif_path.stem}_land"
    else:
        extract_tif = run_orthomosaic(Path(args.input), Path(args.output), args)
        default_output_dir = extract_tif.parent / f"{extract_tif.stem}_land"

    extract_output_dir = (
        Path(args.extract_output) if args.extract_output else default_output_dir
    )
    extract_output_dir.mkdir(parents=True, exist_ok=True)

    print("\n=== Land parcel extraction ===")
    run_extraction(extract_tif, extract_output_dir)
    print("Done.")


if __name__ == "__main__":
    main()
