# Metashape 多光谱 Pipeline

## 概述

多光谱数据处理流程，基于 Metashape Python API 实现的非交互式完整自动化管线。

## 与可见光流程的差异

| 步骤 | 可见光 (aqmi_service) | 多光谱 (aqmi_ms_service) |
|------|----------------------|--------------------------|
| 1 | 导入照片 | 导入多光谱照片 |
| 2 | 照片匹配 | 反射率校准 (光照传感器) |
| 3 | 相机对齐 | 保存工程 |
| 4 | 相机优化 | 照片匹配 |
| 5 | 深度图生成 | 相机对齐 |
| 6 | 点云生成 | 相机优化 |
| 7 | DEM生成 | 密集点云 (深度图+点云) |
| 8 | 正射影像生成 | DEM生成 |
| 9 | 导出正射影像 | 正射影像生成 |
| 10 | 坐标转换 | 导出正射影像 (无Alpha通道) |
| 11 | 图像增强 | 归一化反射率 |

## 使用方法

```bash
# 完整流程（包含反射率校准和归一化）
F:/MetashapePro223-21752/metashape.exe -r pipeline_noninteract.py \
    F:/path/to/multispectral/photos \
    --export-path F:/Metashape/aqmi_ms_service/output/result.tif

# 跳过反射率校准（适用于无光照传感器的数据）
F:/MetashapePro223-21752/metashape.exe -r pipeline_noninteract.py \
    F:/path/to/multispectral/photos \
    --export-path F:/Metashape/aqmi_ms_service/output/result.tif \
    --skip-calibrate-reflectance

# 使用 Python 调用
from aqmi_ms.joint.run_pipeline_runner import process

process(
    photos_folder="F:/data/multispectral",
    export_path="F:/Metashape/aqmi_ms_service/output/result.tif",
    skip_calibrate_reflectance=False,
    skip_normalize_reflectance=False,
)
```
