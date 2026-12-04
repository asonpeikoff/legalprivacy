"""Tor Expert Bundle download: a stalled download resumes, and a vanished download folder does not kill it (offline)."""
import hashlib
import io
import os
import shutil
import sys
import tarfile
import tempfile
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("LEGALPRIVACY_HOME", tempfile.mkdtemp(prefix="legalprivacy-test-"))

import legalprivacy.tormanager as tm  # noqa: E402
from legalprivacy.events import EventLog  # noqa: E402
from legalprivacy.paths import tor_dir  # noqa: E402


def _bundle_bytes() -> bytes:
    """A tiny tar.gz standing in for the Expert Bundle: one file, known checksum."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        data = b"fake tor binary\n"
        info = tarfile.TarInfo("tor/tor")   # _install requires the extracted tor binary to exist
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class _Resp:
    """A fake HTTP response: serves `data` from `start`, then stalls once if told to."""

    def __init__(self, data: bytes, status: int, stall_after: int | None = None):
        self._data = data
        self.status = status
        self._pos = 0
        self._stall_after = stall_after
        self.headers = {"Content-Length": str(len(data))}

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False

    def read(self, n: int = -1) -> bytes:
        if self._stall_after is not None and self._pos >= self._stall_after:
            raise TimeoutError("timed out")
        end = len(self._data) if n < 0 else min(len(self._data), self._pos + n)
        chunk = self._data[self._pos:end]
        self._pos = end
        return chunk


def _manager(monkeypatch, tmp_path, script):
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
    monkeypatch.setattr(tm, "platform_key", lambda: ("linux", "x86_64"))
    monkeypatch.setattr(tm.TorManager, "_pick_bundle", staticmethod(lambda *a: ("16.0.3", "tor-expert-bundle-linux-x86_64-16.0.3.tar.gz")))
    monkeypatch.setattr(tm.TorManager, "_verify_sums_signature", lambda self, *a: None)
    monkeypatch.setattr("time.sleep", lambda s: None)
    data = _bundle_bytes()
    monkeypatch.setattr(tm, "_http_get", lambda url: f"{hashlib.sha256(data).hexdigest()}  tor-expert-bundle-linux-x86_64-16.0.3.tar.gz\n".encode())

    def _open(req, timeout=60):
        rng = (req.headers.get("Range") or req.get_header("Range") or "")
        start = int(rng.split("=")[1].split("-")[0]) if rng.startswith("bytes=") else 0
        return script.pop(0)(data, start)

    monkeypatch.setattr(urllib.request, "urlopen", _open)
    return tm.TorManager(EventLog()), data


def test_a_download_whose_folder_vanishes_midway_starts_over_and_finishes(tmp_path, monkeypatch):
    """Live failure (Dec 4, 2026): the first attempt stalled at 5,505,024 of 33,776,202 bytes, and every retry
    then died with [Errno 2] on the half-downloaded file — its folder was gone by retry time, and the loop
    never re-created it or checked the partial file was still there. The download must start over cleanly."""
    script = []
    mgr, data = _manager(monkeypatch, tmp_path, script)

    def first(data, start):
        # The first attempt writes 30 bytes, then the connection stalls — and the whole download
        # folder disappears before the retry (whatever removed it on the live machine).
        shutil.rmtree(tor_dir(), ignore_errors=True)
        return _Resp(data[:30], 200, stall_after=30)

    def second(data, start):
        assert start == 0          # a fresh download: no Range for bytes that are not on disk
        return _Resp(data, 200)

    script.extend([first, second])
    mgr._install()
    assert (tor_dir() / "bundle" / "tor" / "tor").read_text() == "fake tor binary\n"


def test_a_download_with_its_partial_file_intact_resumes_where_it_left_off(tmp_path, monkeypatch):
    script = []
    mgr, data = _manager(monkeypatch, tmp_path, script)

    def first(data, start):
        return _Resp(data[:40], 200, stall_after=40)

    def second(data, start):
        assert start == 40         # the partial file is still there: resume from it, do not start over
        return _Resp(data[40:], 206)

    script.extend([first, second])
    mgr._install()
    assert (tor_dir() / "bundle" / "tor" / "tor").read_text() == "fake tor binary\n"
