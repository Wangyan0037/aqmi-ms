import os

import pytest

from aqmi.config import Config
from aqmi.qpipline.quality_pipline import QualityPipeline
from aqmi.server.schema import OSS, QTResource  # 确保导入 QTResource

# 配置路径
base_path = Config.get_config().base_path
input_folder = os.path.join("D:\\AI\\data\\0605\\DJI_202506050824_008_5CM-L")
#input_folder = os.path.join("H:\\photodata\\杜山镇航飞0916\\DCIM\\DJI_202509161651_017_杜山西")
#input_folder = os.path.join("D:\\photodata\\杜山镇航飞0916\\DCIM")
#input_folder = os.path.join("D:\\photodata\\DJITESTDATA\\xiefei\\DJI_202508141022_001_A1")
#input_folder = os.path.join("D:\\photodata\\DJITESTDATA\\xiefei\\test")
output_folder = os.path.join(base_path, 'tests', 'output', 'qparam')

if not os.path.exists(output_folder):
    os.makedirs(output_folder, exist_ok=True)

@pytest.mark.skipif(not os.path.isdir(input_folder),
                    reason=f"需要本地照片数据 {input_folder}")
def test_qparam_build():
    # QTResource 必填字段: taskId/baseDir/oss/imageDir (schema 演进后补齐)
    resource = QTResource(
        taskId="test-qparam",
        regionName="test_region",
        regionCode="test_code",
        baseDir="D:/AI/data/0605",
        imageDir=input_folder,
        oss=OSS(endpoint="https://debug.local", accessKey="debug",
                secretKey="debug", bucketName="debug"),
    )

    # 调用 QualityPipeline.run 获取 QualityModel
    params = QualityPipeline().run(
        resource=resource,
        photo_folder=input_folder,
        output_dir=output_folder,
        metashape_path="F:\\MetashapePro223-21752\\metashape.exe"
    )

    # 输出结果
    print("\n=== QualityPipeline 参数 ===")
    print(f"相机型号: {params.cameraModel}")
    print(f"前向重叠度: {params.forwardOverlap}")
    print(f"旁向重叠度: {params.sideOverlap}")
    print(f"覆盖度: {params.coverageRatio}")
    
    print(f"倾斜角(°): {params.tiltAngleDeg}")
    print(f"旋偏角(°): {params.swingAngleDeg}")
    print(f"航线弯曲度: {params.pathCurvature}")
    print(f"清晰度: {params.sharpness}")
    print(f"航高保持等级: {params.heightDiffLevel}")
    print(f"有雾比例: {params.fogRatio}")
    print(f"亮度平均: {params.aveVMean}")
    print(f"地面分辨率: {params.gsd}")
    print(f"像点位移: {params.reliefPx}")

    
    assert params is not None