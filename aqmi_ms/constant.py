from pathlib import Path
import platform

PLATFORM = platform.system()
AQMI_MS_DIR = str(Path(__file__).parent.parent.absolute())

DOM_TARGET_RESOLUTION = 0.3
DOM_TARGET_RESOLUTION_TOLERANCE = 1e-3

# 多光谱反射率归一化除数（16位DN值上限32768）
DEFAULT_REFLECTANCE_NORMALIZATION_DIVISOR = 32768
