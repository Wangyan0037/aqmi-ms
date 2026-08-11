# AQMI-MS — 多光谱正射影像自动化处理

多光谱无人机影像一站式处理：照片导入 → 反射率校准 → 拼接 → 正射影像 → **智能裁剪**。

---

## 环境要求

| 依赖 | 版本 | 说明 |
|------|------|------|
| Windows | 10/11 | |
| Python | ≥ 3.12 | |
| Metashape Pro | 2.2+ | 需商业授权，[官网下载](https://www.agisoft.com/) |

---

## 安装

### 1. 获取代码

```bash
git clone <repo-url> aqmi-ms_service
cd aqmi-ms_service
```

### 2. 创建虚拟环境

```powershell
python -m venv .venv
.venv\Scripts\activate
```

### 3. 安装依赖

```powershell
pip install uv
uv sync
```

> GDAL wheel 已内置在 `lib/` 目录，`uv sync` 会自动安装，无需额外操作。

### 4. 配置 `config.toml`

```toml
# 改成你的 Metashape 安装路径
metashape_software_path = "C:/Program Files/Agisoft/Metashape Pro/metashape.exe"

# 多光谱反射率归一化除数（DJI 16位传感器默认 32768）
reflectance_normalization_divisor = 32768
```

---

## 使用

### 一键处理 + 裁剪（推荐）

```powershell
& "<Metashape安装路径>/metashape.exe" `
  -r "aqmi_ms/joint/pipeline_with_crop.py" `
  "<照片文件夹>" `
  --export-path "<输出路径>.tif" `
  -c 0.05 `
  --min-coverage-row 0.85 --min-coverage-col 0.80 `
  --crop-extra-top-px 600 --crop-extra-bottom-px -100 `
  --crop-extra-left-px 500 --crop-extra-right-px 200
```

**运行实例：**

```powershell
& "F:/MetashapePro223-21752/metashape.exe" `
  -r "F:\Metashape\aqmi-ms_service\aqmi_ms\joint/pipeline_with_crop.py" `
  "F:\Project\Test20260709\DJI_202607091511_008_80" `
  --export-path "F:/Metashape/aqmi-ms_service/output/test20260709_ms081101/test8020260713_ms.tif" `
  -c 0.05 `
  --min-coverage-row 0.85 --min-coverage-col 0.80 `
  --crop-extra-top-px 600 --crop-extra-bottom-px -100 `
  --crop-extra-left-px 500 --crop-extra-right-px 200
```

### 仅处理（不裁剪）

```powershell
& "<Metashape安装路径>/metashape.exe" -r "aqmi_ms/joint/pipeline_noninteract.py" `
  "<照片文件夹>" `
  --export-path "<输出路径>.tif"
```

### 仅裁剪已有正射影像

```powershell
& "<Metashape安装路径>/metashape.exe" -r "aqmi_ms/joint/run_smart_crop.py" `
  "<工程文件夹>" `
  "<正射影像>.tif" `
  -c 0.05 `
  --crop-extra-top-px 600 --crop-extra-bottom-px -100 `
  --crop-extra-left-px 500 --crop-extra-right-px 200 `
  -o "<裁剪输出>.tif"
```

---

## 智能裁剪参数

| 参数 | 类型 | 说明 |
|------|------|------|
| `-c` / `--confidence-threshold` | float | 密度停止阈值，越高裁越多（默认 0.02） |
| `--min-coverage-row` | float | 行方向最小保留比例（默认 0.85） |
| `--min-coverage-col` | float | 列方向最小保留比例（默认 0.85） |
| `--crop-extra-top-px` | int | 上边像素偏移，正=裁更多，负=扩展 |
| `--crop-extra-bottom-px` | int | 下边像素偏移 |
| `--crop-extra-left-px` | int | 左边像素偏移 |
| `--crop-extra-right-px` | int | 右边像素偏移 |

---

## 项目结构

```
aqmi-ms_service/
├── aqmi_ms/
│   ├── config.py                         # 配置管理
│   ├── constant.py                       # 常量
│   ├── log.py                            # 日志
│   ├── joint/
│   │   ├── pipeline_noninteract.py       # 主处理管线（11步）
│   │   ├── pipeline_with_crop.py         # 管线 + 智能裁剪（推荐入口）
│   │   ├── run_smart_crop.py             # 智能裁剪（Metashape侧）
│   │   ├── run_smart_crop_worker.py      # 智能裁剪（GDAL/算法侧）
│   │   ├── export_english_report.py      # 处理报告
│   │   └── Metashape_Workflow/           # 各步骤模块
│   │       ├── import_photos.py
│   │       ├── calibrate_reflectance.py
│   │       ├── match_photos.py
│   │       ├── align_cameras.py
│   │       ├── optimize_cameras.py
│   │       ├── build_depth_maps.py
│   │       ├── build_dense_cloud.py
│   │       ├── build_dem.py
│   │       ├── build_orthomosaic.py
│   │       ├── export_orthomosaic.py
│   │       ├── normalize_reflectance.py
│   │       └── metashape_georeference.py
│   └── utils/
│       ├── common.py
│       └── gdal.py
├── lib/                                  # 离线依赖（GDAL wheel）
│   └── gdal-3.11.1-cp312-cp312-win_amd64.whl
├── config.toml                           # 用户配置
├── pyproject.toml                        # Python 项目定义
└── README.md
```
