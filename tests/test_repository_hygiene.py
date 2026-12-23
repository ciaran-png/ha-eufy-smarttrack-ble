"""The privacy audit, with this repository's own settings, still catches leaks.

tests/test_privacy_audit.py tests the shared checks with neutral settings and
runs the audit on the repository. This file pins what the config block of
scripts/audit_no_secrets.py accepts and refuses here. Text that the audit
rejects is put together at run time, so this file itself stays clean.
"""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import subprocess
import sys
from types import ModuleType
import uuid

import pytest

from custom_components.eufy_smarttrack_ble import protocol

ROOT = Path(__file__).resolve().parent.parent
AUDIT = ROOT / "scripts" / "audit_no_secrets.py"

# Six bytes that are in no placeholder range, and a UUID in no vendor range.
FOREIGN = [f"{value:02X}" for value in range(0x5A, 0x60)]
FOREIGN_UUID = "-".join(["1b2c3d4e", "5f60", "4a7b", "8c9d", "".join(FOREIGN).lower()])


@pytest.fixture(scope="module")
def audit() -> ModuleType:
    """The audit script, loaded with the settings of this repository."""
    spec = importlib.util.spec_from_file_location("audit_no_secrets", AUDIT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("line", "label"),
    [
        (":".join(FOREIGN), "Hardware address (MAC)"),
        ("-".join(FOREIGN).lower(), "Hardware address (MAC)"),
        (":".join(["FF"] * 6), "Hardware address (MAC)"),
        ("key = " + "0f" * 16, "Potential 16-byte hex key"),
        ("peripheral " + FOREIGN_UUID, "Device identifier (UUID)"),
        ("/" + "Users" + "/someone/captures", "Local user home path"),
        ("host 192." + "168.1.20", "Private LAN"),
        ("proxy at kitchen-proxy." + "local", "Local mDNS"),
    ],
)
def test_audit_flags_leaks(audit: ModuleType, line: str, label: str) -> None:
    issues = audit.scan_text(f"harmless\n{line}\n")
    assert any(issue.startswith("2: ") and label in issue for issue in issues), issues


def test_audit_allows_placeholders_and_published_constants(audit: ModuleType) -> None:
    """Synthetic addresses and every constant of protocol.py pass."""
    uuids = sorted(value for name, value in vars(protocol).items() if name.startswith("UUID_"))
    ibeacon_uuid = protocol.FIND_PHONE_IBEACON_PREFIX[2:]
    clean = "\n".join(
        [
            "AA:BB:CC:DD:EE:FF aa:bb:cc:00:00:01 00:00:00:00:00:01 AA:BB:CC:XX:YY:ZZ",
            protocol.RING_START_PAYLOAD.hex() + " " + protocol.RING_STOP_PAYLOAD.hex(),
            ibeacon_uuid.hex() + " " + str(uuid.UUID(bytes=ibeacon_uuid)),
            *uuids,
        ]
    )
    assert len(uuids) > 5
    assert audit.scan_text(clean) == []


def test_command_line_fails_on_a_tree_with_leaks(tmp_path: Path) -> None:
    """The script, run the way CI runs it, refuses leaks built at run time."""
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "notes.md").write_text("tag " + ":".join(FOREIGN) + "\n")
    # Not ignored by git here, so audited: a virtualenv folder without the dot.
    (tmp_path / "venv").mkdir()
    (tmp_path / "venv" / "notes.md").write_text("/" + "home" + "/someone/bench\n")
    (tmp_path / "secrets.example.yaml").write_text("wifi: example\n")
    (tmp_path / "trace.jsonl").write_text("{}\n")

    env = {key: value for key, value in os.environ.items() if key != "AUDIT_PRIVATE_VALUES"}
    result = subprocess.run(
        [sys.executable, str(AUDIT), "--root", str(tmp_path)],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "AUDIT FAILED (4 issue(s) across 4 files)" in result.stderr
    for expected in (
        "docs/notes.md:1: Hardware address (MAC)",
        "venv/notes.md:1: Local user home path",
        "secrets.example.yaml: forbidden file name containing 'secret'",
        "trace.jsonl: forbidden file extension '.jsonl'",
    ):
        assert expected in result.stderr, result.stderr
