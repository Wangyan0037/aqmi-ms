from aqmi.qpipline.quality_pipline import QualityPipeline


pipeline = None


def setup_pipeline():
    global pipeline
    pipeline = QualityPipeline()


def get_config():
    from aqmi.config import Config
    return Config.get_config()


def get_quality_pipeline():
    global pipeline

    return pipeline
