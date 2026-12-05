"""`launcher --url` prints the running server's own link when one answers (offline)."""
import os
import sys
import tempfile
import threading

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("LEGALPRIVACY_HOME", tempfile.mkdtemp(prefix="legalprivacy-test-"))

from legalprivacy.controller import Controller  # noqa: E402
from legalprivacy.launcher import main  # noqa: E402
from legalprivacy.paths import config_path  # noqa: E402
from legalprivacy.webui import UIServer, _load_token  # noqa: E402


def _serve():
    c = Controller(os.path.join(tempfile.mkdtemp(), "config.yaml"))
    srv = UIServer(c, port=0)
    threading.Thread(target=srv.httpd.serve_forever, daemon=True).start()
    return c, srv


def _write_port(port):
    with open(config_path(), "w", encoding="utf-8") as fh:
        fh.write(f"app:\n  port: {port}\n")


def test_url_prefers_the_running_server_over_the_configured_port(capsys):
    _, srv = _serve()
    try:
        _write_port(srv.port)
        assert main(["--url"]) == 0
        out = capsys.readouterr().out.strip()
        assert out == f"http://127.0.0.1:{srv.port}/?t={srv.token}"
    finally:
        srv.httpd.shutdown()


def test_url_falls_back_to_the_configured_port_when_nothing_runs(capsys):
    _write_port(8765)
    assert main(["--url"]) == 0
    out = capsys.readouterr().out.strip()
    assert out == f"http://127.0.0.1:8765/?t={_load_token()}"
