"""Build and verify the signed 0.6.11 factory image on ShopPC1."""

import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys

from image_storage import check_storage


BASE_SHA256 = "f2165bf21b6b712ec7ab7f06f3865a0fe8e0c9c41983af12dafcfbf9bd5c8c2f"
INPUT_SHA256 = "438e0eb0eb083963da544f0f6fac8f548667b7a37bdb73afbc55c204cfd6e600"
BUILD_BUDGET = 10 * 1024**3


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def run(args):
    work = Path(__file__).resolve().parents[1]
    if os.environ.get("COMPUTERNAME", "").lower() != "shoppc1" or str(work).startswith("\\\\"):
        raise ValueError("Run this launcher on ShopPC1 using its local build-share directory.")
    base = work.parent / "Public-Beta-1-release-staging/ShopCam-0.6.7-Pi-arm64.img"
    runtime = work.parent / "Public-Beta-1-private/runtime"
    raw = work / "ShopCam-0.6.11-Pi-arm64.img"
    compressed = work / "ShopCam-Public-Beta-2-Pi4.img.zst"
    log = work / "arm64-build.log"
    report = work / "Image-Verification.json"
    for path in (raw, compressed, log, report):
        if path.exists():
            raise ValueError(f"Output exists. Retain this run for review: {path.name}")
    check_storage([(work, BUILD_BUDGET)], reviewed=args.reviewed)
    if digest(work / "inputs.img") != INPUT_SHA256:
        raise ValueError("The ARM64 input drive differs from the verified production-signed input.")
    if digest(base) != BASE_SHA256:
        raise ValueError("Frozen Public Beta 1 base image SHA-256 mismatch.")
    if not (runtime / "tools-2025/qemu-system-aarch64.exe").is_file():
        raise ValueError("The retained ARM64 runtime was not found.")
    print("Copying the verified base into a new build file.", flush=True)
    with base.open("rb") as source, raw.open("xb") as target:
        shutil.copyfileobj(source, target, length=8 * 1024**2)
    if digest(raw) != BASE_SHA256:
        raise ValueError("The disposable working image differs from the frozen base.")

    command = [sys.executable, "-B", str(work / "tools/build_virtual_image.py"), str(work),
               "build", str(runtime), "--space", str(work), str(BUILD_BUDGET - raw.stat().st_size)]
    if args.reviewed:
        command.append("--reviewed")
    print(f"Running the offline ARM64 build. Log: {log}", flush=True)
    with log.open("xb") as output:
        subprocess.run(command, stdout=output, stderr=subprocess.STDOUT, check=True)
    build_log = log.read_bytes()
    if b"SHOPCAM_IMAGE_BUILD_VERIFIED" not in build_log or b"SHOPCAM_GUEST_EXIT=0" not in build_log:
        raise ValueError("The guest did not report verified filesystems and a successful exit.")

    print("Compressing the verified working image.", flush=True)
    subprocess.run([sys.executable, "-B", str(work / "tools/compress-private-image.py"), str(raw),
                    str(runtime / "tools-2025/libzstd.dll"), str(compressed)], check=True)
    extractor = Path(args.extractor) if args.extractor else Path(r"C:\Program Files\7-Zip\7z.exe")
    if not extractor.is_file():
        extractor = shutil.which("7z")
    if not extractor and not shutil.which("zstd"):
        print("Compressed image is ready for independent expanded-image verification. 7-Zip or Zstandard is required.")
        return
    command = [sys.executable, "-B", str(work / "tools/verify_image.py"), str(compressed)]
    if extractor:
        command.append(str(extractor))
    command.extend(("--raw-image", str(raw)))
    with report.open("xb") as output:
        subprocess.run(command, stdout=output, check=True)
    print(f"Factory image verified. Report: {report}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reviewed", action="store_true", help="Completed-artifact review under 75 GiB is recorded")
    parser.add_argument("--extractor", help="Existing 7-Zip executable for expanded-image verification")
    try:
        run(parser.parse_args())
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"ShopCam factory build: {error}\n")
