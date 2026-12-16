#!/usr/bin/env python3
"""Make the release's checksum file and firmware manifest from a build.

    scripts/make-release-files.py --version 0.6.0 --dir firmware/build [--repo GregsGreyCode/logos-voice-pe]

Reads ``logos-voice-pe.factory.bin`` and ``logos-voice-pe.ota.bin`` in --dir and writes, beside them:

- ``sha256sums.txt``: SHA-256 of the two images and the manifest (``sha256sum -c`` format);
- ``manifest.json``: one file for two readers, with the image paths relative to it:
  * ESP Web Tools (the web installer, docs/index.html) reads ``name``, ``version``, ``new_install_prompt_erase`` and
    ``builds[].parts`` (the factory image, written at offset 0).
  * The speaker's ESPHome ``update: platform: http_request`` reads ``name``, ``version`` and ``builds[]`` for its chip
    (``chipFamily`` "ESP32-S3"): ``ota.path`` (relative to the manifest's address, ESPHome joins them), ``ota.md5``
    (checked while it downloads), and optionally ``ota.summary`` and ``ota.release_url`` (shown in Home Assistant).
    Its "an update is on offer" test is ``version`` != the version the firmware was built with (``logos_version``), so
    this ``version`` must be exactly the release number the firmware was built with.

Python standard library only.
"""
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

FACTORY = "logos-voice-pe.factory.bin"
OTA = "logos-voice-pe.ota.bin"
VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")


def digest(path: Path, algorithm: str) -> str:
    h = hashlib.new(algorithm)
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def manifest(version: str, repo: str, ota_md5: str, summary: str) -> dict:
    return {
        "name": "Logos Voice PE",
        "version": version,
        # Without this ESP Web Tools erases the whole flash (Wi-Fi, API key) before installing; with it the dialog asks,
        # "Erase device" unticked.
        "new_install_prompt_erase": True,
        "home_assistant_domain": "esphome",
        "builds": [{
            "chipFamily": "ESP32-S3",
            "parts": [{"path": FACTORY, "offset": 0}],
            "ota": {
                "path": OTA,
                "md5": ota_md5,
                "summary": summary,
                "release_url": f"https://github.com/{repo}/releases/tag/v{version}",
            },
        }],
    }


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--version", required=True, help="the release number, without the v (0.6.0)")
    ap.add_argument("--dir", required=True, type=Path, help="where the two .bin files are; the output goes there too")
    ap.add_argument("--repo", default="GregsGreyCode/logos-voice-pe")
    ap.add_argument("--summary", default="", help="one line shown with the update in Home Assistant")
    args = ap.parse_args(argv)
    if not VERSION.match(args.version):
        ap.error(f"--version must look like 0.6.0, not {args.version!r}")
    for name in (FACTORY, OTA):
        if not (args.dir / name).is_file():
            ap.error(f"{args.dir / name} is missing")
    summary = args.summary or f"Logos firmware {args.version}"
    doc = manifest(args.version, args.repo, digest(args.dir / OTA, "md5"), summary)
    (args.dir / "manifest.json").write_text(json.dumps(doc, indent=2) + "\n")
    sums = "".join(f"{digest(args.dir / n, 'sha256')}  {n}\n" for n in (FACTORY, OTA, "manifest.json"))
    (args.dir / "sha256sums.txt").write_text(sums)
    print(sums, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
