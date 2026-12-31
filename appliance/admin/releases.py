"""Verify releases from a local directory or an image-configured HTTPS feed."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
from urllib.parse import urlsplit

VERSION = re.compile(r"(0|[1-9][0-9]{0,7})\.(0|[1-9][0-9]{0,7})\.(0|[1-9][0-9]{0,7})")
MAX_PACKAGE = 256 * 1024 * 1024


def validate_feed_url(value):
    address = urlsplit(value)
    if (address.scheme != "https" or not address.hostname or address.username is not None
            or address.query or address.fragment or any(character.isspace() for character in value)):
        raise ValueError("Invalid ShopCam HTTPS release feed address.")
    return value.rstrip("/")


def fetch_file(base, target, size, timeout):
    result = subprocess.run(
        ["/usr/bin/curl", "--disable", "--silent", "--fail", "--proto", "=https",
         "--noproxy", "*", "--globoff", "--connect-timeout", "2", "--max-time", str(timeout),
         "--max-filesize", str(size), "--output", str(target), "--write-out", "%{http_code}",
         f"{base}/{target.name}"], capture_output=True, timeout=timeout + 1,
    )
    if result.returncode or result.stdout != b"200" or not 0 < target.stat().st_size <= size:
        raise OSError("The configured ShopCam release feed is unavailable.")


def release_manifest(local_source, configuration, channel, scratch):
    if channel not in ("stable", "beta"):
        raise ValueError("Unknown release channel.")
    settings = configuration / "release-feed.url"
    source = local_source
    remote = None
    if settings.is_file():
        remote = validate_feed_url(settings.read_text(encoding="ascii").strip())
        source = scratch / "download"
        source.mkdir()
        with ThreadPoolExecutor(max_workers=2) as pool:
            document = pool.submit(fetch_file, remote, source / f"{channel}.json", 16384, 3)
            signature = pool.submit(fetch_file, remote, source / f"{channel}.sig", 64, 3)
            document.result()
            signature.result()
    return verified_manifest(source, configuration / "release-key.pem", channel, scratch), source, remote


def version(value):
    if not isinstance(value, str) or not VERSION.fullmatch(value):
        raise ValueError("Invalid release version.")
    return tuple(map(int, value.split(".")))


def verified_manifest(source, key, channel, scratch):
    if channel not in ("stable", "beta", "development"):
        raise ValueError("Unknown release channel.")
    document = scratch / "manifest.json"
    signature = scratch / "manifest.sig"
    for original, destination, maximum in ((source / f"{channel}.json", document, 16384),
                                            (source / f"{channel}.sig", signature, 64)):
        with original.open("rb") as stream:
            data = stream.read(maximum + 1)
        if not data or len(data) > maximum:
            raise ValueError("Invalid release metadata size.")
        destination.write_bytes(data)
    result = subprocess.run(["openssl", "pkeyutl", "-verify", "-pubin", "-inkey", str(key), "-rawin",
                             "-sigfile", str(signature), "-in", str(document)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
    if result.returncode:
        raise ValueError("Release signature verification failed.")
    manifest = json.loads(document.read_bytes())
    if not isinstance(manifest, dict) or set(manifest) != {"version", "channel", "notes", "sha256", "size"}:
        raise ValueError("Invalid signed release metadata.")
    version(manifest["version"])
    if (manifest["channel"] != channel or not isinstance(manifest["notes"], str)
            or not isinstance(manifest["sha256"], str) or not re.fullmatch("[a-f0-9]{64}", manifest["sha256"])
            or type(manifest["size"]) is not int or not 0 < manifest["size"] <= MAX_PACKAGE):
        raise ValueError("Invalid signed release metadata.")
    return manifest


def stage_package(source, manifest, scratch):
    name = f"ShopCam-Appliance-{manifest['version']}.tar.gz"
    local = scratch / name
    checksum = hashlib.sha256()
    size = 0
    with (source / name).open("rb") as stream, local.open("xb") as output:
        while chunk := stream.read(1024 * 1024):
            size += len(chunk)
            if size > manifest["size"]:
                raise ValueError("Update package exceeds the signed size.")
            checksum.update(chunk)
            output.write(chunk)
    if size != manifest["size"] or checksum.hexdigest() != manifest["sha256"]:
        raise ValueError("Update package does not match the signed digest.")
    unpacked = scratch / "package"
    unpacked.mkdir()
    total, members = 0, 0
    with tarfile.open(local) as archive:
        for item in archive:
            members += 1
            total += item.size
            parts = Path(item.name).parts
            if (members > 20000 or total > 1024 * 1024 * 1024 or not parts or Path(item.name).is_absolute()
                    or ".." in parts or not (item.isfile() or item.isdir())):
                raise ValueError("Unsupported member in update archive.")
            target = unpacked.joinpath(*parts)
            if item.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(item) as source_stream, target.open("xb") as output:
                shutil.copyfileobj(source_stream, output)
    expected = (manifest["version"] + "\n").encode("ascii")
    if (unpacked / "appliance/VERSION").read_bytes() != expected:
        raise ValueError("Package version differs from signed release metadata.")
    metadata_path = unpacked / "appliance/RELEASE.json"
    if metadata_path.is_file():
        release = json.loads(metadata_path.read_bytes())
        if (not isinstance(release, dict) or release.get("version") != manifest["version"]
                or release.get("channel") != manifest["channel"]
                or not re.fullmatch("[a-f0-9]{64}", str(release.get("build_revision", "")))):
            raise ValueError("Package identity differs from signed release metadata.")
    if not (unpacked / "wheels").is_dir():
        raise ValueError("The offline update must include its wheel set.")
    return unpacked
