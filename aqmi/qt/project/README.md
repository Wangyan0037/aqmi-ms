# 航拍质量 — 工程/姿态分析（`aqmi.qt.project`）

从航拍照片 EXIF/XMP 提取姿态与足迹信息，做倾斜/旋偏、覆盖度、重叠度、航线等分析，并生成文本报告。由 QT 质量管线调用；也可单独跑文件夹。

## 文件

| 文件 | 作用 |
|------|------|
| `project_detection.py` | 入口：扫文件夹 → 分析 → 写报告 |
| `exif_extractor.py` | EXIF/XMP 提取 |
| `geo_utils.py` | 地理计算、正射透明/漏洞计数等 |
| `tilt_swing_analyzer.py` | 倾斜角 / 旋偏角 |
| `coverage_analyzer.py` | 覆盖度 |
| `overlap_analyzer.py` | 前后向 / 旁向重叠 |
| `flight_path_analyzer.py` | 航线弯曲、分段等 |
| `report_generator.py` | 汇总报告 |

## 用法

```python
from aqmi.qt.project.project_detection import process_folder_and_report

process_folder_and_report(
    folder_dir=r"F:/path/to/photos",
    output_dir=r"F:/Metashape/aqmi_service/tests/output/project",
)
```

手测脚本：`tests/test_project.py`（需准备 `tests/data/project` 或改路径）。

完整质量参数（重叠度、覆盖度等汇总）走 `aqmi.qpipline.quality_pipline.QualityPipeline`，见 `tests/test_qparam.py`。
