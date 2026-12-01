import logging
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .security import private_directory


def configure_logging(directory: Path) -> logging.Logger:
    private_directory(directory)
    logger = logging.getLogger("monjong_bot")
    logger.propagate = False
    logger.setLevel(logging.INFO)
    for current in list(logger.handlers):
        logger.removeHandler(current)
        current.close()
    cutoff = time.time() - 14 * 86400
    for path in directory.glob("monjong.log*"):
        if not path.is_symlink() and path.is_file() and path.stat().st_mtime < cutoff:
            path.unlink()
    handler = RotatingFileHandler(directory / "monjong.log", maxBytes=2_000_000, backupCount=5)
    handler.setFormatter(logging.Formatter("%(asctime)sZ %(levelname)s %(message)s"))
    handler.formatter.converter = time.gmtime
    logger.addHandler(handler)
    return logger
