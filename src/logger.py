"""
logger.py – Centralized rotating logger
Windows: logs/ folder project root madhe
Linux/RPi: /var/log/haas-mnet-adapter/
"""
import logging
import os
import platform
from logging.handlers import RotatingFileHandler

# Import config without circular dependency
import importlib

def _get_log_cfg() -> dict:
    try:
        cfg = importlib.import_module("src.config")
        return cfg.logging_()
    except Exception:
        return {}


def setup(name: str = "haas-mnet") -> logging.Logger:
    cfg = _get_log_cfg()

    # Windows → use logs/ next to project; Linux → /var/log/...
    if platform.system() == "Windows":
        _SRC_DIR     = os.path.dirname(os.path.abspath(__file__))
        _PROJECT_DIR = os.path.dirname(_SRC_DIR)
        default_log_dir = os.path.join(_PROJECT_DIR, "logs")
    else:
        default_log_dir = "/var/log/haas-mnet-adapter"

    log_dir      = cfg.get("log_dir", default_log_dir)
    level        = getattr(logging, cfg.get("level", "INFO").upper(), logging.INFO)
    max_bytes    = cfg.get("max_file_size_mb", 10) * 1024 * 1024
    backup_count = cfg.get("backup_count", 5)

    os.makedirs(log_dir, exist_ok=True)
    log_file = os.path.join(log_dir, "adapter.log")

    fmt = logging.Formatter(
        "%(asctime)s [%(levelname)-8s] %(name)s – %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
    )

    logger = logging.getLogger(name)
    logger.setLevel(level)

    # Avoid duplicate handlers on re-setup
    if logger.handlers:
        return logger

    # File handler
    fh = RotatingFileHandler(log_file, maxBytes=max_bytes, backupCount=backup_count, encoding="utf-8")
    fh.setFormatter(fmt)
    logger.addHandler(fh)

    # Console handler
    if cfg.get("console", True):
        ch = logging.StreamHandler()
        ch.setFormatter(fmt)
        logger.addHandler(ch)

    return logger


def get(name: str = "haas-mnet") -> logging.Logger:
    return logging.getLogger(name)
