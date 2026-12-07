import inspect
import logging
import sys

from loguru import logger

# Some modules log through the standard library because the grader imports them and has no loguru.
_PACKAGE = __name__.partition(".")[0]


class _InterceptHandler(logging.Handler):
    """Forward a standard-library log record to loguru."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            level: str | int = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno
        frame, depth = inspect.currentframe(), 0
        while frame is not None and (depth == 0 or frame.f_code.co_filename == logging.__file__):
            frame = frame.f_back
            depth += 1
        logger.opt(depth=depth, exception=record.exc_info).log(level, record.getMessage())


def setup_logger() -> None:
    logger.remove()
    logger.add(sys.stdout, level="DEBUG", enqueue=True, backtrace=True, diagnose=True, colorize=True)
    stdlib = logging.getLogger(_PACKAGE)
    stdlib.handlers = [h for h in stdlib.handlers if not isinstance(h, _InterceptHandler)] + [_InterceptHandler()]
    stdlib.setLevel(logging.DEBUG)
    # loguru already prints these; propagating would duplicate each line once root has a handler.
    stdlib.propagate = False


async def teardown_logger() -> None:
    await logger.complete()
