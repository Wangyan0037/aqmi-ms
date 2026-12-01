from dataclasses import asdict, dataclass
import os
from typing import Optional

import toml
from dacite import from_dict

from aqmi_ms.log import get_logger
from aqmi_ms.constant import AQMI_MS_DIR

logger = get_logger(__name__)

config = None


@dataclass
class Callback:
    url: str
    secret_key: Optional[str] = None
    signature: Optional[str] = None


@dataclass
class Standalone:
    enabled: bool = False
    staleSeconds: int = 240 * 60 * 60


@dataclass
class Delivery:
    enabled: bool = False
    endpoint: Optional[str] = None
    accessKey: Optional[str] = None
    secretKey: Optional[str] = None
    nativeBucket: Optional[str] = None
    callback: Optional[str] = None


@dataclass
class Config:
    base_path: str = AQMI_MS_DIR
    standalone: Standalone = None
    callback: Optional[Callback] = None
    delivery: Optional[Delivery] = None
    output_path: Optional[str] = None
    tmp_path: Optional[str] = None
    metashape_software_path: Optional[str] = None
    # 多光谱反射率归一化除数
    reflectance_normalization_divisor: int = 32768

    def __post_init__(self):
        if self.standalone is None:
            self.standalone = Standalone()

        self.output_path = os.path.join(self.base_path, "output")
        self.tmp_path = os.path.join(self.base_path, 'tmp')

        self.create_output_path()
        self.create_tmp_path()

    def create_output_path(self):
        output_path = self.output_path
        if os.path.exists(output_path) is False:
            os.makedirs(output_path, exist_ok=True)

    def create_tmp_path(self):
        tmp_path = self.tmp_path
        if os.path.exists(tmp_path) is False:
            os.makedirs(tmp_path, exist_ok=True)

    @classmethod
    def load(cls) -> "Config":
        config_path = os.path.join(AQMI_MS_DIR, 'config.toml')

        if not os.path.exists(config_path):
            config = cls()
            config_dict = asdict(config)
            with open(config_path, 'w', encoding="utf-8") as f:
                toml.dump(config_dict, f)
            return config
        else:
            with open(config_path, 'r', encoding="utf-8") as f:
                data = toml.load(f)
            return from_dict(data_class=cls, data=data)

    @staticmethod
    def setup():
        global config
        config = Config.load()

    @staticmethod
    def get_config():
        global config
        if config is None:
            config = Config.load()
        return config
