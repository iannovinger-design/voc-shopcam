"""Validate a stopped recorder's protected archive before switching software."""
import shutil
import sqlite3
import sys
import tarfile
from pathlib import Path
from tempfile import TemporaryDirectory

with tarfile.open(sys.argv[1]) as archive, TemporaryDirectory() as work:
    data = Path(work)
    names = {entry.name for entry in archive}
    required = {"etc/voc-shopcam/Caddyfile"}
    if "opt/voc-shopcam/local-install" in names:
        required.add("var/lib/voc-shopcam-admin/local-account.json")
    if "opt/voc-shopcam/local-install" not in names or "etc/voc-shopcam/ShopCam-Local-CA.cer" in names:
        required.update(("etc/voc-shopcam/ShopCam-Local-CA.cer",
                         "var/lib/voc-shopcam-proxy/caddy/pki/authorities/local/root.crt",
                         "var/lib/voc-shopcam-proxy/caddy/pki/authorities/local/root.key"))
    if not all(archive.getmember(item).size for item in required):
        raise SystemExit("Protected backup has missing or empty configuration.")
    for suffix in ("", "-shm", "-wal"):
        name = "recordings.sqlite3" + suffix
        if "var/lib/voc-shopcam/" + name in names:
            with archive.extractfile("var/lib/voc-shopcam/" + name) as source, (data / name).open("wb") as target:
                shutil.copyfileobj(source, target)
    with sqlite3.connect(f"file:{data}/recordings.sqlite3?mode=ro", uri=True) as database:
        if database.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise SystemExit("Backup library failed SQLite check.")
        for take, size in database.execute("SELECT id, output_bytes FROM recordings WHERE state='ready'"):
            entry = archive.getmember(f"var/lib/voc-shopcam/{take}/recording.mp4")
            if not entry.isfile() or not entry.size or entry.size != size:
                raise SystemExit("Backup contains an incomplete finished video.")
    snapshot_db = "var/lib/voc-shopcam/snapshots.sqlite3"
    if snapshot_db in names:
        for suffix in ("", "-journal"):
            if snapshot_db + suffix in names:
                with archive.extractfile(snapshot_db + suffix) as source, (data / ("snapshots.sqlite3" + suffix)).open("wb") as target:
                    shutil.copyfileobj(source, target)
        with sqlite3.connect(data / "snapshots.sqlite3") as database:
            if (database.execute("PRAGMA quick_check").fetchall() != [("ok",)]
                    or database.execute("""SELECT 1 FROM snapshots WHERE length(jpeg) < 4
                        OR substr(jpeg, 1, 2) != x'FFD8' OR substr(jpeg, -2) != x'FFD9' LIMIT 1""").fetchone()):
                raise SystemExit("Backup contains an incomplete snapshot library.")
