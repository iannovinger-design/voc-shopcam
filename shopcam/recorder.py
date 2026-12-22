from datetime import datetime, timezone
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


LOG = logging.getLogger(__name__)
FPS = 25
INTERVALS = (1, 3, 5, 10)
PLAYBACK_RATES = (15, 24, 25, 30)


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
                 *, hardware_h264=False):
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
        self.active = None
        self.capture_warning = None
        self.configuring_camera = False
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
            CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY CHECK(id = 1), value TEXT NOT NULL);
            CREATE UNIQUE INDEX IF NOT EXISTS one_active_take ON recordings (state) WHERE state = 'recording';
        """)
        with self.db:
            if not any(row["name"] == "fps" for row in self.db.execute("PRAGMA table_info(recordings)")):
                self.db.execute("ALTER TABLE recordings ADD COLUMN fps INTEGER NOT NULL DEFAULT 25")
        saved = self.db.execute("SELECT value FROM settings WHERE id=1").fetchone()
        self.settings = {"interval": 3, "fps": FPS, "reserve_mib": reserve_bytes // 1048576,
                         "cleanup_frames": False, "retention_days": 0}
        if saved:
            self.settings.update(json.loads(saved["value"]))
            self.reserve_bytes = self.settings["reserve_mib"] * 1048576
        self._restore()
        self.capture_thread = threading.Thread(target=self._capture_loop, name="capture", daemon=True)
        self.render_thread = threading.Thread(target=self._render_loop, name="render", daemon=True)

    def start(self):
        self.camera.start()
        self.capture_thread.start()
        self.render_thread.start()
        self.render_pending.set()

    def close(self):
        with self.lock:
            self.stopped.set()
            if self.active:
                self._end_capture("interrupted", "ShopCam shut down during this recording.")
        self.render_pending.set()
        self.capture_thread.join()
        self.render_thread.join()
        self.camera.close()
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
        rows = self.db.execute("SELECT id, state FROM recordings WHERE state IN ('recording', 'rendering')").fetchall()
        with self.db:
            for row in rows:
                if row["state"] == "recording":
                    directory = self.root / row["id"]
                    frames = sum(1 for path in directory.glob("frame-*.jpg") if re.fullmatch(r"frame-\d{6}\.jpg", path.name))
                    self.db.execute("""
                        UPDATE recordings SET state = 'interrupted', frames = ?, partial = 1,
                        detail = 'ShopCam restarted during this recording.' WHERE id = ?
                    """, (frames, row["id"]))
                else:
                    self.db.execute("UPDATE recordings SET state = 'queued' WHERE id = ?", (row["id"],))

    def _space(self):
        disk = shutil.disk_usage(self.root)
        return {"free": disk.free, "total": disk.total, "reserve": self.reserve_bytes, "low": disk.free <= self.reserve_bytes}

    def capture_snapshot(self, name, camera_pending):
        with self.snapshot_write:
            with self.lock:
                if self.configuring_camera or camera_pending():
                    raise OperationError("Wait for camera configuration to finish.")
                frame, error = self.camera.current()
                if frame is None:
                    raise OperationError(error or "The camera is unavailable.")
            space = self._space()
            if space["free"] - len(frame.jpeg) <= space["reserve"]:
                raise OperationError("Storage is too low to save a snapshot.")
            return self.snapshots.add(name, frame.jpeg)

    def snapshot(self):
        frame, camera_error = self.camera.current()
        disk = self._space()
        with self.lock:
            active, library = None, []
            for row in self.db.execute("SELECT * FROM recordings ORDER BY started_at DESC, id DESC"):
                take = dict(row)
                if take["state"] == "recording" and self.active:
                    take["elapsed"] = time.monotonic() - self.active["started"]
                    active = take
                else:
                    library.append(take)
            return {"camera": {"label": self.camera.label, "ready": frame is not None,
                               "error": camera_error},
                    "storage": disk, "active": active, "capture_warning": self.capture_warning,
                    "recordings": library, "fps": FPS, "settings": dict(self.settings),
                    "configuring_camera": self.configuring_camera}

    def start_capture(self, name, interval, fps=FPS):
        name = self._validate_name(name)
        if type(fps) is not int or fps not in PLAYBACK_RATES:
            raise OperationError("Choose one of the offered playback rates.")
        if type(interval) is not int or interval not in INTERVALS:
            raise OperationError("Choose one of the offered capture intervals.")
        with self.lock:
            return self._start_capture_locked(name, interval, fps)

    @staticmethod
    def _validate_name(name):
        if not isinstance(name, str) or len(name) > 100 or any(ord(char) < 32 for char in name):
            raise OperationError("Enter a recording name of up to 100 characters.")
        return name.strip()

    def _start_capture_locked(self, name, interval, fps):
        if self.active or self.configuring_camera:
            raise OperationError("Wait for the current recording or camera change to finish.")
        frame, error = self.camera.current()
        if frame is None:
            raise OperationError(error)
        if self._space()["low"]:
            raise OperationError("Storage is too low to start a recording.")
        started = datetime.now(timezone.utc)
        take_id = uuid4().hex
        (self.root / take_id).mkdir()
        with self.db:
            self.db.execute("INSERT INTO recordings (id, name, started_at, interval, fps, state) VALUES (?, ?, ?, ?, ?, 'recording')",
                            (take_id, name or "Workshop recording", started.isoformat(), interval, fps))
            self._save_settings({"interval": interval, "fps": fps})
        launch = time.monotonic()
        self.active = {"id": take_id, "started": launch, "due": launch, "sequence": None, "unavailable": None}
        self.capture_warning = None
        return take_id

    def _save_settings(self, updates):
        settings = self.settings | updates
        self.db.execute("INSERT INTO settings VALUES (1, ?) ON CONFLICT(id) DO UPDATE SET value=excluded.value",
                        (json.dumps(settings),))
        self.settings = settings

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
            if not self.active or self.active["id"] != take_id:
                raise OperationError("That recording is no longer active. Refresh its status.")
            if self._get(take_id)["frames"]:
                self._end_capture("queued", None)
                self.render_pending.set()
            else:
                self._end_capture("interrupted", "Stopped before the camera saved a frame.")

    def _end_capture(self, state, detail):
        partial = int(state == "interrupted")
        with self.db:
            self.db.execute("UPDATE recordings SET state = ?, detail = ?, elapsed = ?, partial = ? WHERE id = ?",
                            (state, detail, time.monotonic() - self.active["started"], partial, self.active["id"]))
        self.active = None
        self.capture_warning = None

    def _capture_loop(self):
        while not self.stopped.wait(0.05):
            with self.lock:
                if self.active:
                    self._capture_tick()

    def _capture_tick(self):
        now = time.monotonic()
        row = self._get(self.active["id"])
        frame, error = self.camera.current()
        if frame is None:
            if self.active["unavailable"] is None:
                self.active["unavailable"] = now
            self.capture_warning = error
            if now - self.active["unavailable"] >= self.camera_grace:
                self._end_capture("interrupted", "Camera feed was unavailable. Saved frames are available for recovery.")
            return
        self.active["unavailable"] = None
        self.capture_warning = None
        if now < self.active["due"] or frame.sequence == self.active["sequence"]:
            return
        if self._space()["low"]:
            self._end_capture("interrupted", "Recording stopped because storage reached its reserve.")
            return
        count = row["frames"] + 1
        target = self.root / row["id"] / f"frame-{count:06d}.jpg"
        temporary = target.with_suffix(".tmp")
        try:
            with temporary.open("wb") as stream:
                stream.write(frame.jpeg)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(target)
        except OSError:
            LOG.exception("Could not save frame in take %s", row["id"])
            self._end_capture("interrupted", "A frame could not be written. Check storage before retrying.")
            return
        with self.db:
            self.db.execute("UPDATE recordings SET frames = ?, elapsed = ? WHERE id = ?",
                            (count, now - self.active["started"], row["id"]))
        self.active["sequence"] = frame.sequence
        elapsed_intervals = int((now - self.active["due"]) // row["interval"])
        self.active["due"] += (elapsed_intervals + 1) * row["interval"]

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
