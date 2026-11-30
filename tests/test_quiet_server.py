import io
import contextlib

from webapp.server import QuietServer


def _call(err):
    srv = QuietServer.__new__(QuietServer)
    buf = io.StringIO()
    with contextlib.redirect_stderr(buf):
        try:
            raise err
        except Exception:
            srv.handle_error(None, ("127.0.0.1", 1))
    return buf.getvalue()


def test_client_disconnect_is_silent():
    assert _call(ConnectionAbortedError(10053, "aborted")) == ""
    assert _call(ConnectionResetError()) == ""
    assert _call(BrokenPipeError()) == ""


def test_other_errors_still_logged():
    assert "ValueError" in _call(ValueError("boom"))
