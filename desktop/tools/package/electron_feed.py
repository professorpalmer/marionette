"""Writes the update files that the Electron app reads: latest-mac.yml, latest.yml, latest-linux.yml.

    electron_feed.py --version X.Y.Z --out DIR [--mac ARM_ZIP] [--intel UNIVERSAL_ZIP]
                     [--windows SETUP] [--linux APPIMAGE]

On an Apple chip the Electron updater takes the zip with "arm64" in its name. An Intel Mac takes the
other one, so `--intel` is a last Electron build. Without it an Intel Mac shows an error.
"""
from __future__ import annotations

import argparse
import base64
import datetime
import hashlib
import json
from pathlib import Path


def entry(path: str) -> dict:
    file = Path(path)
    digest = hashlib.sha512()
    with open(file, "rb") as f:
        for part in iter(lambda: f.read(1 << 20), b""):
            digest.update(part)
    return {"url": file.name, "sha512": base64.b64encode(digest.digest()).decode(), "size": file.stat().st_size}


def feed(version: str, files: list[dict], more: dict) -> str:
    last = files[-1]
    # JSON is YAML too, and it needs no YAML writer.
    return json.dumps({"version": version, "files": files, "path": last["url"], "sha512": last["sha512"],
                       "releaseDate": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"), **more}, indent=2) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser()
    for name in ("version", "out"):
        ap.add_argument(f"--{name}", required=True)
    for name in ("mac", "intel", "windows", "linux"):
        ap.add_argument(f"--{name}")
    a = ap.parse_args()
    if a.mac and "arm64" not in Path(a.mac).name or a.intel and "arm64" in Path(a.intel).name:
        ap.error('only the file of --mac has "arm64" in its name')
    out = Path(a.out)
    # The updater compares the version of the kernel. Darwin 22 is macOS 13, the oldest macOS of the new app.
    # On Linux the app needs glibc 2.35. Ubuntu 20.04 (Linux 5.15 at most) and Debian 11 (5.10) have an older one.
    for name, files, more in (("latest-mac.yml", [a.mac, a.intel], {"minimumSystemVersion": "22.0.0"}),
                              ("latest.yml", [a.windows], {}),
                              ("latest-linux.yml", [a.linux], {"minimumSystemVersion": "5.16.0"})):
        found = [entry(f) for f in files if f]
        if found:
            (out / name).write_text(feed(a.version, found, more), encoding="utf-8")
            print(name, [f["url"] for f in found])


if __name__ == "__main__":
    main()
