import logging

from web.logs import RedactTokens


def test_redacts_tokens():
    rec = logging.LogRecord("x", logging.INFO, __file__, 1,
                            "url %s and access_token=abcDEF123456", ("?request_token=XYZ789abc&a=1",), None)
    assert RedactTokens().filter(rec) is True
    msg = rec.getMessage()
    assert "XYZ789abc" not in msg and "abcDEF123456" not in msg
    assert "request_token=***" in msg and "access_token=***" in msg
