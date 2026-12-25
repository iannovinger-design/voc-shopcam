"""Prepare the read-only input drive for ShopCam's existing ARM64 image builder."""

import argparse
import hashlib
import io
import json
from pathlib import Path
import tarfile


ROOT = Path(__file__).resolve().parents[1]


FACTORY_VERSION = "0.6.7"
FACTORY_REVISION = "727f3975ddf4b1c5907487f27cbc608e8f164b6ca09e851a24ed5dec3caa7a04"
GUEST_RECIPE = "rebuild-virtual-arm64.sh"
GUEST_TESTS = ("test_passwords.py", "test_network.py", "pi_nm_keyfile.py", "pi_local_install.py",
               "gateway_fixture.py")


def adapt_recipe(recipe):
    replacements = (
        ("/opt/voc-shopcam/releases/0.6.[01234]", f"/opt/voc-shopcam/releases/{FACTORY_VERSION}"),
        ('test "$(cat "$root/$installed/VERSION")" = "${installed##*/}"\n'
         'test -f "$root/opt/voc-shopcam/first-setup-required"',
         'test "$(cat "$root/$installed/VERSION")" = "${installed##*/}"\n'
         f"grep -Fq '{FACTORY_REVISION}' \"$root/$installed/RELEASE.json\"\n"
         "test -f \"$root/opt/voc-shopcam/first-setup-required\"\n"
         "test ! -e \"$root/opt/voc-shopcam/previous\"\n"
         "test ! -e \"$root/etc/voc-shopcam/release-key.pem\"\n"
         "test ! -e \"$root/etc/voc-shopcam/release-feed.url\""),
        ('cp -a image/. "$payload/image/"',
         'cp -a image/. "$payload/image/"\n'
         'install -D -m 0755 ffmpeg "$payload/appliance/bin/ffmpeg"'),
        ('for path in dev/shopcam-boot dev proc boot/firmware .;',
         'for path in tmp/shopcam-factory-codec dev/shopcam-boot dev proc boot/firmware .;'),
        ('mkdir -p "$payload/tests"\ncp -a tests/. "$payload/tests/"',
         'test ! -e "$root/usr/bin/ffmpeg"\n'
         'mkdir -p "$root/tmp/shopcam-factory-codec"\n'
         'mount -t tmpfs -o nosuid,nodev tmpfs "$root/tmp/shopcam-factory-codec"\n'
         'tar -xzf test-codec.tar.gz -C "$root/tmp/shopcam-factory-codec"\n'
         'mkdir -p "$payload/tests"\ncp -a tests/. "$payload/tests/"'),
        ('export PYTHONDONTWRITEBYTECODE=1',
         'export PYTHONDONTWRITEBYTECODE=1\n'
         '    export SHOPCAM_TEST_FFMPEG=/tmp/shopcam-factory-codec/codec/ffmpeg'),
        ('rm -r -- "$payload"',
         'umount "$root/tmp/shopcam-factory-codec"\n'
         'rmdir "$root/tmp/shopcam-factory-codec"\n'
         'test ! -e "$root/usr/bin/ffmpeg"\n'
         'rm -r -- "$payload"'),
    )
    for old, new in replacements:
        if recipe.count(old) != 1:
            raise ValueError("The pinned factory recipe differs from the expected input.")
        recipe = recipe.replace(old, new)
    return recipe


def add_bytes(tar, name, data, mode=0o644):
    entry = tarfile.TarInfo(name)
    entry.mode = mode
    entry.size = len(data)
    tar.addfile(entry, io.BytesIO(data))


def pack(args):
    receipt = json.loads(args.receipt.read_bytes())
    release = json.loads((args.payload / "appliance/RELEASE.json").read_bytes())
    if any(receipt[field] != release[field] for field in ("version", "channel", "build_revision")):
        raise ValueError("Factory payload and receipt identify different releases.")
    archive = args.archive.read_bytes()
    if (args.archive.name != f'ShopCam-Appliance-{release["version"]}.tar.gz'
            or len(archive) != receipt["archive_bytes"]
            or hashlib.sha256(archive).hexdigest() != receipt["archive_sha256"]):
        raise ValueError("The update archive differs from the factory input receipt.")
    components = {}
    for name, expected in receipt["image_inputs"].items():
        if Path(name).name != name:
            raise ValueError("Unexpected factory input filename.")
        component = (args.payload / "image" / name).read_bytes()
        if hashlib.sha256(component).hexdigest() != expected:
            raise ValueError(f"Factory input differs from receipt: {name}")
        components[f"image/{name}"] = component
    for name in ("feed.url", "public-key.pem", "public-key.sha256"):
        path = f"image/release-trust/{name}"
        component = (args.payload / path).read_bytes()
        if hashlib.sha256(component).hexdigest() != receipt["trust_inputs"][name]:
            raise ValueError(f"Factory input differs from receipt: {name}")
        components[path] = component
    renderer = (args.payload / "appliance/bin/ffmpeg").read_bytes()
    if hashlib.sha256(renderer).hexdigest() != receipt["renderer_sha256"]:
        raise ValueError("The staged renderer differs from the receipt.")
    recipe = adapt_recipe(args.recipe.read_text(encoding="utf-8")).encode("utf-8")
    tests = {name: (args.tests / name).read_text(encoding="utf-8").encode("utf-8")
             for name in GUEST_TESTS if name != "pi_local_install.py"}
    tests["pi_local_install.py"] = (ROOT / "tests/factory/pi_local_install.py").read_bytes()
    test_codec = args.test_codec.read_bytes()
    if hashlib.sha256(test_codec).hexdigest() != args.test_codec_sha256:
        raise ValueError("The isolated test renderer bundle differs from its verified checksum.")

    with tarfile.open(args.output, "x") as tar:
        add_bytes(tar, GUEST_RECIPE, recipe, 0o755)
        add_bytes(tar, args.archive.name, archive)
        add_bytes(tar, args.archive.name + ".sha256", f'{receipt["archive_sha256"]}  {args.archive.name}\n'.encode("ascii"))
        add_bytes(tar, "ffmpeg", renderer, 0o755)
        add_bytes(tar, "test-codec.tar.gz", test_codec)
        for name, content in sorted(components.items()):
            add_bytes(tar, name, content)
        for name, content in sorted(tests.items()):
            add_bytes(tar, f"tests/{name}", content)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("payload", "receipt", "archive", "recipe", "tests", "output"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--test-codec", type=Path, required=True)
    parser.add_argument("--test-codec-sha256", required=True)
    try:
        pack(parser.parse_args())
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"ShopCam factory overlay: {error}\n")


if __name__ == "__main__":
    main()
