"""Logging setup. Kite tokens must never reach the logs."""
import logging
import re


class RedactTokens(logging.Filter):
    _rx = re.compile(r"((?:access|request)_token['\"]?\s*[=:]\s*['\"]?)[A-Za-z0-9]+")

    def _sub(self, text: str) -> str:
        return self._rx.sub(r"\1***", text)

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple) and record.args:
            # keep the tuple's shape: uvicorn's AccessFormatter unpacks exactly 5 args
            if isinstance(record.msg, str):
                record.msg = self._sub(record.msg)
            record.args = tuple(self._sub(a) if isinstance(a, str) else a for a in record.args)
            return True
        msg = record.getMessage()
        redacted = self._sub(msg)
        if redacted != msg:
            record.msg, record.args = redacted, ()
        return True


def configure_logging(level: int = logging.INFO) -> None:
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for handler in logging.getLogger().handlers:
        handler.addFilter(RedactTokens())
    for name in ("uvicorn.access", "uvicorn.error"):
        logging.getLogger(name).addFilter(RedactTokens())
