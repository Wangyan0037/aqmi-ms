import os

import pytest

from aqmi.config import Config
from aqmi.joint.run_pipeline_runner import process

base_path = Config.get_config().base_path
#input_folder = os.path.join(base_path, 'tests', 'data', 'joint')
input_folder = os.path.join("E:/BaiduNetdiskDownload/荆门0617/DJI_202606161341_036_新建面状航线11")
#input_folder = os.path.join("H:\\photodata\\DJITESTDATA\\xiefei\\DJI_202508141022_001_A1")
# output_folder = os.path.join(base_path, 'tests', 'output', 'joint')
output_folder = os.path.join(f'D:/MetashapeTesting', 'output', 'DJI_202606161341_036')

# 实际安装路径 (原 D:/Agisoft/... 在本机不存在)
os.environ['METASHAPE_SOFTWARE_PATH'] = "F:/MetashapePro223-21752/metashape.exe"


@pytest.mark.skipif(not os.path.isdir(input_folder),
                    reason=f"需要本地照片数据 {input_folder}")
def test_joint():
    assert process(input_folder, output_folder) is True

