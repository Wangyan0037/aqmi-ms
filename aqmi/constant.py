import re
from pathlib import Path
import platform

PLATFORM = platform.system()
AQMI_DIR = str(Path(__file__).parent.parent.absolute())

# DJI M3M 多光谱波段命名模式：*_MS_G.TIF, *_MS_R.TIF, *_MS_RE.TIF, *_MS_NIR.TIF
# (import_photos 与 server/router/process.py 共用, 勿在别处重复定义)
DJI_MS_BAND_PATTERN = re.compile(
    r"_MS_(?:G|R|RE|NIR)\.(?:tif|tiff|dng)$",
    re.IGNORECASE,
)

# DJI 可见光相机命名模式：DJI_YYYYMMDDHHMMSS_NNNN_D.JPG
# _D 后缀为 DJI RGB 相机文件标志（区别于 _MS_* 多光谱文件）
DJI_RGB_PATTERN = re.compile(r"_d\.(?:jpg|jpeg)$", re.IGNORECASE)
