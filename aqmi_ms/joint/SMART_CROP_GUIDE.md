# Smart Crop（智能裁切）架构与流程详解

> 适用代码版本：2026-08（核心算法已重构为"中心生长法"）
> 涉及文件：
> - `aqmi_ms/joint/pipeline_with_crop.py` — 一体化入口（管线 + 裁切）
> - `aqmi_ms/joint/run_smart_crop.py` — Metashape 侧脚本（点云提取）
> - `aqmi_ms/joint/run_smart_crop_worker.py` — venv Python 侧 worker（密度分析 + GDAL 裁切）
> - `aqmi_ms/utils/gdal.py` — GDAL 工具函数库（运行时环境、裁切、波段处理等）

---

## 1. 为什么是"混合架构"？

整个系统有两个互不兼容的运行环境：

| 环境 | 能做的事 | 不能做的事 |
|------|---------|-----------|
| **Metashape 内置 Python**（`metashape.exe -r ...`） | 访问 Metashape API：打开 `.psx` 工程、读取密集点云/稀疏连接点 | 没有 numpy、scipy、GDAL，无法做数值分析和栅格裁切 |
| **项目 venv Python**（`.venv/Scripts/python.exe`） | numpy / scipy / GDAL 全套数值计算 | 没有 Metashape 模块，打不开 `.psx` |

因此采用 **两阶段子进程架构**：

```
metashape.exe
   │
   │  -r pipeline_with_crop.py        (一体化入口)
   │      │
   │      ├── PHASE 1: pipeline_noninteract()   ← 完整多光谱处理管线，导出 ortho.tif
   │      │
   │      └── PHASE 2: run_smart_crop()          ← 本文档主角
   │             │
   │             │  [Metashape 环境] 提取点云 → 写临时文本文件 points.txt
   │             │
   │             └── subprocess.run(venv_python, run_smart_crop_worker.py, ...)
   │                    │
   │                    │  [venv 环境] 读 points.txt → 密度分析 → 计算裁切窗口
   │                    │              → 调用 gdal_translate 裁切 → 输出 *_cropped.tif
   │                    ▼
   └────────────── 最终产物: ortho_cropped.tif
```

两个环境之间**唯一的通信媒介是磁盘上的文本文件**（点云坐标 + 命令行参数），彻底避免了跨进程传递 Metashape 对象的问题。

---

## 2. 各文件职责详解

### 2.1 `pipeline_with_crop.py` — 一体化入口

在**一次 Metashape 会话**中串联两个阶段：

1. **PHASE 1**：调用 `pipeline_noninteract()` 跑完整多光谱管线（反射率校准 → 对齐 → 密集点云 → DEM → 正射影像 → 导出 TIFF → 归一化反射率）。注意它强制 `keep_project=True`，因为 PHASE 2 需要读取 `.psx` 工程里的点云。
2. **PHASE 2**：调用 `run_smart_crop()`，工程定位顺序：`--resume-project`（若是文件）→ 导出目录下的 `multispectral_project.psx` → 导出目录兜底（取最新 `.psx`，会打印告警；避免误选可见光管线的工程）。

命令行参数分两组：
- 管线参数：`--export-path`、`--skip-calibrate-reflectance`、`--ms-bands` 等，直接透传给管线；
- 裁切参数：以 `--crop-*` / `--confidence-threshold*` / `--min-coverage*` 开头，全部转发给 smart crop。

### 2.2 `run_smart_crop.py` — Metashape 侧（提取者）

在 Metashape 内置 Python 中运行，只做"轻活"：

| 函数 | 职责 |
|------|------|
| `_resolve_project()` | 定位 `.psx`：直接给文件、给文件夹（自动搜素、或找默认名 `multispectral_project.psx`） |
| `_resolve_tiff()` | 定位输入 TIFF：直接给文件、给文件夹（取**最新修改**的那个 `.tif`） |
| `_find_venv_python()` | 找 venv 解释器（Windows 的 `.venv/Scripts/python.exe`，或 Linux 的 `bin/python`）；找不到时直接报错——系统 `python` 缺 numpy/scipy/GDAL 会在半途失败，不做兜底 |
| `_extract_dense_points()` | 用 `Metashape.PointCloud.Reader` 分批（每批 20 万点）读密集点云，最多 `max_points`（默认 50 万） |
| `_extract_tie_points()` | 无密集云时的兜底：读稀疏连接点（tie points） |
| `_subsample()` | 确定性降采样（每隔 n 个取一个），控制数据量 |
| `_get_chunk_crs_info()` | 从 chunk CRS 解析出 `(EPSG, is_geographic)` —— 但这只是**初判**，最终决定权在 worker |
| `_write_points_file()` | 把点写成文本：首行 `# epsg=4326 geographic=True` 头 + 每行 `x y z` |

主流程 `run_smart_crop()`：
1. 打开工程（只读、忽略锁定），遍历 chunk 找第一个有点云或连接点的；
2. 优先取密集点云，失败则退到稀疏连接点；点数 < 3 直接报错；
3. 写入临时文件 `smart_crop_pts_*.txt`；
4. **释放 Metashape 对象引用**（`doc = None`），再启动子进程，避免资源竞争；
5. 拼接 worker 命令行（把所有参数翻译成 `--stop-threshold`、`--max-shrink-ratio` 等 worker 参数；`is_geo=True` 时附加 `--is-geo`）；
6. `subprocess.run()` 启动 venv Python 执行 worker，回显其输出，按返回码判定成败；
7. `finally` 中删除临时点文件。

### 2.3 `run_smart_crop_worker.py` — venv 侧（分析者）

独立进程，`numpy + scipy + GDAL` 全可用。也可脱离 Metashape 单独运行（只要有 points.txt）：

```bash
python run_smart_crop_worker.py points.txt ortho.tif -o cropped.tif
```

#### 核心算法函数

**坐标工具**
- `_deg_to_metres()` / `_metres_to_deg()`：经纬度 ↔ 米 的近似换算（1° 纬度 ≈ 111320 m，经度再乘 cos(纬度)）。

**`load_points()`** — 读点文件：`np.loadtxt` 读坐标列，正则解析首行的 `epsg=` / `geographic=`。

**`filter_outliers()`** — 双重离群点过滤：
1. 百分位裁剪：X/Y 各去掉两端 0.5%；
2. 稳健范围：中位数 ± 8×IQR 之外的点也剔除。
防止远处噪点把网格撑得过大。

**`make_grid()`** — 建密度网格：覆盖所有点（四周留 20 m padding），按 `cell_size`（默认 2 m）切分成 rows×cols 格子。

**`build_pc_density()`** — `np.histogram2d` 统计每格点数，再高斯平滑（σ=1），得到连续的密度面。

**`fuse()`** — 融合成置信度图（confidence map，0~1）。框架设计支持三源加权（点云密度 0.4 / 相机覆盖 0.3 / nodata 掩膜 0.3），**当前只接入了点云密度一路**，其余传 `None`。

**`grow_rect_from_center()`** — ⭐ 核心算法：**中心生长法**（替代旧的 binary mask + max-rect）：
1. **定种子**：以置信度的加权重心（centre of mass）为中心，取 3×3 种子矩形；
2. **四边外扩**：循环尝试把上/下/左/右四条边各向外扩一格；判断标准是**候选新行/列的平均置信度 ≥ 停止阈值**（`stop_threshold`，可按边单独覆盖 `stop_threshold_top/bottom/left/right`）→ 达标就扩，不达标该边停；
3. **防过度裁切**：矩形至少要达到全图尺寸的 `max_shrink_ratio`（默认 80%），行/列轴可分别用 `max_shrink_ratio_row/col` 覆盖——即使点云均匀致密也不会裁过头。

直观理解参数：
- **停止阈值高** → 该边早早停止生长 → 该边裁得多；
- **停止阈值低** → 持续生长 → 该边保留得多。

**`adaptive_margin()`** — 自适应留边：在矩形外围一圈取平均置信度 `ec`，边距像素 = `ceil(1/ec)`（置信度越低、越不确定，留边越大），再经 `GSD × 像素` 换算成米，夹在 `[min_margin_px=2px, max_margin_m=20m]` 之间，最后换回网格单元数。

**`gdal_crop()`** — 调 `gdal_translate -projwin ulx uly lrx lry` 裁切，输出带 `TILED=YES + LZW + BIGTIFF=IF_SAFER` 的 GeoTIFF。

#### 主流程 `run_worker()`（六步）

```
[1/6] 载入点云        load_points + filter_outliers
 │
[1c] CRS 交叉校验     用坐标量级判断是否真是经纬度：
 │                    x∈(50,360) 且 y∈(3,90) → 判为 geographic
 │                    （chunk CRS 不总可信，坐标量级是硬证据）
 │                    若是经纬度 → 以中心为原点换算成局部米制坐标
[2/6] 密度网格        make_grid + build_pc_density（2m 格 + 高斯平滑）
[3/6] 置信度图        fuse（当前 = 归一化的点云密度）
[4/6] 足迹判定        footprint check：不规则测区(矩形度 < --rect-threshold)
 │                    auto 模式直接跳过裁剪(见第 7 节)
[4b/6] 中心生长矩形   grow_rect_from_center
[5/6] 留边 + 裁切窗口
 │      a. 读 TIFF 的 GeoTransform，算 GSD（度/px → 米/px）
 │      b. adaptive_margin 计算边距
 │      c. 网格矩形 + 边距 → 像素矩形 [r0,r1]×[c0,c1]
 │      d. 像素级硬裁切 crop_extra_*_px（CRS 无关，永远可用，先执行）
 │      e. 像素矩形 → projwin（地理坐标窗口）
 │      f. 米级硬裁切 crop_extra_*（度/米换算后直接平移窗口边界，
 │         会自动检查并跳过导致窗口翻转的非法值）
 │      g. dry_run 到此为止
[6/6] GDAL 裁切       gdal_translate -projwin → *_cropped.tif
```

注意一个简化假设：worker 把点云网格**均匀映射**到 TIFF 像素空间（`linspace(0,h,…)`），即默认点云覆盖范围与影像范围一致（正射影像由该点云生成，通常成立）。

### 2.4 `aqmi_ms/utils/gdal.py` — GDAL 基础设施

| 功能块 | 关键函数 | 说明 |
|--------|---------|------|
| 运行时环境 | `build_gdal_runtime_env()` | 定位 `lib/gdal/`（优先 `../aqmi_service/lib/gdal`，其次本项目 `lib/gdal`），设置 `PATH/GDAL_DATA/PROJ_LIB/GDAL_DRIVER_PATH`——这是免安装、随仓库分发的 GDAL |
| 可执行文件查找 | `find_gdal_translate_executable()` 等 | 在 gdal 目录和 PATH 中找 `gdal_translate/gdalwarp/gdalinfo/gdalsrsinfo` |
| 栅格信息 | `get_raster_info()` / `get_raster_resolution()` / `get_raster_epsg()` | 封装 `gdalinfo -json` / `gdalsrsinfo`，输出带多编码解码（中文 Windows cp936 兼容） |
| 重投影 | `warp_raster()` | 同 EPSG 且无分辨率变化时直接复制，否则 `gdalwarp` |
| 波段处理 | `resolve_multispectral_band_indices()` / `extract_raster_bands()` / `normalize_multispectral_raster()` | 从元数据识别 green/red/rededge/nir 四个反射率波段；提取波段（自动带 alpha mask）；反射率归一化（÷32768 → Float32，已是归一化的则只转 Float32） |
| 一致性检查 | `verify_band_georeference_consistency()` | 检查像素方形、无旋转、无波段偏移/缩放 |
| 输出校验 | `_validate_output_file()` | 确认输出文件存在且非空 |

Smart Crop 用到其中的：`build_gdal_runtime_env()`（worker 启动时先设置好 GDAL 环境变量再 `from osgeo import gdal`）、`find_gdal_translate_executable()` 和 `_validate_output_file()`（裁切时）。

---

## 3. 端到端数据流示例

```
输入: F:/data/photos/ (多光谱照片)
      │
metashape.exe -r pipeline_with_crop.py F:/data/photos/ \
    --export-path F:/output/ortho.tif \
    --crop-extra-top-px 600
      │
      ├─ PHASE 1 管线: 生成 ortho.tif + multispectral_project.psx
      │
      └─ PHASE 2 裁切:
           Metashape 侧                          venv 侧
           ─────────────                        ─────────────
           打开 .psx (只读)
           读密集点云 50万点
           写 smart_crop_pts_xxx.txt  ──────►  读点文件 + 过滤离群点
                                              CRS 量级校验 → 局部米制坐标
                                              2m 网格 + 密度 + 高斯平滑
                                              中心生长 → 矩形 (≥80% 全图)
                                              自适应留边 → 像素窗口
                                              +600px 顶部硬裁切
                                              gdal_translate -projwin
           删除临时点文件 ◄──────────────  输出 ortho_cropped.tif
```

---

## 4. 参数速查（按用途分组）

### 生长控制（裁多少）
| 参数 | 默认 | 作用 |
|------|------|------|
| `--confidence-threshold` (`-c`) | 0.05（三个入口一致） | 全局停止阈值：新行/列平均置信度低于它就停止生长。**越大裁得越多** |
| `--confidence-threshold-{top,bottom,left,right}` | None | 单边覆盖，如只希望上边多裁一点 |
| `--min-coverage` (`--max-shrink-ratio`) | 0.85 / 0.80 | 矩形最小占全图比例，防过度裁切的**安全下限** |
| `--min-coverage-row` / `--min-coverage-col` | None；`pipeline_with_crop.py` 入口为 0.85 / 0.80 | 行（上下）/列（左右）轴单独的最小比例 |

### 硬裁切（人工微调，最后生效）
| 参数 | 说明 |
|------|------|
| `--crop-extra-{top,bottom,left,right}-px` | **推荐**。像素级、与 CRS 无关、永远可用。正=内缩，负=外扩。先于米级执行。默认：`run_smart_crop.py` 与 `pipeline_with_crop.py` 入口为 上/下 -1000、左/右 -1200（外扩留边，与可见光 crop_margins 同思路），worker 直调默认 0；传 0 关闭 |
| `--crop-extra-{top,bottom,left,right}` | 米级（默认 0）。地理坐标系下自动做米→度换算。需依赖 CRS 单位判断正确 |
| `--weak-edge-inset-px` | 默认 300。外扩后再相对原正射四周至少内缩这么多像素，防止弱边扩回；传 0 关闭 |

**夹紧规则**：外扩不超过原正射范围——裁切窗口始终夹在原 `ms.tif` 栅格边界内，不会越界生成新像素；若外扩触边则停在影像边缘，再叠加 `--weak-edge-inset-px`（默认 300）弱边保护区。

### 其他
| 参数 | 默认 | 作用 |
|------|------|------|
| `--cell-size` | 2.0 | 密度网格单元边长（米），越小越精细、越慢 |
| `--min-margin-px` | 2 | 自适应留边最小像素 |
| `--max-margin-m` | 20 | 自适应留边最大米数 |
| `--max-points` | 500000 | 点云采样上限 |
| `--no-dense` | — | 跳过密集云，直接用稀疏连接点 |
| `--dry-run` | — | 只算窗口、不写文件（调试利器） |
| `--is-geo` | 自动 | 强制按经纬度处理（worker 还会用坐标量级二次校验） |

---

## 5. 设计要点与注意事项

1. **CRS 双重校验**：Metashape 侧读 chunk CRS 给出初判，worker 侧用坐标量级（经度范围、纬度范围）做硬校验并纠正——因为 chunk CRS 声明与内部点坐标有时不一致。
2. **GSD 单位统一**：所有计算内部都用"米"；地理坐标系的度/像素会乘 111320 换算，`crop_extra_*` 的米也会按参考纬度换算成度再作用于 projwin。
3. **防呆保护**：像素/米级硬裁切若会使窗口翻转（左边界越过右边界），自动跳过并告警，不会产出废图。
4. **确定性**：降采样用等步长取样（非随机），同一输入多次运行结果一致。
5. **临时文件即清理**：点云文本文件在 `finally` 中删除，不留垃圾。
6. **confidence 目前只有点云密度一路**：`fuse()` 的多源融合框架（相机覆盖、nodata 掩膜）已预留，未来可扩展。

---

## 6. 常用命令

```bash
# 一体化：管线 + 裁切
F:/MetashapePro223-21752/metashape.exe -r pipeline_with_crop.py \
    F:/data/photos --export-path F:/output/ortho.tif \
    --crop-extra-top-px 600 --crop-extra-bottom-px -100

# 只跑裁切（已有工程和正射影像）
F:/MetashapePro223-21752/metashape.exe -r run_smart_crop.py \
    F:/output                                    # 第 1 参数=工程(.psx 或文件夹, 优先 multispectral_project.psx)
    F:/output/ortho.tif                          # 第 2 参数=正射 TIFF(或文件夹, 取最新 .tif)

# 只跑分析（已有点文件），不写输出
python run_smart_crop_worker.py points.txt ortho.tif --dry-run
```

---

## 7. 不规则测区处理策略（v2）

### 7.1 策略

中心生长法输出**永远是轴对齐矩形**，只适合轴对齐的规则矩形测区。对斜向长条、L/U 形等
不规则测区，矩形窗口必然裁掉有效区域，因此 **auto 模式下直接跳过裁剪，不产出文件**：

- `--mode auto`（默认）：先算足迹掩膜的 **rect_ratio = 足迹像元数 / 掩膜外接框像元数**，
  ≥ `--rect-threshold`（默认 0.95）→ 执行原有轴对称矩形裁剪；< 0.95 → **跳过裁剪**，
  输入原样返回（日志明确打印 `SMART_CROP_STATUS=skipped` 与"跳过裁剪"提示）。
- `--mode rect`：跳过判定，强制轴对称裁剪（不规则测区会裁掉四角，慎用）。

### 7.2 相关参数

| 参数 | 默认 | 说明 |
|------|------|------|
| `--mode` | `auto` | auto = 判定后裁剪或跳过；rect = 强制裁剪 |
| `--mask-threshold` | `0.15` | 置信度 ≥ 此值的格网算有效足迹 |
| `--rect-threshold` | `0.95` | auto 判定阈值 |

### 7.3 注意

点云坐标在 Metashape 侧已统一经 `crs.project(chunk.transform.matrix.mulp(v))` 变换到
chunk CRS，与正射影像同帧；dense cloud 读取按全点云等步长抽样，避免 Reader 批次空间
有序导致的只采样条带开头问题。
