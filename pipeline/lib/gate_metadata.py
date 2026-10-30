#!/usr/bin/env python3
"""Trusted bounded metadata selection; repository command execution stays contained."""
import json
from pathlib import Path
from run_identity import _read


def package(path):
    path = Path(path)
    if not path.exists() and not path.is_symlink():
        return {}
    if path.is_symlink():
        raise ValueError("package metadata aliases are refused")
    data = json.loads(_read(path, 1024 * 1024).decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("package metadata must be an object")
    for field in ("scripts", "dependencies", "devDependencies"):
        if field in data and (not isinstance(data[field], dict) or any(not isinstance(value, str) for value in data[field].values())):
            raise ValueError("invalid package metadata field")
    return data


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit("Import gate_metadata from a trusted adapter")
