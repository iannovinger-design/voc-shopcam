"""Receive a browser upload across the unprivileged recorder boundary."""
from pathlib import Path
import os
import re
import stat
import struct
from zipfile import ZIP_STORED, ZipFile

from releases import MAX_PACKAGE, stage_package, verified_manifest, version

UPLOAD_ROOT = Path("/var/lib/voc-shopcam/update-uploads")
MAX_BUNDLE = MAX_PACKAGE + 32768
CHANNEL_KEYS = {"beta": "release-key.pem", "stable": "release-key.pem",
                "development": "development-key.pem"}


def _copy_bounded(source, target, limit):
    remaining = limit
    while data := source.read(min(1024 * 1024, remaining + 1)):
        remaining -= len(data)
        if remaining < 0:
            raise ValueError("Update upload is too large.")
        target.write(data)


def claim_upload(identifier, destination):
    import pwd

    if not isinstance(identifier, str) or not re.fullmatch(r"[0-9a-f]{32}", identifier):
        raise ValueError("Invalid upload identifier.")
    uid = pwd.getpwnam("vocshopcam").pw_uid
    directory = os.open(UPLOAD_ROOT, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if os.fstat(directory).st_uid != uid:
            raise ValueError("Unexpected update upload directory owner.")
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(identifier, flags, dir_fd=directory), "rb") as source:
            info = os.fstat(source.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != uid or info.st_nlink != 1
                    or not 0 < info.st_size <= MAX_BUNDLE):
                raise ValueError("Invalid staged upload.")
            os.unlink(identifier, dir_fd=directory)
            with destination.open("xb") as target:
                _copy_bounded(source, target, MAX_BUNDLE)
    finally:
        os.close(directory)


def unpack_verified(bundle, config, scratch, installed):
    # Restrict the outer ZIP index before the standard library reads it.
    with bundle.open("rb") as stream:
        stream.seek(-22, os.SEEK_END)
        signature, disk, start, entries, count, index_size, offset, comment = struct.unpack(
            "<4s4H2IH", stream.read(22))
        if (signature != b"PK\x05\x06" or (disk, start, entries, count, comment) != (0, 0, 3, 3, 0)
                or not 0 < index_size <= 4096 or offset + index_size != bundle.stat().st_size - 22):
            raise ValueError("Expected a signed ShopCam update bundle.")
    source = scratch / "upload"
    source.mkdir()
    with ZipFile(bundle) as archive:
        entries = archive.infolist()
        if len(entries) != 3 or any(entry.compress_type != ZIP_STORED or entry.flag_bits & 1 for entry in entries):
            raise ValueError("Unsupported update bundle.")
        names = {entry.filename for entry in entries}
        channels = [channel for channel in CHANNEL_KEYS if {f"{channel}.json", f"{channel}.sig"} <= names]
        if len(channels) != 1:
            raise ValueError("The signed manifest and signature are required.")
        channel = channels[0]
        key = config / CHANNEL_KEYS[channel]
        if not key.is_file():
            raise ValueError("This appliance does not trust that update channel.")
        for name, maximum in ((f"{channel}.json", 16384), (f"{channel}.sig", 64)):
            with archive.open(name) as incoming, (source / name).open("xb") as target:
                _copy_bounded(incoming, target, maximum)
        manifest = verified_manifest(source, key, channel, scratch)
        if version(manifest["version"]) <= version(installed):
            raise ValueError("The upload must be newer than the installed version.")
        name = f"ShopCam-Appliance-{manifest['version']}.tar.gz"
        if names != {f"{channel}.json", f"{channel}.sig", name} or archive.getinfo(name).file_size != manifest["size"]:
            raise ValueError("Bundle archive differs from the signed manifest.")
        with archive.open(name) as incoming, (source / name).open("xb") as target:
            _copy_bounded(incoming, target, manifest["size"])
    return stage_package(source, manifest, scratch)
