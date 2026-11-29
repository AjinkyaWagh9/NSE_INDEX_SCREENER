"""Logging setup. Kite tokens must never reach the logs."""
import logging
import re


class RedactTokens(logging.Filter):
    _rx = re.compile(r"((?:access|request)_token['\"]?\s*[=:]\s*['\"]?)[A-Za-z0-9]+")

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        redacted = self._rx.sub(r"\1***", msg)
        if redacted != msg:
            record.msg, record.args = redacted, ()
        return True


def configure_logging(level: int = logging.INFO) -> None:
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for handler in logging.getLogger().handlers:
        handler.addFilter(RedactTokens())
    for name in ("uvicorn.access", "uvicorn.error"):
        logging.getLogger(name).addFilter(RedactTokens())
