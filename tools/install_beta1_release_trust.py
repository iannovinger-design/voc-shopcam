"""Install owner-verified production release trust on ShopCam Public Beta 1."""

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory


CONFIG = Path("/etc/voc-shopcam")
CURRENT = Path("/opt/voc-shopcam/current")
FEED = b"https://raw.githubusercontent.com/iannovinger-design/voc-shopcam/signed-updates\n"
BASE_VERSION = "0.6.7"
BASE_REVISION = "727f3975ddf4b1c5907487f27cbc608e8f164b6ca09e851a24ed5dec3caa7a04"


def verify_key(key, fingerprint):
    if not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
        raise ValueError("Enter the 64-digit SHA-256 fingerprint supplied by Valley Oak Customs.")
    if len(key) > 4096 or not re.fullmatch(
        rb"-----BEGIN PUBLIC KEY-----\r?\n[A-Za-z0-9+/=\r\n]+-----END PUBLIC KEY-----\r?\n?", key
    ):
        raise ValueError("Select the ShopCam public verification key in PEM format.")
    result = subprocess.run(
        ["/usr/bin/openssl", "pkey", "-pubin", "-outform", "DER"], input=key,
        capture_output=True, check=True, timeout=5,
    )
    if hashlib.sha256(result.stdout).hexdigest() != fingerprint:
        raise ValueError("The key fingerprint differs from the independently supplied fingerprint.")
    return key.replace(b"\r\n", b"\n")


def install_trust(config, key):
    settings = {"release-key.pem": key, "release-feed.url": FEED}
    missing = {}
    for name, contents in settings.items():
        target = config / name
        if target.is_symlink():
            raise ValueError(f"Existing {name} must be reviewed before installing release trust.")
        if target.exists():
            if not target.is_file() or target.read_bytes() != contents:
                raise ValueError(f"Existing {name} differs. Keep the current trust and contact ShopCam support.")
        else:
            missing[name] = contents

    with TemporaryDirectory(prefix=".release-trust-", dir=config) as scratch:
        for name, contents in missing.items():
            stage = Path(scratch) / name
            stage.write_bytes(contents)
            stage.chmod(0o644)
            os.link(stage, config / name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("public_key", type=Path)
    parser.add_argument("fingerprint", help="SHA-256 of the DER key from the independent release announcement")
    args = parser.parse_args()
    try:
        if os.geteuid() != 0:
            raise ValueError("Run the verified helper with sudo on the Public Beta 1 appliance.")
        release = json.loads((CURRENT / "RELEASE.json").read_bytes())
        if release.get("version") != BASE_VERSION or release.get("build_revision") != BASE_REVISION:
            raise ValueError("This helper is for the original Public Beta 1 build.")
        key = verify_key(args.public_key.read_bytes(), args.fingerprint.strip().lower())
        with Path("/run/lock/voc-shopcam-release-trust.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            install_trust(CONFIG, key)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"ShopCam release trust: {error}\n")
    print("Verified public release trust is installed. Open System → Beta → Check for updates.")


if __name__ == "__main__":
    main()
