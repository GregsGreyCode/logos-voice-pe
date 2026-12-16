"""scripts/make-release-files.py: the manifest has what ESPHome's http_request update (and ESP Web Tools) read."""
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
SCRIPT = ROOT / "scripts" / "make-release-files.py"


def _run(tmp_path: Path, version: str) -> subprocess.CompletedProcess:
    (tmp_path / "logos-voice-pe.factory.bin").write_bytes(b"factory" * 100)
    (tmp_path / "logos-voice-pe.ota.bin").write_bytes(b"ota" * 100)
    return subprocess.run([sys.executable, str(SCRIPT), "--version", version, "--dir", str(tmp_path)],
                          capture_output=True, text=True)


def test_manifest_fields_esphome_requires(tmp_path: Path) -> None:
    assert _run(tmp_path, "0.6.0").returncode == 0
    m = json.loads((tmp_path / "manifest.json").read_text())
    # http_request_update.cpp: name (string), version (string), builds (array) with chipFamily == ESPHOME_VARIANT,
    # ota.path and ota.md5 (strings); ota.summary and ota.release_url optional.
    assert m["name"] and m["version"] == "0.6.0"
    (build,) = m["builds"]
    assert build["chipFamily"] == "ESP32-S3"
    assert build["ota"]["path"] == "logos-voice-pe.ota.bin"          # relative: ESPHome joins it to the manifest's address
    assert build["ota"]["md5"] == hashlib.md5(b"ota" * 100).hexdigest() and re.fullmatch(r"[0-9a-f]{32}", build["ota"]["md5"])
    assert build["ota"]["release_url"].endswith("/releases/tag/v0.6.0")
    # ESP Web Tools: parts with path and offset; asks before erasing.
    assert build["parts"] == [{"path": "logos-voice-pe.factory.bin", "offset": 0}]
    assert m["new_install_prompt_erase"] is True


def test_checksums_verify(tmp_path: Path) -> None:
    assert _run(tmp_path, "1.2.3").returncode == 0
    lines = (tmp_path / "sha256sums.txt").read_text().splitlines()
    assert len(lines) == 3
    for line in lines:
        digest, name = line.split("  ")
        assert hashlib.sha256((tmp_path / name).read_bytes()).hexdigest() == digest


def test_a_bad_version_is_refused(tmp_path: Path) -> None:
    for bad in ("v0.6.0", "0.6", "dev"):
        assert _run(tmp_path, bad).returncode != 0


def test_the_integration_version_is_a_release_number() -> None:
    version = json.loads((ROOT / "custom_components" / "logos" / "manifest.json").read_text())["version"]
    assert re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version)
