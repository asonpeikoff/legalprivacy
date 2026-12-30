"""Docker probe. Only contact the dashboard on loopback, without proxies or redirects."""
from __future__ import annotations

import http.client
import json
import sys
from pathlib import Path

from .paths import getenv


def check(port: int = 8765) -> str | None:
    """Return a fixed error message on failure. Docker retains probe output, so never echo the reply or token."""
    try:
        token = (Path(getenv("HOME", "/data")) / "ui_token").read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return "Cannot read the dashboard token."
    if not token:
        return "The dashboard token is empty."
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("GET", "/api/health", headers={"X-Token": token})
        response = conn.getresponse()
        if response.status == 503:
            return "Service degraded. Check the dashboard log."
        if response.status != 200:
            return "Dashboard refused the health check."
        body = response.read(257)
        if len(body) <= 256 and json.loads(body) in ({"legalprivacy": "running"}, {"legalprivacy": "idle"}):
            return None
    except (OSError, http.client.HTTPException, ValueError):
        return "Dashboard did not answer the health check correctly."
    finally:
        conn.close()
    return "Unexpected dashboard response."


if __name__ == "__main__":
    sys.exit(check(int(sys.argv[1]) if len(sys.argv) > 1 else 8765))
