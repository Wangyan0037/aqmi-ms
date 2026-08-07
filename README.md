# AQMI-MS (Agricultural plot Quality Mosaicking Information - Multispectral)

多光谱正射影像自动化生产流程。

## 项目结构

```
aqmi_ms_service/
├── aqmi_ms/                          # 主包
│   ├── config.py                     # 配置管理
│   ├── constant.py                   # 常量定义
│   ├── log.py                        # 日志系统
│   ├── settings.py                   # 全局设置
│   ├── joint/                        # 拼接管线
│   │   ├── pipeline_noninteract.py   # 主流程（11步多光谱处理）
│   │   ├── run_pipeline_runner.py    # 子进程运行器
│   │   ├── export_english_report.py  # 处理报告导出
│   │   └── Metashape_Workflow/       # 各步骤模块
│   │       ├── import_photos.py          # 1. 照片导入
│   │       ├── calibrate_reflectance.py  # 2. 反射率校准 (NEW)
│   │       ├── match_photos.py           # 3. 照片匹配
│   │       ├── align_cameras.py          # 4. 相机对齐
│   │       ├── optimize_cameras.py       # 5. 相机优化
│   │       ├── build_depth_maps.py       # 6a. 深度图生成
│   │       ├── build_dense_cloud.py      # 6b. 密集点云 (NEW)
│   │       ├── build_dem.py              # 7. DEM生成
│   │       ├── build_orthomosaic.py      # 8. 正射影像
│   │       ├── export_orthomosaic.py     # 9. 导出正射影像
│   │       ├── normalize_reflectance.py  # 10. 归一化反射率 (NEW)
│   │       └── metashape_georeference.py # 坐标参考处理
│   └── utils/                        # 工具函数
│       ├── common.py                 # 文件操作
│       └── gdal.py                   # GDAL操作（含多光谱归一化）
├── config.toml                       # 配置文件
├── pyproject.toml                    # Python项目定义
└── README.md
```

## 处理流程

1. **导入多光谱照片** - 递归搜索并导入多光谱影像
2. **保存工程** - 保存为 .psx 文件
3. **反射率校准** - 使用光照传感器/太阳传感器数据进行反射率校正
4. **照片匹配** - 特征点检测与匹配
5. **相机对齐** - 计算相机位姿和稀疏点云
6. **相机优化** - 优化内外参数
7. **建立密集点云** - 深度图 + 密集点云
8. **建立DEM** - 数字高程模型
9. **建立正射影像** - 多光谱正射镶嵌
10. **导出结果** - GeoTIFF（无Alpha通道）
11. **归一化反射率** - DN值 / 32768 → 0-1 反射率

## 依赖

- Python >= 3.12
- Agisoft Metashape Professional (1.8+)
- GDAL (复用 aqmi_service 的 GDAL 环境)
