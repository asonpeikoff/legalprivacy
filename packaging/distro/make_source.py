#!/usr/bin/env python3
"""Make the source archive for the official Debian and Fedora packages: only files a distribution may ship.

    python3 packaging/distro/make_source.py [--ref v2.33.0] [--out dist]

Left out: data under terms a distribution can't accept or that we can't document (MS MARCO and GooAQ queries, Google Trends,
BBC headlines, the Tranco list, the word list of unknown origin, the data-science theme built from MS MARCO), the Easter egg
pictures and videos, the Android app, the browser extension, screenshots, and the files for our own bundled packages. The app
works without all of these. What stays of the snapshot is listed in KEEP with its licence.
"""
from __future__ import annotations

import argparse
import gzip
import io
import json
import re
import subprocess
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# Names on the safety list that come only from sources without a free licence (MVPS and someonewhocares.org: non-commercial;
# yoyo.org: none stated) or from no source any more. Mostly ad servers; every adult, gambling and fake-news source is free.
NOT_FREE = Path(__file__).with_name("deny-not-free.txt.gz")
KEEP = {"deny": "MIT, CC-BY and CC-BY-SA-4.0 sources of StevenBlack/hosts", "crux": "CC-BY-4.0 (Chrome UX Report)", "wiki": "CC0-1.0 (Wikimedia pageviews)",
        "opennic": "facts (server addresses)", "malware": "CC0-1.0 (abuse.ch URLhaus) and MIT (malware-filter)",
        "spray": "public domain (OpenDNS public-domain-lists)"}
DROP = re.compile(r"^(android/|browser-extension/|docs/screenshots/|legalprivacy/web/logos/|packaging/|\.github/|data/themes/"
                  r"|data/wordlists/words\.txt$|AGENTS\.md$|CLAUDE\.md$|Dockerfile$|docker-compose\.yml$|\.dockerignore$"
                  r"|legalprivacy\.spec$|legalprivacy_entry\.py$|Start-legalPrivacy\.bat$|start-legalprivacy\.)")
LINUX = ("packaging/linux/legalprivacy.desktop", "packaging/linux/legalprivacy.png", "packaging/linux/49-legalprivacy.rules")


def snapshot(raw: bytes) -> bytes:
    d = json.loads(gzip.decompress(raw))
    out = {"built": d.get("built"), **{k: d[k] for k in KEEP if k in d}}
    drop = set(gzip.decompress(NOT_FREE.read_bytes()).decode().split())
    out["deny"]["items"] = [h for h in out["deny"]["items"] if h not in drop]
    return gzip.compress(json.dumps(out, separators=(",", ":")).encode(), 9, mtime=0)


def build(ref: str, out: Path) -> Path:
    raw = subprocess.run(["git", "-C", str(ROOT), "archive", "--format=tar", ref], check=True, capture_output=True).stdout
    with tarfile.open(fileobj=io.BytesIO(raw)) as src:
        return _write(src, ref, out)


def _write(src: tarfile.TarFile, ref: str, out: Path) -> Path:
    stamp = int(subprocess.run(["git", "-C", str(ROOT), "log", "-1", "--format=%ct", ref], check=True, capture_output=True,
                               text=True).stdout)
    version = re.search(r'^version = "([\d.]+)"', src.extractfile("pyproject.toml").read().decode(), re.M).group(1)  # type: ignore[union-attr]
    top = f"legalprivacy-{version}+ds"
    out.mkdir(parents=True, exist_ok=True)
    target = out / f"legalprivacy_{version}+ds.orig.tar.xz"
    with tarfile.open(target, "w:xz") as tar:
        for m in sorted(src.getmembers(), key=lambda m: m.name):
            if not m.isfile() or (DROP.match(m.name) and m.name not in LINUX):
                continue
            data, name = src.extractfile(m).read(), m.name                              # type: ignore[union-attr]
            if name == "data/feeds/snapshot.json.gz":
                data = snapshot(data)
            if name == "data/wordlists/words2.txt":                       # Webster's Second (web2): the only list used here
                name = "data/wordlists/words.txt"
            info = tarfile.TarInfo(f"{top}/{name}")
            info.size, info.mode, info.mtime = len(data), 0o755 if m.mode & 0o100 else 0o644, stamp
            tar.addfile(info, io.BytesIO(data))
    return target


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ref", default="HEAD")
    ap.add_argument("--out", type=Path, default=ROOT / "dist")
    a = ap.parse_args()
    print(build(a.ref, a.out))
