import os
import tempfile

import numpy as np
os.environ['GDAL_DRIVER_PATH'] = ''  # 禁用所有额外驱动
os.environ['PROJ_LIB'] = ''
from osgeo import gdal
import pytest

from aqmi.postprocess.enhance import enhance_orthomosaic


# 测试数据目录: 需要本地夹具 orthomosaic_export.tif, 缺失时整模块跳过,
# 不再使用硬编码的个人机器路径 (历史遗留, 曾导致收集期 PermissionError)
test_data_dir = os.path.join(tempfile.gettempdir(), "aqmi_test_yg")
test_output_dir = test_data_dir
INPUT_TIF = os.path.join(test_data_dir, 'orthomosaic_export.tif')

pytestmark = pytest.mark.skipif(
    not os.path.isfile(INPUT_TIF),
    reason=f"需要本地夹具影像 {INPUT_TIF}",
)


def test_enhance_orthomosaic():
    """
    测试匀光匀色功能是否正常工作
    """
    os.makedirs(test_output_dir, exist_ok=True)
    input_tif = INPUT_TIF
    output_tif = os.path.join(test_output_dir, 'enhanced_ortho.tif')

    # 清理旧输出
    if os.path.exists(output_tif):
        os.remove(output_tif)

    # 执行匀光匀色
    success = enhance_orthomosaic(input_tif, output_tif)

    # 断言处理成功
    assert success is True, "匀光匀色处理失败"
    assert os.path.exists(output_tif), "输出文件未生成"

    # 可选：验证输出图像与输入不同
    ds_in = gdal.Open(input_tif)
    ds_out = gdal.Open(output_tif)

    assert ds_in.RasterXSize == ds_out.RasterXSize
    assert ds_in.RasterYSize == ds_out.RasterYSize
    assert ds_in.RasterCount == ds_out.RasterCount

    # 读取第一个波段比较（避免全图加载，只读一小块）
    band_in = ds_in.GetRasterBand(1).ReadAsArray(0, 0, 100, 100)
    band_out = ds_out.GetRasterBand(1).ReadAsArray(0, 0, 100, 100)

    # 如果图像完全没变，说明算法可能没生效
    if np.array_equal(band_in, band_out):

        diff = np.abs(band_in.astype(np.float32) - band_out.astype(np.float32))
        assert np.mean(diff) > 0.1, "输出图像与输入完全相同，匀光匀色可能未生效"

    ds_in = None
    ds_out = None

    print(f"匀光匀色测试通过，输出文件: {output_tif}")
