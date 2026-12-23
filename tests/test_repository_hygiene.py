"""The privacy audit must pass on the repository and must catch real leaks."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parent.parent
AUDIT = ROOT / "scripts" / "audit_no_secrets.py"


def _load_audit():
    spec = importlib.util.spec_from_file_location("audit_no_secrets", AUDIT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_repository_passes_the_generic_audit() -> None:
    result = subprocess.run(
        [sys.executable, str(AUDIT)], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    assert "AUDIT PASSED" in result.stdout


@pytest.mark.parametrize(
    ("line", "label"),
    [
        # Built at run time so this file itself stays clean.
        (":".join(["5A", "5B", "5C", "5D", "5E", "5F"]), "Hardware MAC address"),
        ("-".join(["90", "BF", "D9", "12", "34", "56"]), "Hardware MAC address"),
        ("key = " + "0f" * 16, "Potential 16-byte hex key"),
        ("/" + "Users" + "/someone/captures", "Local user home path"),
        ("host 192." + "168.1.20", "Private LAN"),
        ("proxy at kitchen-proxy." + "local", "Local mDNS"),
    ],
)
def test_audit_flags_leaks(tmp_path: Path, line: str, label: str) -> None:
    audit = _load_audit()
    audit.ROOT = tmp_path
    leaked = tmp_path / "notes.md"
    leaked.write_text(f"harmless\n{line}\n")
    issues = audit.check_text_file(leaked)
    assert any(label in issue for issue in issues), issues


def test_audit_allows_synthetic_addresses_and_protocol_constants(tmp_path: Path) -> None:
    audit = _load_audit()
    audit.ROOT = tmp_path
    clean = tmp_path / "notes.md"
    clean.write_text(
        "AA:BB:CC:DD:EE:FF aa:bb:cc:00:00:01 00:00:00:00:00:01\n"
        "5b41ec057ed63196b7cfaebe3c22eca2 7b1f4d8bb6446e22a23f8ed0fd9279d6\n"
        "5f848136-ed6f-12e1-91d8-0b73d5de6570 AA:BB:CC:XX:YY:ZZ\n"
    )
    assert audit.check_text_file(clean) == []


def test_audit_flags_png_metadata(tmp_path: Path) -> None:
    pytest.importorskip("PIL")
    from PIL import Image
    from PIL.PngImagePlugin import PngInfo

    audit = _load_audit()
    audit.ROOT = tmp_path
    info = PngInfo()
    info.add_text("Author", "someone")
    tagged = tmp_path / "tagged.png"
    Image.new("RGBA", (4, 4)).save(tagged, pnginfo=info)
    clean = tmp_path / "clean.png"
    Image.new("RGBA", (4, 4)).save(clean)

    assert any("tEXt" in issue for issue in audit.check_png_clean(tagged))
    assert audit.check_png_clean(clean) == []
    for name in ("icon.png", "icon@2x.png", "logo.png", "logo@2x.png"):
        audit.ROOT = ROOT
        brand = ROOT / "custom_components" / "eufy_smarttrack_ble" / "brand" / name
        assert audit.check_png_clean(brand) == []
