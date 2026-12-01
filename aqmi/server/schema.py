from typing import Optional, List, Literal
from pydantic import BaseModel, Field


class OSS(BaseModel):
    category: Optional[int] = Field(None, description="所属分类")
    ossCode: Optional[str] = Field(None, description="资源编号")
    endpoint: str = Field(..., description="资源地址")
    transformEndpoint: Optional[str] = Field(None, description="外网资源地址")
    accessKey: str = Field(..., description="accessKey")
    secretKey: str = Field(..., description="secretKey")
    bucketName: str = Field(..., description="空间名")
    appId: Optional[str] = Field(None, description="应用ID TencentCOS需要")
    region: Optional[str] = Field(None, description="地域简称 TencentCOS需要")
    remark: Optional[str] = Field(None, description="备注")


class BaseTaskResource(BaseModel):
    taskId: str = Field(..., description="众包任务id")
    taskName: Optional[str] = Field(None, description="众包任务名称")
    orderId: Optional[str] = Field(None, description="众包订单id")
    regionName: str = Field(..., description="区域名称")
    regionCode: str = Field(..., description="区域code")
    baseResourceId: Optional[str] = Field(None, description="本次航飞资源空间基础路径Id")
    baseDir: str = Field(..., description="资源基础路径")
    oss: OSS = Field(...)


class QTResource(BaseTaskResource):
    imageDir: str = Field(..., description="本次航飞影像路径 指存储在 s3 的路径")


class ExtractResource(BaseTaskResource):
    pass


class MultispectralResource(BaseTaskResource):
    imageDir: str = Field(..., description="本次航飞影像路径 指存储在 s3 的路径")
    reportProjectName: Optional[str] = Field(None, description="处理报告中的项目名称")
    metashapeLanguage: Optional[str] = Field("zh_CN", description="Metashape界面/报告语言")
    skipCalibrateReflectance: bool = Field(False, description="是否跳过反射率校准")
    skipNormalizeReflectance: bool = Field(False, description="是否跳过反射率归一化")
    reflectanceDivisor: int = Field(32768, description="反射率归一化除数")
    msBands: List[int] = Field(default_factory=lambda: [1, 2, 3, 4], description="保留的多光谱波段索引")
    keepProject: bool = Field(False, description="是否保留 Metashape 工程文件")
    useSmartCrop: bool = Field(False, description="是否在正射生成后执行智能裁切")
    cropOutputPath: Optional[str] = Field(None, description="智能裁切后的输出路径")


class ProcessResource(MultispectralResource):
    processType: Literal["auto", "visible", "multispectral", "both"] = Field(
        "auto", description="处理类型"
    )
