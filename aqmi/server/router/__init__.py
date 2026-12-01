import httpx
from pydantic import BaseModel

from aqmi.log import get_logger

logger = get_logger(__name__)


async def callback_supervisor(task_id: str, next_node: str, parameters: dict):
    async with httpx.AsyncClient() as client:
        from aqmi.config import Config
        config = Config.get_config()

        callback = config.callback

        if callback is None:
            logger.error("supervisor callback not settings.")
            return None

        headers = {'content-type': 'application/json'}

        if callback.secret_key:
            headers['secret-key'] = callback.secret_key

        if callback.signature:
            headers['signature'] = callback.signature

        return await client.post(f"{callback.url}/{task_id}/{next_node}",
                                 json=parameters,
                                 headers=headers)
