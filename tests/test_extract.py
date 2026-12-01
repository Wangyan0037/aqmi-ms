import os
import sys
from pathlib import Path

import pytest

# 添加项目根目录到 Python 路径
PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

if os.environ.get("DEBUG", "").lower() == "release":
    os.environ["DEBUG"] = "false"

from aqmi.config import Config
from aqmi.extract.predict import process


# INPUT_FOLDER = PROJECT_ROOT / "tests" / "output" / "exam" / "input"
# OUTPUT_FOLDER = PROJECT_ROOT / "tests" / "output" / "exam" / "output"
INPUT_FOLDER = Path(r"E:/dixin_task/03_chengguan")
OUTPUT_FOLDER = Path(r"E:/dixin_task/output/03_chengguan")


def test_extract():
    model_path = Path(Config.get_config().model.dry_land_model_path)
    if not model_path.is_file():
        pytest.skip(f"dry-land model file does not exist: {model_path}")
    if not INPUT_FOLDER.is_dir():
        pytest.skip(f"input folder does not exist: {INPUT_FOLDER}")
    if not any(path.suffix.lower() in {".tif", ".tiff"} for path in INPUT_FOLDER.iterdir()):
        pytest.skip(f"input folder has no tif image: {INPUT_FOLDER}")

    os.environ["MODEL_DRY_LAND_PATH"] = str(model_path)
    assert process(str(INPUT_FOLDER), str(OUTPUT_FOLDER)) is True
