from dataclasses import asdict, dataclass
import os
from typing import Optional

import toml
from dacite import from_dict

from aqmi.constant import AQMI_DIR
from aqmi.log import get_logger

logger = get_logger(__name__)

config = None


def _get_env(name: str) -> Optional[str]:
    value = os.getenv(name)
    if value is None:
        return None
    value = value.strip()
    return value or None


def _get_env_bool(name: str) -> Optional[bool]:
    value = _get_env(name)
    if value is None:
        return None
    return value.lower() in {"1", "true", "yes", "on"}


def _get_env_int(name: str) -> Optional[int]:
    value = _get_env(name)
    if value is None:
        return None
    return int(value)


@dataclass
class Callback:
    url: str
    secret_key: Optional[str] = None
    signature: Optional[str] = None


@dataclass
class Model:
    dry_land_model_path: Optional[str] = None


@dataclass
class Delivery:
    enabled: bool = False
    endpoint: Optional[str] = None
    accessKey: Optional[str] = None
    secretKey: Optional[str] = None
    nativeBucket: Optional[str] = None
    callback: Optional[str] = None


@dataclass
class Standalone:
    enabled: bool = False
    staleSeconds: int = 240 * 60 * 60


@dataclass
class Config:
    base_path: str = AQMI_DIR
    standalone: Standalone = None
    callback: Optional[Callback] = None
    output_path: Optional[str] = None
    tmp_path: Optional[str] = None
    metashape_software_path: Optional[str] = None
    model: Optional[Model] = None
    delivery: Optional[Delivery] = None

    def __post_init__(self):
        if self.standalone is None:
            self.standalone = Standalone()

        self.output_path = os.path.join(self.base_path, "output")
        self.tmp_path = os.path.join(self.base_path, "tmp")

        self.create_output_path()
        self.create_tmp_path()

    def create_output_path(self):
        if os.path.exists(self.output_path) is False:
            os.makedirs(self.output_path, exist_ok=True)

    def create_tmp_path(self):
        if os.path.exists(self.tmp_path) is False:
            os.makedirs(self.tmp_path, exist_ok=True)

    def apply_env_overrides(self):
        """Override file configuration with AQMI_* environment variables."""
        metashape_software_path = _get_env("AQMI_METASHAPE_SOFTWARE_PATH")
        if metashape_software_path is not None:
            self.metashape_software_path = metashape_software_path

        if self.model is None:
            self.model = Model()
        dry_land_model_path = _get_env("AQMI_MODEL_DRY_LAND_MODEL_PATH")
        if dry_land_model_path is not None:
            self.model.dry_land_model_path = dry_land_model_path

        if self.callback is None:
            self.callback = Callback(url="")
        callback_url = _get_env("AQMI_CALLBACK_URL")
        if callback_url is not None:
            self.callback.url = callback_url
        callback_secret_key = _get_env("AQMI_CALLBACK_SECRET_KEY")
        if callback_secret_key is not None:
            self.callback.secret_key = callback_secret_key
        callback_signature = _get_env("AQMI_CALLBACK_SIGNATURE")
        if callback_signature is not None:
            self.callback.signature = callback_signature

        if self.standalone is None:
            self.standalone = Standalone()
        standalone_enabled = _get_env_bool("AQMI_STANDALONE_ENABLED")
        if standalone_enabled is not None:
            self.standalone.enabled = standalone_enabled
        standalone_stale_seconds = _get_env_int("AQMI_STANDALONE_STALE_SECONDS")
        if standalone_stale_seconds is not None:
            self.standalone.staleSeconds = standalone_stale_seconds

        if self.delivery is None:
            self.delivery = Delivery()
        delivery_enabled = _get_env_bool("AQMI_DELIVERY_ENABLED")
        if delivery_enabled is not None:
            self.delivery.enabled = delivery_enabled
        delivery_endpoint = _get_env("AQMI_DELIVERY_ENDPOINT")
        if delivery_endpoint is not None:
            self.delivery.endpoint = delivery_endpoint
        delivery_access_key = _get_env("AQMI_DELIVERY_ACCESS_KEY")
        if delivery_access_key is not None:
            self.delivery.accessKey = delivery_access_key
        delivery_secret_key = _get_env("AQMI_DELIVERY_SECRET_KEY")
        if delivery_secret_key is not None:
            self.delivery.secretKey = delivery_secret_key
        delivery_native_bucket = _get_env("AQMI_DELIVERY_NATIVE_BUCKET")
        if delivery_native_bucket is not None:
            self.delivery.nativeBucket = delivery_native_bucket
        delivery_callback = _get_env("AQMI_DELIVERY_CALLBACK")
        if delivery_callback is not None:
            self.delivery.callback = delivery_callback

        return self

    @classmethod
    def load(cls) -> "Config":
        config_path = os.path.join(AQMI_DIR, "config.toml")

        if not os.path.exists(config_path):
            config = cls()
            config_dict = asdict(config)

            with open(config_path, "w", encoding="utf-8") as f:
                toml.dump(config_dict, f)

            return config.apply_env_overrides()

        with open(config_path, "r", encoding="utf-8") as f:
            data = toml.load(f)

        return from_dict(data_class=cls, data=data).apply_env_overrides()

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
