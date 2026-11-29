import logging

from web.logs import RedactTokens


def test_redacts_tokens():
    rec = logging.LogRecord("x", logging.INFO, __file__, 1,
                            "url %s and access_token=abcDEF123456", ("?request_token=XYZ789abc&a=1",), None)
    assert RedactTokens().filter(rec) is True
    msg = rec.getMessage()
    assert "XYZ789abc" not in msg and "abcDEF123456" not in msg
    assert "request_token=***" in msg and "access_token=***" in msg


def test_uvicorn_access_logger_redacts_tuple_args():
    from uvicorn.logging import AccessFormatter
    from web.logs import configure_logging
    configure_logging()
    lg = logging.getLogger("uvicorn.access")
    rec = lg.makeRecord("uvicorn.access", logging.INFO, __file__, 1,
                        '%s - "%s %s HTTP/%s" %d',
                        ("1.2.3.4:5", "GET", "/admin/kite/callback?request_token=abc123&x=1", "1.1", 302), None)
    assert all(f.filter(rec) for f in lg.filters)
    out = AccessFormatter('%(levelprefix)s %(client_addr)s - "%(request_line)s" %(status_code)s',
                          use_colors=False).format(rec)
    assert "request_token=***" in out and "abc123" not in out
