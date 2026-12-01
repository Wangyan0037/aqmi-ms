# Metashape 可见光正射 Pipeline

本目录是 `aqmi_service` 内的可见光（RGB）正射管线（`aqmi.joint`），由 Metashape Python API 非交互执行。  
服务端入口：`POST /qt`、`POST /process`（`processType=visible|both|auto`）。

多光谱流程见 [`aqmi_ms/joint/README.md`](../../aqmi_ms/joint/README.md)。

## 目录结构

```
aqmi/joint/
├── Metashape_Workflow/       # 单步工作流（导入/匹配/对齐/…/导出）
├── pipeline_noninteract.py   # Metashape 内执行的主流水线
├── run_pipeline_runner.py    # 用 metashape.exe -r 拉起 pipeline（Python 侧）
├── export_english_report.py  # 处理报告 PDF
├── pdf_text_replacer.py      # 可选：PDF 文本替换
└── logs/                     # 运行日志（本地生成，勿提交）
```

雾检测不在本目录，见 `aqmi/qt/fog_detect/`。

## 处理流程

导入照片 → 匹配 → 对齐 → 优化 → 深度图 → 点云 → DEM → 正射 → 导出 GeoTIFF → 处理报告（固定生成，失败仅告警）。

导出后的裁切 / 匀光匀色由 `aqmi/postprocess/` 完成（服务 `/qt` 链路或 `tests/run_joint_postprocess.py`）。

## 命令行用法

仓库根目录：

```bash
# 直接由 Metashape 跑主流水线
metashape.exe -r aqmi/joint/pipeline_noninteract.py ^
    F:/path/to/photos ^
    --export-path F:/Metashape/aqmi_service/output/result_rgb.tif

# 一键正射 + 后处理（裁切/匀光；内部调用 run_pipeline_runner.process）
uv run python tests/run_joint_postprocess.py ^
    --input F:/path/to/photos ^
    --output F:/Metashape/aqmi_service/output/demo_rgb.tif
```

## Python 调用

```python
from aqmi.joint.run_pipeline_runner import process

ok = process(
    photos_folder=r"F:/data/photos",
    export_path=r"F:/Metashape/aqmi_service/output/result_rgb.tif",
    metashape_path=None,  # None 时从环境变量 / config.toml 解析
)
```

## 工作流模块（`Metashape_Workflow/`）

| 模块 | 作用 |
|------|------|
| `import_photos.py` | 递归导入航拍影像 |
| `match_photos.py` / `align_cameras.py` / `optimize_cameras.py` | 匹配、对齐、优化 |
| `build_depth_maps.py` / `build_point_cloud.py` | 深度图、密集点云 |
| `build_dem.py` / `build_orthomosaic.py` / `export_orthomosaic.py` | DEM、正射、导出 |

可在 Metashape 脚本环境中按需单独 `import` 调用；批处理优先用 `pipeline_noninteract` / `run_pipeline_runner`。

## 产出说明

- 最终 RGB GeoTIFF（路径由 `--export-path` 决定）
- 常配套：`*_extract.tif`（提取用）、`*_enhanced.tif`（匀光后，后处理生成）
- `processing_report.pdf`（固定生成, 失败仅告警不中断; 语言跟 Metashape 界面语言）
- 中间 `.psx` 阶段备份由管线策略管理，完成后可能清理

## 注意

- 路径建议用绝对路径；大任务注意内存/磁盘与 runner `--timeout`
- Metashape 路径：`--metashape-path`、`METASHAPE_SOFTWARE_PATH` 或 `config.toml`
- 导出坐标系：缺省按工程坐标系（无人机 WGS84 经纬度）不重投影；`--epsg cgcs2000`
  自动选 CGCS2000 三度带（4534–4554），`--epsg wgs84` 自动选 WGS84 UTM 带（326xx），
  `--epsg <EPSG码>` 显式指定
- 省内存/接缝线选项：`--workitem-size-cameras`（匹配/深度图单任务相机数上限，
  Metashape 2.1+，旧版本自动忽略）；接缝线优化默认开启，
  大测区内存紧张时用 `--no-refine-seamlines` 关闭（曾在超大测区致内存崩溃）
