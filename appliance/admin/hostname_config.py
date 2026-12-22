"""Keep the Pi's Debian loopback hostname aligned with first-boot provisioning."""
import os
from pathlib import Path
import re
import stat
import sys
from tempfile import NamedTemporaryFile


def with_local_hostname(contents, previous, hostname):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,62}", hostname):
        raise ValueError("Invalid local hostname")
    lines = contents.splitlines(keepends=True)
    for index, line in enumerate(lines):
        entry, marker, comment = line.rstrip("\r\n").partition("#")
        fields = entry.split()
        if not fields or fields[0] != "127.0.1.1":
            continue
        # Raspberry Pi Imager can set a custom hostname before this service
        # runs. Retain custom aliases and remove the stock alias when renamed.
        aliases = [alias for alias in fields[1:] if alias.casefold() not in {
            previous.casefold(), hostname.casefold(), "raspberrypi",
        }]
        if fields[1:] == [hostname, *aliases]:
            return contents
        entry = "\t".join((fields[0], " ".join([hostname, *aliases])))
        lines[index] = entry + ("\t" + marker + comment if marker else "") + "\n"
        return "".join(lines)
    separator = "\n" if contents and not contents.endswith("\n") else ""
    return contents + separator + f"127.0.1.1\t{hostname}\n"


def update_hosts(path, previous, hostname):
    path = path.resolve(strict=True)
    contents = path.read_text(encoding="utf-8", errors="surrogateescape")
    updated = with_local_hostname(contents, previous, hostname)
    if updated == contents:
        return
    info = path.stat()
    with NamedTemporaryFile(dir=path.parent, delete=False) as pending:
        staged = Path(pending.name)
        try:
            os.fchown(pending.fileno(), info.st_uid, info.st_gid)
            os.fchmod(pending.fileno(), stat.S_IMODE(info.st_mode))
            pending.write(updated.encode("utf-8", errors="surrogateescape"))
            pending.flush()
            os.fsync(pending.fileno())
            os.replace(staged, path)
        finally:
            staged.unlink(missing_ok=True)


if __name__ == "__main__":
    _, hosts, previous, hostname = sys.argv
    update_hosts(Path(hosts), previous, hostname)
