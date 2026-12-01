"""Apply AQMI raster post-processing to existing joint outputs."""
import argparse
import os
import sys
from pathlib import Path


_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from aqmi.postprocess.workflow import (
    add_enhance_arguments,
    build_enhance_options,
    default_enhanced_path,
    default_extract_path,
    postprocess_joint_outputs,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Crop joint output rasters and enhance rgb.tif")
    parser.add_argument("--rgb", required=True, help="RGB orthomosaic TIFF")
    parser.add_argument("--extract", help="Optional rgb_extract.tif; defaults to <rgb>_extract.tif")
    parser.add_argument("--enhanced-output", help="Enhanced RGB TIFF; defaults to <rgb>_enhanced.tif")
    parser.add_argument(
        "--crop-margins",
        type=int,
        nargs=4,
        metavar=("TOP", "BOTTOM", "LEFT", "RIGHT"),
        default=(0, 0, 0, 0),
        help="Extra crop pixels after NoData trimming. Default: 0 0 0 0 (input is expected "
             "to be already cropped by run_joint_postprocess.py; pass margins explicitly to crop a raw orthomosaic).",
    )
    parser.add_argument(
        "--build-pyramids",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="为原图/裁剪/匀光成果构建外置金字塔(.ovr)，加快ArcMap打开 (默认开启)",
    )
    add_enhance_arguments(parser)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    rgb = Path(args.rgb)
    extract = Path(args.extract) if args.extract else default_extract_path(rgb)
    enhanced = Path(args.enhanced_output) if args.enhanced_output else default_enhanced_path(rgb)

    enhance_options = build_enhance_options(args)
    if enhance_options:
        print("Enhance options:", enhance_options)
    else:
        print("Enhance options: (defaults)")

    result = postprocess_joint_outputs(
        rgb,
        extract_path=extract,
        enhanced_path=enhanced,
        crop_margins=tuple(args.crop_margins),
        enhance_options=enhance_options,
        build_pyramids=args.build_pyramids,
    )
    print("Postprocess complete")
    print("RGB TIFF (原图):", result.rgb_path)
    print("Cropped TIFF:", result.cropped_path or "skipped")
    print("Extract TIFF:", result.extract_path or "not found")
    print("Enhanced TIFF:", result.enhanced_path)
    print("Crop window:", result.crop_window)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
