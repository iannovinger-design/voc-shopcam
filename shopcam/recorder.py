from datetime import datetime, timezone
from io import BytesIO
import logging
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import threading
import time
from uuid import uuid4

from .snapshots import Snapshots
from .camera import ustreamer_now


LOG = logging.getLogger(__name__)
FPS = 25
INTERVALS = (1, 3, 5, 10)
PLAYBACK_RATES = (15, 24, 25, 30)
CAPTURE_WINDOW = 0.25
CAPTURE_DEADLINE = 0.65


class OperationError(Exception):
    pass


class InstanceLock:
    """Give a single recorder ownership of each data directory across processes."""

    def __init__(self, path):
        self.file = path.open("a+b")
        if self.file.tell() == 0:
            self.file.write(b"\0")
            self.file.flush()
        self.file.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.file.close()
            raise OperationError("Another ShopCam process is using this data folder.") from exc

    def close(self):
        self.file.close()


class Recorder:
    def __init__(self, root, camera, ffmpeg, reserve_bytes=512 * 1024 * 1024, camera_grace=10,
                 *, hardware_h264=False, secondary=None, camera_labels=None):
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.owner = InstanceLock(self.root / ".recorder.lock")
        self.camera = camera
        self.ffmpeg = str(ffmpeg)
        self.hardware_h264 = hardware_h264
        self.reserve_bytes = reserve_bytes
        self.camera_grace = camera_grace
        self.lock = threading.RLock()
        self.stopped = threading.Event()
        self.render_pending = threading.Event()
        self.cameras = {"primary": camera}
        if secondary is not None:
            self.cameras["secondary"] = secondary
        self.camera_labels = camera_labels or {}
        self.active_cameras = {}
        self.warnings = {}
        self.linked = None
        self.configuring_camera = False
        self.configuring_secondary = False
        self.snapshots = Snapshots(self.root)
        self.snapshot_write = threading.Lock()
        self.db = sqlite3.connect(self.root / "recordings.sqlite3", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA journal_mode = WAL;
            CREATE TABLE IF NOT EXISTS recordings (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, started_at TEXT NOT NULL,
                interval INTEGER NOT NULL, state TEXT NOT NULL, frames INTEGER NOT NULL DEFAULT 0,
                elapsed REAL NOT NULL DEFAULT 0, partial INTEGER NOT NULL DEFAULT 0,
                detail TEXT, output_bytes INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS integration_access (
                id INTEGER PRIMARY KEY CHECK(id = 1), token_hash TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY CHECK(id = 1), value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS linked_slots (
                take_id TEXT NOT NULL, slot INTEGER NOT NULL, grab_offset REAL,
                PRIMARY KEY (take_id, slot)
            );
        """)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            integration_columns = {row["name"] for row in self.db.execute("PRAGMA table_info(integration_access)")}
            if "recording_control" not in integration_columns:
                self.db.execute("ALTER TABLE integration_access ADD COLUMN recording_control INTEGER NOT NULL DEFAULT 0")
            columns = {row["name"] for row in self.db.execute("PRAGMA table_info(recordings)")}
            additions = {"fps": "INTEGER NOT NULL DEFAULT 25", "camera_id": "TEXT NOT NULL DEFAULT 'primary'",
                         "camera_name": "TEXT", "session_id": "TEXT", "missing_slots": "INTEGER NOT NULL DEFAULT 0"}
            for name, definition in additions.items():
                if name not in columns:
                    self.db.execute(f"ALTER TABLE recordings ADD COLUMN {name} {definition}")
            self.db.execute("DROP INDEX IF EXISTS one_active_take")
            self.db.execute("CREATE UNIQUE INDEX IF NOT EXISTS one_active_take_per_camera ON recordings(camera_id) WHERE state='recording'")
        saved = self.db.execute("SELECT value FROM settings WHERE id=1").fetchone()
        self.settings = {"interval": 3, "fps": FPS, "reserve_mib": reserve_bytes // 1048576,
                         "cleanup_frames": False, "retention_days": 0}
        if saved:
            self.settings.update(json.loads(saved["value"]))
            self.reserve_bytes = self.settings["reserve_mib"] * 1048576
        self._restore()
        self.capture_thread = threading.Thread(target=self._capture_loop, name="capture", daemon=True)
        self.render_thread = threading.Thread(target=self._render_loop, name="render", daemon=True)

    @property
    def active(self):
        return self.active_cameras.get("primary") or next(iter(self.active_cameras.values()), None)

    def camera_name(self, camera_id):
        label = self.camera_labels.get(camera_id)
        return label() if label else self.cameras[camera_id].label

    def configuring(self, camera_id):
        return self.configuring_camera if camera_id == "primary" else self.configuring_secondary

    def start(self):
        for camera in self.cameras.values():
            camera.start()
        self.capture_thread.start()
        self.render_thread.start()
        self.render_pending.set()

    def close(self):
        with self.lock:
            if self.stopped.is_set():
                return
            self.stopped.set()
            self._finish_all("interrupted", "ShopCam shut down during this recording.")
        self.render_pending.set()
        self.capture_thread.join()
        self.render_thread.join()
        for camera in self.cameras.values():
            camera.close()
        self.db.close()
        self.owner.close()

    def _get(self, take_id):
        return self.db.execute("SELECT * FROM recordings WHERE id = ?", (take_id,)).fetchone()

    def _restore(self):
        trash = self.root / ".trash"
        if trash.is_dir():
            for folder in trash.iterdir():
                if re.fullmatch(r"[0-9a-f]{32}", folder.name):
                    if self._get(folder.name) is not None:
                        folder.replace(self.root / folder.name)
                    else:
                        shutil.rmtree(folder)
        rows = self.db.execute("SELECT * FROM recordings WHERE state IN ('recording', 'rendering')").fetchall()
        linked_counts = {}
        for row in rows:
            if row["state"] == "recording" and row["session_id"]:
                count = max((int(path.stem[6:]) for path in (self.root / row["id"]).glob("frame-*.jpg")
                             if re.fullmatch(r"frame-\d{6}\.jpg", path.name)), default=row["frames"])
                linked_counts[row["session_id"]] = max(count, linked_counts.get(row["session_id"], 0))
        with self.db:
            for row in rows:
                if row["state"] == "recording":
                    directory = self.root / row["id"]
                    frames = sum(1 for path in directory.glob("frame-*.jpg") if re.fullmatch(r"frame-\d{6}\.jpg", path.name))
                    missing = row["missing_slots"]
                    if row["session_id"]:
                        total = max(row["frames"], linked_counts[row["session_id"]])
                        placeholder = (directory / "missing.jpg").read_bytes() if total else None
                        for slot in range(1, total + 1):
                            target = directory / f"frame-{slot:06d}.jpg"
                            if slot > row["frames"] or not target.is_file():
                                self._write_frame(target, placeholder)
                                # A power loss can leave a frame without committed timing or vice versa.
                                self.db.execute("INSERT OR REPLACE INTO linked_slots VALUES (?, ?, NULL)", (row["id"], slot))
                        missing = self.db.execute("SELECT count(*) FROM linked_slots WHERE take_id=? AND grab_offset IS NULL",
                                                  (row["id"],)).fetchone()[0]
                        frames = total
                    self.db.execute("""
                        UPDATE recordings SET state = 'interrupted', frames = ?, missing_slots = ?, partial = 1,
                        detail = 'ShopCam restarted during this recording.' WHERE id = ?
                    """, (frames, missing, row["id"]))
                else:
                    self.db.execute("UPDATE recordings SET state = 'queued' WHERE id = ?", (row["id"],))

    def _space(self):
        disk = shutil.disk_usage(self.root)
        return {"free": disk.free, "total": disk.total, "reserve": self.reserve_bytes, "low": disk.free <= self.reserve_bytes}

    def capture_snapshot(self, name, camera_pending, camera_id="primary"):
        with self.snapshot_write:
            with self.lock:
                if self.configuring(camera_id) or camera_pending():
                    raise OperationError("Wait for camera configuration to finish.")
                frame, error = self.cameras[camera_id].current()
                if frame is None:
                    raise OperationError(error or "The camera is unavailable.")
            space = self._space()
            if space["free"] - len(frame.jpeg) <= space["reserve"]:
                raise OperationError("Storage is too low to save a snapshot.")
            return self.snapshots.add(name, frame.jpeg)

    def snapshot(self):
        disk = self._space()
        with self.lock:
            active, library = {}, []
            for row in self.db.execute("SELECT * FROM recordings ORDER BY started_at DESC, id DESC"):
                take = dict(row)
                lane = take["camera_id"]
                if take["state"] == "recording" and lane in self.active_cameras:
                    take["elapsed"] = time.monotonic() - self.active_cameras[lane]["started"]
                    active[lane] = take
                else:
                    library.append(take)
            cameras = {}
            for lane, feed in self.cameras.items():
                frame, error = feed.current()
                cameras[lane] = {"label": self.camera_name(lane), "ready": frame is not None, "error": error,
                                 "active": active.get(lane), "warning": self.warnings.get(lane),
                                 "configuring": self.configuring(lane)}
            return {"camera": cameras["primary"], "cameras": cameras,
                    "linked": self.linked["id"] if self.linked else None,
                    "storage": disk, "active": active.get("primary") or next(iter(active.values()), None),
                    "capture_warning": self.warnings.get("primary"),
                    "recordings": library, "fps": FPS, "settings": dict(self.settings),
                    "configuring_camera": self.configuring_camera or self.configuring_secondary}

    def start_capture(self, name, interval, fps=FPS, camera_id="primary"):
        name = self._validate_name(name)
        if type(fps) is not int or fps not in PLAYBACK_RATES:
            raise OperationError("Choose one of the offered playback rates.")
        if type(interval) is not int or interval not in INTERVALS:
            raise OperationError("Choose one of the offered capture intervals.")
        with self.lock:
            return self._begin_takes(name, interval, fps, (camera_id,))[0]

    @staticmethod
    def _validate_name(name):
        if not isinstance(name, str) or len(name) > 100 or any(ord(char) < 32 for char in name):
            raise OperationError("Enter a recording name of up to 100 characters.")
        return name.strip()

    def start_linked(self, name, interval, fps=FPS):
        name = self._validate_name(name)
        if type(interval) is not int or interval not in INTERVALS or type(fps) is not int or fps not in PLAYBACK_RATES:
            raise OperationError("Choose an offered capture interval and playback rate.")
        with self.lock:
            if len(self.cameras) != 2:
                raise OperationError("Configure two cameras before starting a linked recording.")
            return self._begin_takes(name, interval, fps, tuple(self.cameras))[1]

    def _begin_takes(self, name, interval, fps, lanes):
        frames = {}
        for lane in lanes:
            if lane not in self.cameras:
                raise OperationError("Choose an available camera.")
            if lane in self.active_cameras or self.configuring(lane):
                raise OperationError("Wait for the current recording or camera change to finish.")
            frame, error = self.cameras[lane].current()
            if frame is None:
                raise OperationError(f"{self.camera_name(lane)}: {error}")
            frames[lane] = frame
        if self._space()["low"]:
            raise OperationError("Storage is too low to start a recording.")
        started = datetime.now(timezone.utc)
        session = uuid4().hex if len(lanes) == 2 else None
        ids = {lane: uuid4().hex for lane in lanes}
        created = []
        placeholders = {}
        try:
            with self.db:
                for lane, take_id in ids.items():
                    folder = self.root / take_id
                    folder.mkdir()
                    created.append(folder)
                    if session:
                        placeholders[lane] = self._make_placeholder(folder, frames[lane])
                    self.db.execute("""INSERT INTO recordings
                        (id, name, started_at, interval, fps, state, camera_id, camera_name, session_id)
                        VALUES (?, ?, ?, ?, ?, 'recording', ?, ?, ?)""",
                                    (take_id, name or "Workshop recording", started.isoformat(), interval, fps,
                                     lane, self.camera_name(lane) if self.camera_labels else None, session))
                self._save_settings({"interval": interval, "fps": fps})
        except (OSError, sqlite3.Error) as exc:
            for folder in created:
                shutil.rmtree(folder, ignore_errors=True)
            raise OperationError("Could not initialize the recording. Check local storage.") from exc
        launch = time.monotonic()
        for lane, take_id in ids.items():
            self.active_cameras[lane] = {"id": take_id, "started": launch, "due": launch,
                                         "sequence": None, "unavailable": None}
            self.warnings.pop(lane, None)
        if session:
            self.linked = {"id": session, "origin": ustreamer_now(), "slot": 0, "interval": interval,
                           "placeholders": placeholders}
        return next(iter(ids.values())), session

    @staticmethod
    def _make_placeholder(folder, frame):
        from PIL import Image, ImageDraw

        with Image.open(BytesIO(frame.jpeg)) as image:
            placeholder = Image.new("RGB", image.size, "#25282b")
        ImageDraw.Draw(placeholder).text((24, 24), "Camera frame unavailable", fill="white")
        stream = BytesIO()
        placeholder.save(stream, "JPEG", quality=72)
        jpeg = stream.getvalue()
        Recorder._write_frame(folder / "missing.jpg", jpeg)
        return jpeg

    def _save_settings(self, updates):
        settings = self.settings | updates
        self.db.execute("INSERT INTO settings VALUES (1, ?) ON CONFLICT(id) DO UPDATE SET value=excluded.value",
                        (json.dumps(settings),))
        self.settings = settings

    def set_camera_sharing(self, enabled):
        with self.db:
            self._save_settings({"camera_sharing": enabled})

    def storage_settings(self, reserve_mib, cleanup_frames, retention_days):
        if (type(reserve_mib) is not int or not 128 <= reserve_mib <= 32768
                or type(cleanup_frames) is not bool or type(retention_days) is not int or not 0 <= retention_days <= 365):
            raise OperationError("Use a reserve of 128 to 32768 MiB and retention of 0 to 365 days.")
        with self.lock, self.db:
            self._save_settings({"reserve_mib": reserve_mib, "cleanup_frames": cleanup_frames,
                                 "retention_days": retention_days})
            self.reserve_bytes = reserve_mib * 1048576
            self.render_pending.set()

    def rename(self, take_id, name):
        title = self._validate_name(name)
        with self.lock, self.db:
            row = self._get(take_id)
            if not title or row is None or row["state"] == "recording":
                raise OperationError("Enter a name for an existing library recording.")
            if row["session_id"]:
                if self.linked and self.linked["id"] == row["session_id"]:
                    raise OperationError("Stop the linked recording before renaming it.")
                self.db.execute("UPDATE recordings SET name=? WHERE session_id=?", (title, row["session_id"]))
            else:
                self.db.execute("UPDATE recordings SET name=? WHERE id=?", (title, take_id))

    def delete(self, take_id):
        with self.lock:
            take = self._get(take_id)
            if take is None or take["state"] in ("recording", "rendering", "queued"):
                raise OperationError("This recording is in use or is no longer available.")
            if take["state"] in ("interrupted", "failed") and take["frames"]:
                raise OperationError("Recover this recording before deleting its only saved frames.")
            trash = self.root / ".trash"
            trash.mkdir(exist_ok=True)
            source, removed = self.root / take_id, trash / take_id
            if source.exists():
                try:
                    source.replace(removed)
                except OSError as error:
                    raise OperationError("Close playback or downloads of this recording, then retry deletion.") from error
            try:
                with self.db:
                    self.db.execute("DELETE FROM linked_slots WHERE take_id = ?", (take_id,))
                    self.db.execute("DELETE FROM recordings WHERE id = ?", (take_id,))
            except sqlite3.Error:
                if removed.exists():
                    removed.replace(source)
                raise
            if removed.exists():
                shutil.rmtree(removed, ignore_errors=True)

    def _verified_video(self, take):
        path = self.root / take["id"] / "recording.mp4"
        return path if path.is_file() and path.stat().st_size == take["output_bytes"] > 0 else None

    def _clear_sources(self, take):
        if take["state"] != "ready" or self._verified_video(take) is None:
            return 0
        count = 0
        for frame in (self.root / take["id"]).glob("frame-*.jpg"):
            if re.fullmatch(r"frame-\d{6}\.jpg", frame.name) and frame.is_file():
                frame.unlink()
                count += 1
        (self.root / take["id"] / "missing.jpg").unlink(missing_ok=True)
        return count

    def cleanup_sources(self):
        with self.lock:
            rows = self.db.execute("SELECT * FROM recordings WHERE state='ready'").fetchall()
            try:
                return sum(self._clear_sources(take) for take in rows)
            except OSError as error:
                raise OperationError("Source cleanup stopped because a file could not be removed. Check storage and retry.") from error

    def storage_usage(self):
        with self.lock:
            rows = self.db.execute("SELECT id,state FROM recordings").fetchall()
            usage = {**self._space(), "videos": 0, "sources": 0, "interrupted": 0, "active": 0}
            for row in rows:
                for path in (self.root / row["id"]).iterdir() if (self.root / row["id"]).is_dir() else ():
                    try:
                        size = path.stat().st_size
                    except FileNotFoundError:
                        continue
                    if not path.is_file():
                        continue
                    if row["state"] == "recording":
                        usage["active"] += size
                    elif row["state"] in ("failed", "interrupted"):
                        usage["interrupted"] += size
                    elif path.name == "recording.mp4" and row["state"] == "ready":
                        usage["videos"] += size
                    else:
                        usage["sources"] += size
        usage["snapshots"] = self.snapshots.usage()
        return usage

    def _apply_retention(self):
        with self.lock:
            days = self.settings["retention_days"]
            if days:
                rows = self.db.execute("SELECT * FROM recordings WHERE state='ready' AND partial=0 AND "
                                       "julianday(started_at) < julianday('now', ?)", (f"-{days} days",)).fetchall()
                for row in rows:
                    if self._verified_video(row):
                        try:
                            self.delete(row["id"])
                        except (OSError, OperationError):
                            LOG.warning("Could not remove expired recording %s", row["id"])

    def stop_capture(self, take_id):
        with self.lock:
            lane = next((lane for lane, take in self.active_cameras.items() if take["id"] == take_id), None)
            if lane is None:
                raise OperationError("That recording is no longer active. Refresh its status.")
            if self.linked:
                raise OperationError("Use Stop linked recording to end both perspectives.")
            if self._get(take_id)["frames"]:
                self._end_capture(lane, "queued", None)
                self.render_pending.set()
            else:
                self._end_capture(lane, "interrupted", "Stopped before the camera saved a frame.")

    def stop_linked(self, session_id):
        with self.lock:
            if self.linked is None or self.linked["id"] != session_id:
                raise OperationError("That linked recording is no longer active.")
            if self.linked["slot"]:
                self._finish_all("queued", None)
                self.render_pending.set()
            else:
                self._finish_all("interrupted", "Stopped before the first linked capture slot.")

    def _finish_all(self, state, detail):
        with self.db:
            for lane in tuple(self.active_cameras):
                self._update_finished(self.active_cameras[lane], state, detail)
        self.active_cameras.clear()
        self.warnings.clear()
        self.linked = None

    def _update_finished(self, take, state, detail):
        self.db.execute("UPDATE recordings SET state = ?, detail = ?, elapsed = ?, partial = ? WHERE id = ?",
                        (state, detail, time.monotonic() - take["started"], int(state == "interrupted"), take["id"]))

    def _end_capture(self, lane, state, detail):
        with self.db:
            self._update_finished(self.active_cameras[lane], state, detail)
        del self.active_cameras[lane]
        self.warnings.pop(lane, None)

    def timeline(self, session_id):
        with self.lock:
            takes = self.db.execute("SELECT id, camera_id, camera_name, started_at, name, interval, fps FROM recordings "
                                    "WHERE session_id=? ORDER BY camera_id", (session_id,)).fetchall()
            if not takes:
                return None
            return {"session_id": session_id, "tracks": [dict(take) | {
                "slots": [dict(slot) for slot in self.db.execute(
                    "SELECT slot, grab_offset FROM linked_slots WHERE take_id=? ORDER BY slot", (take["id"],))]
            } for take in takes]}

    def _capture_loop(self):
        while not self.stopped.wait(0.05):
            with self.lock:
                if self.linked:
                    self._capture_linked()
                else:
                    for lane in tuple(self.active_cameras):
                        self._capture_tick(lane)

    def _capture_tick(self, lane="primary"):
        now = time.monotonic()
        take = self.active_cameras[lane]
        row = self._get(take["id"])
        frame, error = self.cameras[lane].current()
        if frame is None:
            if take["unavailable"] is None:
                take["unavailable"] = now
            self.warnings[lane] = error
            if now - take["unavailable"] >= self.camera_grace:
                self._end_capture(lane, "interrupted", "Camera feed was unavailable. Saved frames are available for recovery.")
            return
        take["unavailable"] = None
        self.warnings.pop(lane, None)
        if now < take["due"] or frame.sequence == take["sequence"]:
            return
        if not self._will_fit(len(frame.jpeg)):
            self._end_capture(lane, "interrupted", "Recording stopped because storage reached its reserve.")
            return
        count = row["frames"] + 1
        target = self.root / row["id"] / f"frame-{count:06d}.jpg"
        try:
            self._write_frame(target, frame.jpeg)
        except OSError:
            LOG.exception("Could not save frame in take %s", row["id"])
            self._end_capture(lane, "interrupted", "A frame could not be written. Check storage before retrying.")
            return
        with self.db:
            self.db.execute("UPDATE recordings SET frames = ?, elapsed = ? WHERE id = ?",
                            (count, now - take["started"], row["id"]))
        take["sequence"] = frame.sequence
        elapsed_intervals = int((now - take["due"]) // row["interval"])
        take["due"] += (elapsed_intervals + 1) * row["interval"]

    def _will_fit(self, size):
        space = self._space()
        return space["free"] - size > space["reserve"]

    @staticmethod
    def _write_frame(target, jpeg):
        temporary = target.with_suffix(".tmp")
        try:
            with temporary.open("wb") as stream:
                stream.write(jpeg)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)

    def _capture_linked(self):
        session = self.linked
        target = session["origin"] + session["slot"] * session["interval"]
        deadline = target + CAPTURE_DEADLINE
        if ustreamer_now() < deadline:
            return
        frames = {lane: self.cameras[lane].frame_for_slot(target, CAPTURE_WINDOW, deadline)
                  for lane in self.active_cameras}
        images = {lane: frame.jpeg if frame else session["placeholders"][lane] for lane, frame in frames.items()}
        if not self._will_fit(sum(map(len, images.values()))):
            self._finish_all("interrupted", "Linked recording stopped because storage reached its reserve.")
            return
        slot = session["slot"] + 1
        written = []
        try:
            with self.db:
                for lane, take in self.active_cameras.items():
                    frame = frames[lane]
                    folder = self.root / take["id"]
                    path = folder / f"frame-{slot:06d}.jpg"
                    self._write_frame(path, images[lane])
                    written.append(path)
                    if frame is None:
                        self.warnings[lane] = "Missing frame marked in the linked recording."
                    else:
                        self.warnings.pop(lane, None)
                    offset = frame.captured - session["origin"] if frame else None
                    self.db.execute("INSERT INTO linked_slots VALUES (?, ?, ?)", (take["id"], slot, offset))
                    self.db.execute("UPDATE recordings SET frames=?, missing_slots=missing_slots+?, elapsed=? WHERE id=?",
                                    (slot, int(frame is None), time.monotonic() - take["started"], take["id"]))
        except (OSError, sqlite3.Error):
            LOG.exception("Could not commit linked slot %d", slot)
            for path in written:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    LOG.warning("Could not remove uncommitted linked frame %s", path.name)
            self._finish_all("interrupted", "A linked frame could not be written. Check local storage before retrying.")
            return
        session["slot"] = slot

    def retry(self, take_id):
        with self.lock, self.db:
            row = self._get(take_id)
            if row is None or row["state"] not in ("failed", "interrupted") or not row["frames"]:
                raise OperationError("This recording has no frames awaiting recovery.")
            if self._space()["low"]:
                raise OperationError("Free up storage before retrying the render.")
            self.db.execute("UPDATE recordings SET state = 'queued' WHERE id = ?", (take_id,))
            self.render_pending.set()

    def _render_loop(self):
        while not self.stopped.is_set():
            self.render_pending.wait(timeout=300)
            self.render_pending.clear()
            if not self.stopped.is_set():
                self._apply_retention()
            while not self.stopped.is_set():
                with self.lock, self.db:
                    take = self.db.execute("SELECT * FROM recordings WHERE state = 'queued' ORDER BY started_at LIMIT 1").fetchone()
                    if take is None:
                        break
                    self.db.execute("UPDATE recordings SET state = 'rendering' WHERE id = ?", (take["id"],))
                try:
                    size = self._render(take)
                except (OSError, OperationError, subprocess.SubprocessError) as exc:
                    LOG.warning("Render failed for %s: %s", take["id"], exc)
                    with self.lock, self.db:
                        detail = str(exc) if isinstance(exc, OperationError) else "MP4 rendering failed. Check FFmpeg and free storage, then retry."
                        self.db.execute("UPDATE recordings SET state = ?, detail = ? WHERE id = ?",
                                        ("queued" if self.stopped.is_set() else "failed", detail, take["id"]))
                else:
                    with self.lock, self.db:
                        self.db.execute("UPDATE recordings SET state = 'ready', output_bytes = ?, detail = ? WHERE id = ?",
                                        (size, "Recovered from saved frames." if take["partial"] else None, take["id"]))
                    if self.settings["cleanup_frames"]:
                        with self.lock:
                            ready = self._get(take["id"])
                            if ready is not None:
                                try:
                                    self._clear_sources(ready)
                                except OSError:
                                    LOG.warning("Could not remove source frames for %s", take["id"])

    def _ffmpeg(self, directory, args, timeout):
        process = subprocess.Popen([self.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", *args],
                                   cwd=directory, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        deadline = time.monotonic() + timeout
        try:
            while not self.stopped.is_set() and time.monotonic() < deadline:
                try:
                    output, diagnostic = process.communicate(timeout=0.5)
                except subprocess.TimeoutExpired:
                    continue
                if process.returncode:
                    raise subprocess.CalledProcessError(process.returncode, self.ffmpeg, output, diagnostic)
                return output
            raise OperationError("Rendering stopped or timed out. Captured frames are still available.")
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()

    def _render(self, take):
        if self._space()["low"]:
            raise OperationError("Storage is too low to render. Free up space and retry.")
        directory = self.root / take["id"]
        staged = directory / "recording.part.mp4"
        frames = take["frames"]
        decoder = []
        if self.hardware_h264:
            codec = "h264_v4l2m2m"
            decoder = ["-c:v", codec]
            video = [
                "-vf", "scale=w='min(iw,1920)':h='min(ih,1080)':"
                "force_original_aspect_ratio=decrease:force_divisible_by=2:out_range=limited,setsar=1",
                "-c:v", codec, "-b:v", "4M",
                "-bsf:v", "h264_metadata=video_full_range_flag=0",
            ]
        else:
            video = ["-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2", "-threads", "2", "-c:v", "libx264"]
        self._ffmpeg(directory, ["-y", "-framerate", str(take["fps"]), "-start_number", "1",
                                 "-i", "frame-%06d.jpg", "-frames:v", str(frames), "-an",
                                 "-filter_threads", "1", *video, "-pix_fmt", "yuv420p",
                                 "-movflags", "+faststart", staged.name], max(120, frames * 2))
        output = self._ffmpeg(directory, ["-xerror", *decoder, "-i", staged.name,
                                          "-progress", "pipe:1", "-f", "null", "-"],
                              max(60, frames))
        reported = re.findall(r"^frame=(\d+)$", output, re.MULTILINE)
        if not reported or int(reported[-1]) != frames:
            raise OperationError("The output did not contain every captured frame. Saved frames were kept.")
        final = directory / "recording.mp4"
        staged.replace(final)
        return final.stat().st_size

    def media(self, take_id):
        with self.lock:
            row = self._get(take_id)
            if row is not None and row["state"] == "ready":
                path = self.root / row["id"] / "recording.mp4"
                if path.is_file():
                    return path, row["name"]
        return None
