import os

import pytest

from aqmi.config import Config
from aqmi.utils.geo import generate_farmland_image, read_shp


base_path = Config.get_config().base_path
# 夹具来自上游提取流程 (tests/run_extract.py) 产出的 shp, 缺失时跳过
shp_dir = os.path.join(base_path, 'tests', 'output', 'extract')

output_farmland_image = os.path.join(
    base_path, 'tests', 'output', 'farmland.jpeg')

_has_fixtures = os.path.isdir(shp_dir) and bool(os.listdir(shp_dir))


@pytest.mark.skipif(not _has_fixtures,
                    reason=f"需要上游提取夹具 {shp_dir} (先跑 run_extract.py)")
def test_shp():
    attributes = read_shp(shp_dir)

    assert attributes is not None


@pytest.mark.skipif(not _has_fixtures,
                    reason=f"需要上游提取夹具 {shp_dir} (先跑 run_extract.py)")
def test_generate_farmland_image():
    attributes = read_shp(shp_dir)

    dry_field = None
    paddy_field = None

    for attr in attributes:
        if "model1" in attr.file_path:
            dry_field = attr
        if "model2" in attr.file_path:
            paddy_field = attr

    generate_farmland_image(dry_field, paddy_field, output_farmland_image)
