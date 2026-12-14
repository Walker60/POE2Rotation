import logging
import logging.handlers
import os

from poe2bot import config

_LOGGER_NAME = "poe2bot"
_configured = False
# Set instead of raising if the log file can't be opened: get_logger() runs at
# import time, before main() can catch anything. main() checks and reports it.
file_logging_error = None


def get_logger():
    """Shared logger: rotates to logs/poe2bot.log and echoes to the console.

    Level is INFO; per-step chatter is DEBUG.
    """
    global _configured, file_logging_error
    logger = logging.getLogger(_LOGGER_NAME)
    if not _configured:
        logger.setLevel(logging.INFO)

        try:
            os.makedirs(config.LOGS_DIR, exist_ok=True)
            file_handler = logging.handlers.RotatingFileHandler(
                os.path.join(config.LOGS_DIR, "poe2bot.log"), maxBytes=1_000_000, backupCount=3)
        except OSError as e:
            file_logging_error = e
        else:
            file_handler.setFormatter(logging.Formatter("%(asctime)s [%(threadName)s] %(levelname)s %(message)s"))
            logger.addHandler(file_handler)

        console_handler = logging.StreamHandler()
        console_handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(console_handler)

        _configured = True
    return logger
