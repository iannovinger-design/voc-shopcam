"""Collect approved ShopCam source and byte-identical Beta 1 build companions."""

import argparse
import gzip
import hashlib
import io
import json
from pathlib import Path
import tarfile

from pack_factory_overlay import GUEST_RECIPE, GUEST_TESTS
from prepare_image_payload import IMAGE_FILES


ROOT = Path(__file__).resolve().parents[1]
BASELINE_SHA256 = "e6c7fa8b14cfc13201fa106ea4914ebcde1d5ab0fb0fda1e6d32b5869c02a4aa"
BASELINE_FILES = {
    "build/build-restricted-ffmpeg.sh", "build/ffmpeg-v4l2-h264-joined-headers.patch",
    "build/image_storage.py", "build/verify_image.py", "build/build_virtual_image.py",
    "build/pillow/qualify-pillow-in-chroot.sh", "build/pillow/pillow-input/SHA256SUMS",
    "sources/pillow-13.0.0.tar.gz", "sources/ffmpeg_7.1.6.orig.tar.xz",
    "Clean-OS-Notice-Index.json", "Clean-OS-Notices.tar.gz", "Clean-OS-Source-Inventory.tsv",
    "Release-OS-Source-Assets.tsv",
}
DOCS = ("README.md", "QUICK-START.md", "RELEASE-NOTES.md", "HARDWARE.md",
        "TROUBLESHOOTING.md", "LICENSING.md", "CONTRIBUTING.md", "LICENSE")
TOOLS = ("prepare_image_payload.py", "pack_factory_overlay.py", "prepare_release_manifest.py",
         "install_beta1_release_trust.py", "pack_corresponding_source.py", "run_beta2_factory_build.py")


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def add(output, name, data):
    entry = tarfile.TarInfo(name)
    entry.size = len(data)
    output.addfile(entry, io.BytesIO(data))


def pack(args):
    if sha256(args.baseline) != BASELINE_SHA256:
        raise ValueError("Beta 1 source does not match the published SHA-256.")
    manifest = json.loads(args.manifest.read_bytes())
    if sha256(args.archive) != manifest["sha256"]:
        raise ValueError("The qualified appliance archive differs from the release manifest.")
    retained = set()
    with (args.output.open("xb") as target,
          gzip.GzipFile(filename="", fileobj=target, mode="wb", mtime=0, compresslevel=1) as zipped,
          tarfile.open(fileobj=zipped, mode="w|") as output,
          tarfile.open(args.archive) as candidate,
          tarfile.open(args.baseline, "r|gz") as baseline):
        for member in candidate:
            if member.isfile() and (member.name == "requirements.txt" or member.name.startswith(("appliance/", "shopcam/"))):
                add(output, "ShopCam/" + member.name, candidate.extractfile(member).read())
        for member in baseline:
            if member.isfile() and member.name in BASELINE_FILES:
                add(output, member.name, baseline.extractfile(member).read())
                retained.add(member.name)
        if retained != BASELINE_FILES:
            raise ValueError(f"Missing retained source inputs: {sorted(BASELINE_FILES - retained)}")
        for name in DOCS:
            add(output, "ShopCam/" + name, (ROOT / name).read_bytes())
        for name in IMAGE_FILES:
            add(output, "ShopCam/image/" + name, (ROOT / "image" / name).read_text(encoding="utf-8").encode())
        for name in TOOLS:
            add(output, "ShopCam/tools/" + name, (ROOT / "tools" / name).read_text(encoding="utf-8").encode())
        for name in (f"image/{GUEST_RECIPE}", *(f"tests/{test}" for test in GUEST_TESTS if test != "pi_local_install.py")):
            add(output, "build/base/" + name, (args.builder / name).read_text(encoding="utf-8").encode())
        add(output, "ShopCam/tests/factory/pi_local_install.py", (ROOT / "tests/factory/pi_local_install.py").read_bytes())
    print(sha256(args.output))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("archive", "manifest", "baseline", "builder", "output"):
        parser.add_argument(name, type=Path)
    try:
        pack(parser.parse_args())
    except (KeyError, OSError, ValueError, tarfile.TarError) as error:
        parser.exit(1, f"ShopCam corresponding source: {error}\n")


if __name__ == "__main__":
    main()
