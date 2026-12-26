#!/usr/bin/env python3
"""Print the pip requirements of the installed Home Assistant's Bluetooth stack.

The test suite runs Home Assistant's real ``bluetooth`` component, whose
dependencies are pinned per Home Assistant release and are not installed with
the core package. Reading them from the installed manifests keeps CI in step
with whatever release pytest-homeassistant-custom-component brought in:

    pip install $(python scripts/ha_bluetooth_requirements.py)
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys

COMPONENTS = ("usb", "bluetooth", "bluetooth_adapters")


def main() -> int:
    spec = importlib.util.find_spec("homeassistant")
    if spec is None or not spec.submodule_search_locations:
        print("homeassistant is not installed", file=sys.stderr)
        return 1
    components_dir = Path(next(iter(spec.submodule_search_locations))) / "components"
    requirements: list[str] = []
    for component in COMPONENTS:
        manifest = json.loads((components_dir / component / "manifest.json").read_text())
        for requirement in manifest.get("requirements", []):
            if requirement not in requirements:
                requirements.append(requirement)
    print(" ".join(requirements))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
