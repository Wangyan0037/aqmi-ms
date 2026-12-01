"""Run the complete multispectral pipeline and smart crop integration test."""

import argparse
import os
import subprocess
import sys
import threading
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "output" / "test_20260709"


def resolve_metashape_path(cli_value):
    """多光谱链路的 metashape.exe 解析: CLI > 环境变量 > config.toml > 报错.

    与可见光链路(aqmi/joint/run_pipeline_runner)的回退口径对齐,
    不再依赖单机硬编码路径。
    """
    if cli_value:
        return Path(cli_value)
    env = (os.environ.get("AQMI_METASHAPE_SOFTWARE_PATH")
           or os.environ.get("METASHAPE_SOFTWARE_PATH"))
    if env:
        return Path(env)
    try:
        from aqmi.config import Config

        configured = Config.get_config().metashape_software_path
        if configured:
            return Path(configured)
    except Exception:
        pass
    raise SystemExit(
        "未指定 metashape.exe: 请用 --metashape-path, 或设置环境变量 "
        "AQMI_METASHAPE_SOFTWARE_PATH / METASHAPE_SOFTWARE_PATH, "
        "或在 config.toml 配置 metashape_software_path"
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run the complete multispectral pipeline and smart crop"
    )
    parser.add_argument("--input", required=True, help="Input photo folder")
    parser.add_argument(
        "--output",
        default=str(DEFAULT_OUTPUT_DIR / "80_ms.tif"),
        help="Multispectral reflectance TIFF output",
    )
    parser.add_argument(
        "--cropped-output",
        default=None,
        help="Smart-cropped multispectral TIFF output; 缺省不裁剪 (--no-crop)",
    )
    parser.add_argument(
        "--ndvi-follow-crop",
        action="store_true",
        help="NDVI 跟随裁剪范围: 裁剪成功后按裁剪成品重算并覆盖 ms_ndvi.tif; "
             "未裁剪/跳过时保持原生范围(默认)",
    )
    parser.add_argument(
        "--metashape-path",
        default=None,
        help="Path to metashape.exe; 缺省回退环境变量 AQMI_METASHAPE_SOFTWARE_PATH / METASHAPE_SOFTWARE_PATH, 再回退 config.toml",
    )
    parser.add_argument(
        "--skip-calibrate-reflectance",
        action="store_true",
        help="Skip reflectance calibration when no irradiance sensor is available",
    )
    parser.add_argument(
        "--skip-normalize-reflectance",
        action="store_true",
        help="跳过反射率归一化步骤（保留原始DN值）",
    )
    parser.add_argument(
        "--reflectance-divisor",
        type=int,
        default=32768,
        help="反射率归一化除数，默认32768",
    )
    parser.add_argument(
        "--match-downscale",
        type=int,
        default=None,
        help="照片匹配分辨率档位; 缺省1(High)",
    )
    parser.add_argument(
        "--depth-downscale",
        type=int,
        default=None,
        help="深度图分辨率档位; 缺省2(High)",
    )
    parser.add_argument(
        "--workitem-size-cameras",
        type=int,
        default=None,
        help="匹配/深度图单任务相机数上限(Metashape 2.1+), 降低可省内存",
    )
    parser.add_argument(
        "--refine-seamlines",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="接缝线优化(多光谱默认关闭: multiplane 开启实测报 Empty orthomosaic)",
    )
    parser.add_argument(
        "--build-pyramids",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="为最终产物构建外置金字塔(.ovr)，加快ArcMap打开 (默认开启)",
    )
    parser.add_argument(
        "--epsg",
        default=None,
        help="导出重投影: 数字如 4546 显式指定 EPSG; cgcs2000=自动选CGCS2000三度带; wgs84/utm=自动选WGS84 UTM带; 缺省不重投影(工程坐标系 WGS84)",
    )
    parser.add_argument(
        "--resume-project",
        default=None,
        help="断点恢复: 已保存的 .psx 工程路径; 自动检测已完成阶段并逐级跳过",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="不过滤Metashape内部逐相机日志(默认过滤刷屏行, 全量仍写入日志文件)",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=0,
        help="Timeout in seconds; 0 means unlimited",
    )
    return parser


def validate_output(path: Path) -> None:
    if not path.is_file():
        raise RuntimeError(f"Expected output was not created: {path}")
    if path.stat().st_size <= 0:
        raise RuntimeError(f"Output file is empty: {path}")


def main() -> int:
    args = build_parser().parse_args()

    input_dir = Path(args.input)
    output_path = Path(args.output)
    cropped_output_path = Path(args.cropped_output) if args.cropped_output else None
    metashape_path = resolve_metashape_path(args.metashape_path)
    pipeline_script = PROJECT_ROOT / "aqmi_ms" / "joint" / "pipeline_with_crop.py"

    for path, description in (
        (input_dir, "Input folder"),
        (metashape_path, "Metashape executable"),
        (pipeline_script, "Multispectral pipeline script"),
    ):
        if not path.exists():
            raise SystemExit(f"{description} does not exist: {path}")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    if cropped_output_path:
        cropped_output_path.parent.mkdir(parents=True, exist_ok=True)

    command = [
        str(metashape_path),
        "-r",
        str(pipeline_script),
        str(input_dir),
        "--export-path",
        str(output_path),
        "--reflectance-divisor",
        str(args.reflectance_divisor),
        # crop-extra-*-px 不传: 走 pipeline_with_crop 默认留边(上下 900/左右 1000 外扩)
    ]

    if args.skip_normalize_reflectance:
        command.append("--skip-normalize-reflectance")

    if cropped_output_path:
        command.extend(["--crop-output", str(cropped_output_path)])
    else:
        command.append("--no-crop")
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
    if args.resume_project:
        command.extend(["--resume-project", args.resume_project])
    if args.epsg:
        command.extend(["--epsg", str(args.epsg)])
    if args.verbose:
        command.append("--verbose")

    if args.skip_calibrate_reflectance:
        command.append("--skip-calibrate-reflectance")

    print("AQMI project root:", PROJECT_ROOT)
    print("Input:", input_dir)
    print("Metashape:", metashape_path)
    print("Pipeline:", pipeline_script)
    print("Multispectral output:", output_path)
    print("Smart crop output:", cropped_output_path if cropped_output_path else "(未指定，不裁剪)")
    print("Command:", subprocess.list2cmdline(command))
    print()

    # Metashape 2.x 无内部日志开关: 子进程输出全量写日志文件,
    # 控制台经 aqmi.utils.metashape_output 过滤后回显 (--verbose 关闭过滤)
    from aqmi.utils.metashape_output import run_metashape_filtered

    log_path = output_path.parent / "metashape_ms_run.log"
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
            f"Multispectral pipeline failed with exit code {returncode} "
            f"(完整日志: {log_path})"
        )

    validate_output(output_path)

    from aqmi_ms.utils.gdal import default_ndvi_output_path

    ndvi_path = Path(default_ndvi_output_path(str(output_path)))

    print()
    print("Multispectral full test succeeded.")
    print(f"Multispectral output: {output_path} ({output_path.stat().st_size} bytes)")
    if ndvi_path.is_file():
        validate_output(ndvi_path)
        print(f"NDVI output: {ndvi_path} ({ndvi_path.stat().st_size} bytes)")
    else:
        raise RuntimeError(f"Expected NDVI output was not created: {ndvi_path}")
    if cropped_output_path:
        if cropped_output_path.is_file():
            validate_output(cropped_output_path)
            print(
                f"Smart crop output: {cropped_output_path} "
                f"({cropped_output_path.stat().st_size} bytes)"
            )
        else:
            print(
                f"跳过裁剪：未生成 {cropped_output_path} "
                f"（测区非轴对齐矩形时为预期行为）"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
