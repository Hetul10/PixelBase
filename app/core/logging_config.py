import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOG_DIR = Path(__file__).resolve().parents[2] / "logs"
BACKEND_LOG_FILE = LOG_DIR / "backend.log"
FRONTEND_LOG_DIR = Path(__file__).resolve().parents[2] / "frontend" / "logs"
FRONTEND_LOG_FILE = FRONTEND_LOG_DIR / "frontend.log"

COLORS = {
    logging.DEBUG: "\033[36m",    # cyan
    logging.INFO: "\033[32m",     # green
    logging.WARNING: "\033[33m",  # orange/yellow
    logging.ERROR: "\033[31m",    # red
    logging.CRITICAL: "\033[41;97m",
}
RESET = "\033[0m"


class ConsoleFormatter(logging.Formatter):
    def format(self, record):
        message = super().format(record)
        return f"{COLORS.get(record.levelno, '')}{message}{RESET}"


def configure_logging():
    LOG_DIR.mkdir(exist_ok=True)
    FRONTEND_LOG_DIR.mkdir(exist_ok=True)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.handlers.clear()

    format_string = "%(asctime)s | %(levelname)s | %(name)s | %(message)s"
    file_formatter = logging.Formatter(format_string)
    console_formatter = ConsoleFormatter(format_string)

    file_handler = RotatingFileHandler(
        BACKEND_LOG_FILE, maxBytes=5_000_000, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(file_formatter)
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(console_formatter)

    root.addHandler(file_handler)
    root.addHandler(console_handler)

    frontend_logger = logging.getLogger("pixelbase.frontend")
    frontend_logger.setLevel(logging.INFO)
    frontend_logger.propagate = False
    frontend_file_handler = RotatingFileHandler(
        FRONTEND_LOG_FILE, maxBytes=5_000_000, backupCount=3, encoding="utf-8"
    )
    frontend_file_handler.setFormatter(file_formatter)
    frontend_logger.addHandler(frontend_file_handler)
    frontend_logger.addHandler(console_handler)


def get_logger(name):
    return logging.getLogger(name)
