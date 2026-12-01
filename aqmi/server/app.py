from datetime import datetime

from fastapi import Depends, FastAPI
from fastapi.concurrency import asynccontextmanager
from fastapi.middleware.cors import CORSMiddleware

from aqmi.config import Config
from aqmi.log import get_logger
from aqmi.server.context import get_config, setup_pipeline
from aqmi.server.router.extract import router as extract_router
from aqmi.server.router.multispectral import router as multispectral_router
from aqmi.server.router.process import router as process_router
from aqmi.server.router.qt import router as qt_router
from aqmi.utils.delivery import is_delivery_configured
from aqmi.utils.standalone import is_standalone_enabled

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    Config.setup()
    setup_pipeline()

    logger.debug("aqmi startup")

    yield

    await close()


async def close():
    logger.debug("aqmi close")


app = FastAPI(
    title="Violet API",
    version="0.1.0",
    swagger_ui_parameters={"syntaxHighlight": False},
    lifespan=lifespan,
)

app.include_router(qt_router)
app.include_router(extract_router)
app.include_router(multispectral_router)
app.include_router(process_router)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
async def health_check(config: Config = Depends(get_config)):
    delivery_configured, delivery_reason = is_delivery_configured(config.delivery)
    return {
        "status": "healthy",
        "standaloneEnabled": is_standalone_enabled(config),
        "deliveryConfigured": delivery_configured,
        "deliveryStatus": delivery_reason,
        "timestamp": datetime.now().isoformat(),
    }


if __name__ == "__main__":
    import uvicorn
    from aqmi.settings import settings

    uvicorn.run(
        app,
        host="0.0.0.0",
        port=1089,
        workers=settings.uvicorn_workers,
        reload=settings.uvicorn_reload,
        timeout_keep_alive=settings.uvicorn_timeout_keep_alive,
    )
