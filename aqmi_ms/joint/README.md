# Metashape 多光谱 Pipeline

本目录是 `aqmi_service` 内的多光谱正射管线（`aqmi_ms.joint`），由 Metashape Python API 非交互执行。  
服务端入口：`POST /multispectral`、`POST /process`（`processType=multispectral|both|auto`）。

## 与可见光流程的差异

| 步骤 | 可见光 (`aqmi/joint`) | 多光谱 (`aqmi_ms/joint`) |
|------|----------------------|--------------------------|
| 1 | 导入照片 | 导入多光谱照片 |
| 2 | 照片匹配 | 反射率校准（光照/太阳传感器） |
| 3 | 相机对齐 | 照片匹配 → 相机对齐 → 优化 |
| 4 | 深度图 / 点云 / DEM / 正射 | 密集点云 → DEM → 正射 |
| 5 | 导出 RGB + 后处理增强 | 导出 4 波段反射率（Float32 0–1） |
| 6 | — | 边缘全波段 NoData 裁边 → NDVI |
| 7 | — | 可选智能裁剪 `*_ms_cropped.tif` |

说明：NDVI 由项目 `.venv`（GDAL/NumPy）计算，不依赖 Metashape 内置 Python；输入为裁边后的 `*_ms.tif`（不是 cropped）。

## 入口脚本

| 脚本 | 作用 |
|------|------|
| `pipeline_noninteract.py` | 完整正射：校准 → 匹配对齐 → DEM/正射 → 归一化 → 裁边 → NDVI |
| `pipeline_with_crop.py` | 上述流程 + Phase2 智能裁剪（`run_smart_crop`） |
| `run_smart_crop.py` | 仅对已有工程 + 正射做智能裁剪 |
| `run_smart_crop_worker.py` | venv 侧裁剪 worker（勿直接用 Metashape 跑） |

详细裁剪说明见 [SMART_CROP_GUIDE.md](SMART_CROP_GUIDE.md)。

## 命令行用法

在仓库根目录、用本机 `metashape.exe` 调用（路径按环境修改）：

```bash
# 仅正射 + NDVI
metashape.exe -r aqmi_ms/joint/pipeline_noninteract.py ^
    F:/path/to/multispectral/photos ^
    --export-path F:/Metashape/aqmi_service/output/result_ms.tif

# 跳过反射率校准（无光照传感器）
metashape.exe -r aqmi_ms/joint/pipeline_noninteract.py ^
    F:/path/to/multispectral/photos ^
    --export-path F:/Metashape/aqmi_service/output/result_ms.tif ^
    --skip-calibrate-reflectance

# 正射 + 智能裁剪
metashape.exe -r aqmi_ms/joint/pipeline_with_crop.py ^
    F:/path/to/multispectral/photos ^
    --export-path F:/Metashape/aqmi_service/output/result_ms.tif ^
    --crop-extra-top-px 600 --crop-extra-bottom-px -100
```

常用参数：

- `--export-path`：多光谱 TIFF 输出（必需）
- `--skip-calibrate-reflectance` / `--skip-normalize-reflectance`
- `--reflectance-divisor`：默认 `32768`
- `--ms-bands`：默认 `1,2,3,4`
- `--keep-project`：保留 `.psx`（`pipeline_with_crop` 会强制保留以便裁剪）
- `--resume-project`：断点恢复（`pipeline_noninteract` 亦支持，自动跳过已完成阶段）
- `--match-downscale` / `--depth-downscale`：匹配/深度图分辨率档位（缺省 1 / 2）
- `--workitem-size-cameras`：匹配/深度图单任务相机数上限（Metashape 2.1+，省内存）
- `--refine-seamlines`：接缝线优化（多光谱**默认关闭**：multiplane 相机组开启
  实测报 Empty orthomosaic；可见光管线默认开启）
- `--crop-output` / `--crop-extra-*-px`：智能裁剪相关（见 `pipeline_with_crop.py -h`）
- `--epsg`：导出重投影；缺省不重投影（WGS84 经纬度），`cgcs2000` 自动选 CGCS2000
  三度带，`wgs84`/`utm` 自动选 WGS84 UTM 带，数字显式指定（如 4546）

## Python 调用

在已把仓库根加入 `sys.path`、且由 Metashape 解释器执行的环境中：

```python
from aqmi_ms.joint.pipeline_noninteract import pipeline_noninteract

pipeline_noninteract(
    photos_folder=r"F:/data/multispectral",
    export_path=r"F:/Metashape/aqmi_service/output/result_ms.tif",
    skip_calibrate_reflectance=False,
    skip_normalize_reflectance=False,
)
```

带裁剪时改用 `aqmi_ms.joint.pipeline_with_crop`（CLI）或先跑 `pipeline_noninteract(..., keep_project=True)` 再调 `run_smart_crop`。

## 集成测试

```bash
uv run python tests/run_multispectral_full.py --input <photos_dir> --output <out_ms.tif>
```

产物预期：`*_ms.tif`、`*_ndvi.tif`；启用裁剪时另有 `*_ms_cropped.tif`（非矩形足迹可能 `skipped`，不算失败）。`ms_ndvi.tif` 默认跟随原生 `ms.tif` 范围；`pipeline_with_crop.py` 传 `--ndvi-follow-crop`（或测试脚本同名参数）时，裁剪成功后会按裁剪成品重算并覆盖 `ms_ndvi.tif`。
