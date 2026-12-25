"""Stage factory image inputs from the same signed archive used for updates."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "appliance" / "admin"))
from releases import stage_package, validate_feed_url, verified_manifest


RENDERER_SHA256 = "b981c3bcf3250d352bcdb568ab028ef3dfe9140897d8d3d95a3a2a09b44fc7a4"
IMAGE_FILES = (
    "Caddyfile.local", "configure-discovery.py", "first-boot.sh", "gateway-sync.py",
    "install-image.sh", "shopcam-avahi.service.xml", "voc-shopcam-first-boot.service",
    "voc-shopcam-gateway-sync.service", "voc-shopcam-gateway-sync.timer",
)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def prepare(args):
    feed = validate_feed_url(args.feed_url)
    if not re.fullmatch(r"[a-f0-9]{64}", args.fingerprint):
        raise ValueError("Expected the approved SHA-256 fingerprint of the DER public key.")
    public_bytes = args.public_key.read_bytes()
    if not re.fullmatch(rb"-----BEGIN PUBLIC KEY-----\r?\n[A-Za-z0-9+/=\r\n]+-----END PUBLIC KEY-----\r?\n?", public_bytes):
        raise ValueError("Provide a standalone public key PEM file.")
    der = subprocess.run(
        ["openssl", "pkey", "-pubin", "-outform", "DER"], input=public_bytes,
        capture_output=True, check=True, timeout=5,
    ).stdout
    if hashlib.sha256(der).hexdigest() != args.fingerprint:
        raise ValueError("The public key does not match the approved fingerprint.")
    if digest(args.renderer) != RENDERER_SHA256:
        raise ValueError("The restricted Public Beta 1 renderer digest differs.")

    if args.output.exists():
        raise FileExistsError(f"Output already exists: {args.output}")
    with TemporaryDirectory(prefix="sc-input-", dir=args.output.resolve().parent) as scratch:
        scratch = Path(scratch)
        checked_key = scratch / "release-key.pem"
        checked_key.write_bytes(public_bytes)
        manifest = verified_manifest(args.signed_feed, checked_key, args.channel, scratch)
        package = stage_package(args.signed_feed, manifest, scratch)
        release = json.loads((package / "appliance/RELEASE.json").read_bytes())
        revision = hashlib.sha256()
        for item in sorted(package.rglob("*"), key=lambda path: path.relative_to(package).as_posix()):
            name = item.relative_to(package).as_posix()
            if item.is_dir():
                continue
            if name not in {"requirements.txt", "appliance/RELEASE.json"} and not name.startswith(
                ("appliance/", "shopcam/", "wheels/")
            ):
                raise ValueError(f"Unexpected distribution member: {name}")
            if name.startswith("appliance/bin/"):
                raise ValueError("The incremental archive must reuse the verified renderer.")
            if name != "appliance/RELEASE.json":
                revision.update(name.encode("utf-8") + b"\0" + bytes.fromhex(digest(item)))
        if release["build_revision"] != revision.hexdigest():
            raise ValueError("The package contents do not match the recorded build revision.")

        image = package / "image"
        trust = image / "release-trust"
        trust.mkdir(parents=True)
        for name in IMAGE_FILES:
            content = (ROOT / "image" / name).read_bytes().replace(b"\r\n", b"\n")
            (image / name).write_bytes(content)
        (trust / "public-key.pem").write_bytes(public_bytes.replace(b"\r\n", b"\n"))
        (trust / "public-key.sha256").write_text(args.fingerprint + "\n", encoding="ascii", newline="\n")
        (trust / "feed.url").write_text(feed + "\n", encoding="ascii", newline="\n")
        renderer = package / "appliance/bin/ffmpeg"
        renderer.parent.mkdir()
        shutil.copyfile(args.renderer, renderer)
        if digest(renderer) != RENDERER_SHA256:
            raise ValueError("The staged renderer digest differs.")
        shutil.copytree(package, args.output)

    return {
        **release,
        "archive_sha256": manifest["sha256"],
        "archive_bytes": manifest["size"],
        "renderer_sha256": RENDERER_SHA256,
        "public_key_sha256": args.fingerprint,
        "image_inputs": {name: digest(args.output / "image" / name) for name in IMAGE_FILES},
        "trust_inputs": {name: digest(args.output / "image/release-trust" / name)
                         for name in ("feed.url", "public-key.pem", "public-key.sha256")},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("signed_feed", type=Path)
    parser.add_argument("--channel", choices=("stable", "beta"), default="beta")
    parser.add_argument("--public-key", required=True, type=Path)
    parser.add_argument("--fingerprint", required=True)
    parser.add_argument("--feed-url", required=True)
    parser.add_argument("--renderer", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path, help="New payload directory")
    args = parser.parse_args()
    try:
        result = prepare(args)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"ShopCam factory inputs: {error}\n")
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
