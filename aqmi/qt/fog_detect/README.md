# 雾检测（`aqmi.qt.fog_detect`）

基于 HSV 颜色空间特征判断航拍影像是否有雾，供 QT 质量链路使用。实现参考专利 [CN102779349B](https://patents.google.com/patent/CN102779349B/zh) 思路，并按航测场景做过调整。

## 文件

| 文件 | 作用 |
|------|------|
| `fog_detection.py` | 正式检测 API（管线集成） |
| `haze_generate.py` | 合成雾图，便于算法自测 |
| `single_image_haze.py` | 单图加雾工具 |

仓库内**没有**旧文档里的 `fog_test_simplified.py`；手测请用 `tests/test_fog.py` 或直接调 API。

## 检测 API

```python
from aqmi.qt.fog_detect.fog_detection import detect_fog_in_photos

ok, fog_count, total_count, report_path = detect_fog_in_photos(
    photo_folder_path=r"F:/path/to/photos",
    output_dir=r"F:/Metashape/aqmi_service/tests/output/fog",
)
```

- 递归搜索常见图片后缀（jpg/png/tif/bmp 等）
- 成功时返回有雾数量、总数与 TXT 报告路径

## 雾图生成（自测）

```bash
# 交互或命令行，见脚本内 -h
uv run python aqmi/qt/fog_detect/haze_generate.py <输入文件夹> <输出文件夹>
uv run python aqmi/qt/fog_detect/haze_generate.py <输入文件夹> <输出文件夹> random
```

## 注意

- 路径尽量用绝对路径；部分环境下中文路径可能出问题
- 正式质量评估以 `fog_detection.detect_fog_in_photos` 为准，不要依赖合成雾图脚本
