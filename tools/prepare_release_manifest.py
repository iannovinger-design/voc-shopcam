"""Prepare unsigned update metadata for an independently approved appliance archive."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import tarfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("expected_sha256")
    parser.add_argument("expected_revision")
    parser.add_argument("--notes", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    with args.archive.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if digest != args.expected_sha256:
        parser.error("The appliance archive differs from the approved SHA-256.")
    with tarfile.open(args.archive) as package:
        release = json.load(package.extractfile("appliance/RELEASE.json"))
    version = release.get("version", "")
    channel = release.get("channel")
    if (not re.fullmatch(r"(?:0|[1-9][0-9]{0,7})(?:\.(?:0|[1-9][0-9]{0,7})){2}", version)
            or not re.fullmatch(r"[0-9a-f]{64}", args.expected_revision)
            or release.get("build_revision") != args.expected_revision
            or channel not in {"stable", "beta"}
            or args.archive.name != f"ShopCam-Appliance-{version}.tar.gz"
            or args.output.name != f"{channel}.json"):
        parser.error("The archive identity does not match the approved release.")
    manifest = {
        "version": version, "channel": channel, "notes": args.notes,
        "sha256": digest, "size": args.archive.stat().st_size,
    }
    encoded = (json.dumps(manifest, ensure_ascii=True, separators=(",", ":")) + "\n").encode("ascii")
    if len(encoded) > 16384 or not 0 < manifest["size"] <= 256 * 1024 * 1024:
        parser.error("The manifest or package exceeds the ShopCam updater limit.")
    with args.output.open("xb") as target:
        target.write(encoded)
    print(hashlib.sha256(encoded).hexdigest())


if __name__ == "__main__":
    main()
