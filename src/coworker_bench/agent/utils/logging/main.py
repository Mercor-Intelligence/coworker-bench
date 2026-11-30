import sys

from loguru import logger

from coworker_bench.agent.utils.settings import get_settings

settings = get_settings()


def setup_logger() -> None:
    logger.remove()
    if settings.FILE_LOGGING:
        from .file_logger import file_sink  # import-check-ignore

        logger.add(file_sink, level="DEBUG")
    logger.add(sys.stdout, level="DEBUG", enqueue=True, backtrace=True, diagnose=True, colorize=True)


async def teardown_logger() -> None:
    await logger.complete()
    if settings.FILE_LOGGING:
        from .file_logger import teardown_file_logger  # import-check-ignore

        await teardown_file_logger()
