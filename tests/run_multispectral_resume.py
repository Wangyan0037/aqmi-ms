"""Resume a failed multispectral run from its saved project.

The main pipeline auto-detects completed stages (photos / tie points /
alignment / depth maps / dense cloud / DEM / orthomosaic / final products)
and skips them, continuing from the first unfinished stage.

Usage::

    uv run python tests/run_multispectral_resume.py \
        --input "F:\\Project\\20260913" \
        --project output/20260913_caobuhu/multispectral_project.psx \
        --output output/20260913_caobuhu/ms.tif \
        --cropped-output output/20260913_caobuhu/ms_cropped.tif
"""

import argparse
import subprocess
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
PIPELINE_SCRIPT = PROJECT_ROOT / "aqmi_ms" / "joint" / "pipeline_with_crop.py"

# 与 run_multispectral_full.py 保持一致: 校验函数与 metashape 路径解析复用
from run_multispectral_full import resolve_metashape_path, validate_output


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Resume multispectral pipeline from a saved project"
    )
    parser.add_argument("--input", required=True,
                        help="Input photo folder (only used if photos are missing "
                             "from the project)")
    parser.add_argument("--project", required=True, help="Saved .psx project path")
    parser.add_argument("--output", required=True, help="Multispectral reflectance TIFF output")
    parser.add_argument("--cropped-output", help="Smart-cropped TIFF output (optional)")
    parser.add_argument("--ndvi-follow-crop", action="store_true",
                        help="NDVI 跟随裁剪范围: 裁剪成功后按裁剪成品重算并覆盖 "
                             "ms_ndvi.tif; 未裁剪/跳过时保持原生范围(默认)")
    parser.add_argument("--refine-seamlines", action=argparse.BooleanOptionalAction,
                        default=None,
                        help="接缝线优化(多光谱默认关闭: multiplane 开启实测报 Empty orthomosaic)")
    parser.add_argument("--build-pyramids", action=argparse.BooleanOptionalAction,
                        default=True,
                        help="为最终产物构建外置金字塔(.ovr) (默认开启)")
    parser.add_argument("--skip-normalize-reflectance", action="store_true")
    parser.add_argument("--reflectance-divisor", type=int, default=32768)
    parser.add_argument("--epsg", default=None,
                        help="数字=显式EPSG; cgcs2000=自动CGCS2000三度带; wgs84/utm=自动UTM; 缺省不重投影")
    parser.add_argument("--match-downscale", type=int, default=None,
                        help="照片匹配分辨率档位; 缺省1(High)")
    parser.add_argument("--depth-downscale", type=int, default=None,
                        help="深度图分辨率档位; 缺省2(High)")
    parser.add_argument("--workitem-size-cameras", type=int, default=None,
                        help="匹配/深度图单任务相机数上限(Metashape 2.1+), 降低可省内存")
    parser.add_argument(
        "--metashape-path",
        default=None,
        help="Path to metashape.exe; 缺省回退环境变量 AQMI_METASHAPE_SOFTWARE_PATH / METASHAPE_SOFTWARE_PATH, 再回退 config.toml",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=0,
        help="Timeout in seconds; 0 means unlimited",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="不过滤Metashape内部逐相机日志(默认过滤刷屏行, 全量仍写入日志文件)",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()

    input_dir = Path(args.input)
    project_path = Path(args.project)
    output_path = Path(args.output)
    metashape_path = resolve_metashape_path(args.metashape_path)

    for path, description in (
        (input_dir, "Input photo folder"),
        (project_path, "Project"),
        (metashape_path, "Metashape executable"),
        (PIPELINE_SCRIPT, "Pipeline script"),
    ):
        if not path.exists():
            raise SystemExit(f"{description} does not exist: {path}")

    output_path.parent.mkdir(parents=True, exist_ok=True)

    command = [
        str(metashape_path),
        "-r",
        str(PIPELINE_SCRIPT),
        str(input_dir),
        "--export-path",
        str(output_path),
        "--resume-project",
        str(project_path),
        "--reflectance-divisor",
        str(args.reflectance_divisor),
    ]
    if args.cropped_output:
        command.extend(["--crop-output", str(args.cropped_output)])
    if args.ndvi_follow_crop:
        command.append("--ndvi-follow-crop")
    if args.match_downscale is not None:
        command.extend(["--match-downscale", str(args.match_downscale)])
    if args.depth_downscale is not None:
        command.extend(["--depth-downscale", str(args.depth_downscale)])
    if args.workitem_size_cameras is not None:
        command.extend(["--workitem-size-cameras", str(args.workitem_size_cameras)])
    if args.refine_seamlines is True:
        command.append("--refine-seamlines")
    elif args.refine_seamlines is False:
        command.append("--no-refine-seamlines")
    if not args.build_pyramids:
        command.append("--no-build-pyramids")
    if args.skip_normalize_reflectance:
        command.append("--skip-normalize-reflectance")
    if args.epsg:
        command.extend(["--epsg", str(args.epsg)])

    print("AQMI project root:", PROJECT_ROOT)
    print("Input photos:", input_dir)
    print("Project:", project_path)
    print("Multispectral output:", output_path)
    if args.cropped_output:
        print("Smart crop output:", args.cropped_output)
    print("Command:", subprocess.list2cmdline(command))
    print()

    # Metashape 2.x 无内部日志开关: 全量输出写日志文件, 控制台回显过滤后的行
    from aqmi.utils.metashape_output import run_metashape_filtered

    log_path = output_path.parent / "metashape_ms_resume_run.log"
    print(f"完整日志: {log_path}")

    returncode, _ = run_metashape_filtered(
        command,
        cwd=str(PROJECT_ROOT),
        timeout=args.timeout if args.timeout > 0 else None,
        log_path=str(log_path),
        verbose=args.verbose,
    )

    if returncode != 0:
        raise SystemExit(
            f"Resume pipeline failed with exit code {returncode} (完整日志: {log_path})"
        )

    validate_output(output_path)

    from aqmi_ms.utils.gdal import default_ndvi_output_path

    ndvi_path = Path(default_ndvi_output_path(str(output_path)))
    if ndvi_path.is_file():
        validate_output(ndvi_path)
        print(f"NDVI output: {ndvi_path} ({ndvi_path.stat().st_size} bytes)")
    else:
        # 与 run_multispectral_full 的校验口径一致: NDVI 缺失视为异常
        raise RuntimeError(f"Expected NDVI output was not created: {ndvi_path}")

    if args.cropped_output:
        cropped_path = Path(args.cropped_output)
        if cropped_path.is_file():
            validate_output(cropped_path)
            print(f"Smart crop output: {cropped_path} ({cropped_path.stat().st_size} bytes)")
        else:
            print("跳过裁剪：未生成裁剪输出（测区非轴对齐矩形时为预期行为）")

    print()
    print("Multispectral resume succeeded.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
