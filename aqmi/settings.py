from typing import Optional
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # uvicorn settings
    uvicorn_workers: int = 1
    uvicorn_reload: bool = False
    uvicorn_timeout_keep_alive: int = 5

    debug: Optional[bool] = False


settings = Settings(_env_parse_none_str="None")
