# 行高稳定性检测（`aqmi.qt.stability`）

评估航拍高度一致性：相邻片高差、整条航线高差，并给出稳定性评分。由 QT 质量链路调用。

## 文件

| 文件 | 作用 |
|------|------|
| `stability_detection.py` | 推荐入口：`process_detection(photo_folder, output_dir)` |
| `height_consistance.py` | 行高一致性检测器实现（含 CLI） |

## 检测标准（实现内约定）

- 相邻照片高度差 ≤ 相对航高的 1/50
- 航线整体高度差 ≤ 相对航高的 1/20
- 评分档：优秀 ≥90 / 良好 80–89 / 一般 70–79 / 较差 60–69 / 很差低于 60

## 用法

```python
from aqmi.qt.stability.stability_detection import process_detection

process_detection(
    photo_folder=r"F:/path/to/photos",
    output_dir=r"F:/Metashape/aqmi_service/tests/output/stability",
)
```

或：

```bash
uv run python aqmi/qt/stability/height_consistance.py <照片文件夹> [输出报告路径]
```

手测：`tests/test_stability.py`（需 `tests/data/stability` 或改路径）。

## 产出

- EXIF 中间 CSV（按时间戳命名）
- 行高稳定性 TXT 报告（统计、异常点、建议）
