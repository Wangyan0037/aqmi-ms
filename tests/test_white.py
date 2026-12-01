
import os
from aqmi.config import Config
from aqmi.qt.project.geo_utils import count_transparent_regions_lowmem
base_path = Config.get_config().base_path
#input_folder = os.path.join("D:\\aicode\\aqmi\\tests\\output\\qparam\\joint\\test_region_test_code.tif")
input_folder = os.path.join("D:\\orthomosaic_export.tif")

def test_white():
    try:
        
        defect_num = count_transparent_regions_lowmem(input_folder)
        print(f"检测到的漏洞: {defect_num}")
    except ValueError as e:
        print(f"错误: {e}")
