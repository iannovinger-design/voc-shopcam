"""Read the immutable release identity shipped beside the running code."""
import json
from pathlib import Path
import re

VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")


def release_info(root=None):
    root = root or Path(__file__).resolve().parents[1]
    installed = root / "VERSION"
    version_file = installed if installed.is_file() else root / "appliance" / "VERSION"
    try:
        version = version_file.read_text(encoding="ascii").strip()
    except (OSError, ValueError):
        version = ""
    if not VERSION.fullmatch(version):
        version = "Unknown"
    fallback = {"version": version, "build_revision": None,
                "channel": "unknown" if installed.is_file() else "development"}
    try:
        metadata = json.loads((root / "RELEASE.json").read_text(encoding="ascii"))
        if (isinstance(metadata, dict) and metadata.get("version") == version
                and metadata.get("channel") in ("stable", "beta", "development")
                and re.fullmatch(r"[0-9a-f]{64}", str(metadata.get("build_revision", "")))):
            return {key: metadata[key] for key in fallback}
    except (ValueError, OSError):
        pass
    return fallback
