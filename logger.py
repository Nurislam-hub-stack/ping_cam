"""Настройка логирования."""
import logging
import sys
from pathlib import Path

LOG_DIR = Path(__file__).parent / "logs"
LOG_DIR.mkdir(exist_ok=True)

_configured = False


def get_logger(name: str) -> logging.Logger:
    global _configured
    if not _configured:
        fmt = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
        datefmt = "%Y-%m-%d %H:%M:%S"

        handlers = [
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(LOG_DIR / "ping_manager.log", encoding="utf-8"),
        ]

        logging.basicConfig(level=logging.INFO, format=fmt, datefmt=datefmt, handlers=handlers)
        _configured = True

    return logging.getLogger(name)
