from dataclasses import dataclass
from collections import deque
from http.client import HTTPException, IncompleteRead
from io import BytesIO
import math
import re
import threading
import time
from urllib.parse import urlsplit
from urllib.error import URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener


def ustreamer_now():
    """Read the clock µStreamer uses for its Linux snapshot timestamps."""
    raw_clock = getattr(time, "CLOCK_MONOTONIC_RAW", None)
    return time.clock_gettime(raw_clock) if raw_clock is not None else time.monotonic()


@dataclass(frozen=True)
class Frame:
    jpeg: bytes
    sequence: int
    received: float
    captured: float | None = None
    available_raw: float | None = None


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class FrameReadError(ValueError):
    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


_SCAN_MARKER = re.compile(rb"\xff+(?:[\x00-\xfe]|$)")


def _jpeg_ends_at_marker(jpeg):
    """Walk segments and scans so an EOI inside a segment cannot end the image."""
    offset = 2
    seen_scan = False
    while offset < len(jpeg):
        if jpeg[offset] != 0xff:
            return False
        while offset < len(jpeg) and jpeg[offset] == 0xff:
            offset += 1
        if offset == len(jpeg):
            return False
        marker = jpeg[offset]
        offset += 1
        if marker == 0xd9:
            return seen_scan and offset == len(jpeg)
        if marker in (0, 1) or 0xd0 <= marker <= 0xd8:
            return False
        length = int.from_bytes(jpeg[offset:offset + 2], "big")
        if offset + 2 > len(jpeg) or length < 2 or offset + length > len(jpeg):
            return False
        offset += length
        if marker == 0xda:
            seen_scan = True
            match = next((match for match in _SCAN_MARKER.finditer(jpeg, offset)
                          if jpeg[match.end() - 1] not in (0, *range(0xd0, 0xd8))), None)
            if match is None:
                return False
            offset = match.start()
    return False


def _normalize_padded_jpeg(jpeg):
    candidate = jpeg.rstrip(b"\x00")
    if not (1 <= len(jpeg) - len(candidate) <= 7 and candidate.endswith(b"\xff\xd9")):
        raise FrameReadError("invalid_jpeg_end", "The camera frame is missing its final JPEG marker.")
    from PIL import Image

    try:
        if not _jpeg_ends_at_marker(candidate):
            raise ValueError("Invalid JPEG marker structure.")
        with Image.open(BytesIO(candidate), formats=["JPEG"]) as image:
            image.load()
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise FrameReadError("invalid_jpeg", "The padded camera frame is not a complete JPEG.") from exc
    return candidate


class UstreamerCamera:
    label = "USB camera"
    max_age = 2
    max_bytes = 8 * 1024 * 1024

    @staticmethod
    def capture_time(grab_timestamp):
        return grab_timestamp

    def __init__(self, url):
        parsed = urlsplit(url)
        if (parsed.scheme != "http" or parsed.hostname != "127.0.0.1"
                or parsed.username is not None or parsed.path != "/snapshot"
                or parsed.query or parsed.fragment):
            raise ValueError("Use the local µStreamer snapshot URL at http://127.0.0.1:<port>/snapshot.")
        self.url = url
        self.opener = build_opener(ProxyHandler({}), NoRedirect())
        self.timing = {}
        self.metadata = {}

    def read(self, *, timeout=1.5):
        self.timing = {}
        self.metadata = {"frame_size_limit": self.max_bytes}
        try:
            with self.opener.open(self.url, timeout=timeout) as response:
                if response.headers.get("X-UStreamer-Online", "").lower() != "true":
                    raise FrameReadError("camera_offline", "The camera is offline. Check its USB connection.")
                if response.headers.get_content_type() != "image/jpeg":
                    raise FrameReadError("not_jpeg", "The camera did not return a JPEG preview.")
                for field in ("width", "height"):
                    value = response.headers.get(f"X-UStreamer-{field}", "")
                    if value.isascii() and value.isdecimal() and len(value) <= 5 and int(value) > 0:
                        self.metadata[field] = int(value)
                try:
                    stamp = float(response.headers.get("X-UStreamer-Grab-Timestamp", "nan"))
                except ValueError:
                    stamp = math.nan
                if not math.isfinite(stamp) or stamp <= 0:
                    raise FrameReadError("invalid_timestamp", "The camera did not report a valid frame timestamp.")
                age = ustreamer_now() - stamp
                self.timing = {"grab_age": round(age, 3)}
                for label in ("Encode-End", "Expose-End", "Send"):
                    try:
                        timestamp = float(response.headers.get(f"X-UStreamer-{label}-Timestamp", "nan"))
                    except ValueError:
                        continue
                    if math.isfinite(timestamp) and timestamp > 0:
                        self.timing[label.lower().replace("-", "_")] = round(timestamp - stamp, 3)
                if not -1 <= age <= self.max_age:
                    raise FrameReadError("stale_timestamp", "The camera is responding but its preview is stale.")
                content_length = response.headers.get("Content-Length")
                jpeg = response.read(self.max_bytes + 1)
        except IncompleteRead as exc:
            self.metadata["payload_bytes"] = len(exc.partial)
            raise FrameReadError("incomplete_http", "The camera response ended before the frame was complete.") from exc
        except HTTPException as exc:
            raise FrameReadError("incomplete_http", "The camera service returned an incomplete HTTP response.") from exc
        except OSError as exc:
            cause = exc.reason if isinstance(exc, URLError) else exc
            if isinstance(cause, TimeoutError):
                raise FrameReadError("http_timeout", "The camera service timed out while sending a frame.") from exc
            raise FrameReadError("http_unavailable", "The camera service did not respond.") from exc
        self.metadata["payload_bytes"] = len(jpeg)
        if len(jpeg) > self.max_bytes:
            raise FrameReadError("oversized_payload", "The camera sent a frame larger than 8 MiB.")
        if content_length is not None and (
                not content_length.isascii() or not content_length.isdecimal() or len(content_length) > 12
                or int(content_length) != len(jpeg)):
            raise FrameReadError("incomplete_http", "The camera response ended before the frame was complete.")
        if not jpeg.startswith(b"\xff\xd8"):
            raise FrameReadError("invalid_jpeg_start", "The camera frame is missing its JPEG start marker.")
        if not jpeg.endswith(b"\xff\xd9"):
            jpeg = _normalize_padded_jpeg(jpeg)
        return stamp, jpeg


class SyntheticCamera:
    label = "Synthetic camera"

    def __init__(self):
        from PIL import Image, ImageDraw

        self.ImageDraw = ImageDraw
        self.frame_number = 0
        background = Image.new("RGB", (960, 540), "#151d25")
        draw = ImageDraw.Draw(background)
        draw.rounded_rectangle((64, 46, 896, 494), 18, fill="#26343c", outline="#405360", width=2)
        for x in range(96, 888, 15):
            draw.line((x, 76, x, 464), fill="#314451", width=1)
        for y in range(76, 470, 15):
            draw.line((96, y, 864, y), fill="#314451", width=1)
        draw.rounded_rectangle((223, 121, 737, 423), 8, fill="#8b6a47", outline="#c3a47a", width=3)
        for y in range(134, 421, 7):
            draw.line((235, y, 724, y - (y % 5)), fill="#947350", width=1)
        for x, y in ((252, 154), (708, 154), (252, 391), (708, 391)):
            draw.ellipse((x-7, y-7, x+7, y+7), fill="#4b412f", outline="#b09267")
        draw.rounded_rectangle((282, 192, 678, 352), 26, outline="#4c4538", width=2)
        draw.line((324, 272, 636, 272), fill="#c1a176", width=2)
        self.background = background

    def read(self):
        self.frame_number += 1
        image = self.background.copy()
        draw = self.ImageDraw.Draw(image)
        x = 321 + int(313 * (1 - abs((self.frame_number % 160) / 80 - 1)))
        draw.line((x, 84, x, 453), fill="#4e646c", width=3)
        draw.rounded_rectangle((x-18, 252, x+18, 291), 7, fill="#1c282d", outline="#98a7aa", width=2)
        draw.ellipse((x-5, 267, x+5, 277), fill="#efad64")
        draw.text((77, 506), f"SIMULATED WORK AREA   /   {self.frame_number:06d}", fill="#bec9ce")
        result = BytesIO()
        image.save(result, "JPEG", quality=84)
        return self.frame_number, result.getvalue()


class CameraFeed:
    def __init__(self, provider, fresh_seconds=2.5, orientation=None, *, buffered=False, enabled=None):
        self.label = provider.label
        self.provider = provider
        self.fresh_seconds = fresh_seconds
        self.orientation = orientation
        self.lock = threading.Lock()
        self.latest = None
        self.buffered = buffered
        self.enabled = enabled
        self.history = deque()
        self.history_bytes = 0
        self.error = "Connecting to camera…"
        self.revision = 0
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self._sample, name="camera-feed", daemon=True)

    def start(self):
        if hasattr(self.provider, "start"):
            self.provider.start()
        self.thread.start()

    def close(self):
        self.stopped.set()
        self.thread.join()
        if hasattr(self.provider, "close"):
            self.provider.close()

    def invalidate(self):
        with self.lock:
            self.revision += 1
            self.latest = None
            self.history.clear()
            self.history_bytes = 0
            self.error = "Waiting for a fresh camera frame…"

    def _sample(self):
        token = None
        sequence = 0
        while not self.stopped.is_set():
            if self.enabled is not None and not self.enabled():
                self.stopped.wait(0.5)
                continue
            buffering = self.buffered() if callable(self.buffered) else self.buffered
            started = time.monotonic()
            with self.lock:
                revision = self.revision
            try:
                new_token, jpeg = self.provider.read()
                timestamp = getattr(self.provider, "capture_time", None)
                captured = timestamp(new_token) if timestamp else ustreamer_now()
                orientation = self.orientation() if self.orientation else (0, False, False)
                new_token = new_token, orientation, revision
                if new_token != token and any(orientation):
                    jpeg = orient(jpeg, *orientation)
                with self.lock:
                    if revision != self.revision:
                        continue
                    if new_token != token:
                        sequence += 1
                        available = ustreamer_now()
                        capture = captured if buffering or timestamp else None
                        self.latest = Frame(jpeg, sequence, time.monotonic(), capture, available)
                        if buffering:
                            self.history.append(self.latest)
                            self.history_bytes += len(jpeg)
                            while self.history and (len(self.history) > 12 or self.history_bytes > 32 * 1024 * 1024
                                                    or available - self.history[0].available_raw > 1.5):
                                self.history_bytes -= len(self.history.popleft().jpeg)
                        token = new_token
                    self.error = None
            except (OSError, ValueError) as exc:
                with self.lock:
                    if revision == self.revision:
                        self.error = str(exc)
            self.stopped.wait(max(0, (0.125 if buffering else 0.2) - (time.monotonic() - started)))

    def frame_for_slot(self, target, capture_window, deadline):
        with self.lock:
            return min((frame for frame in self.history
                        if target <= frame.captured <= target + capture_window
                        and frame.available_raw <= deadline),
                       key=lambda frame: (frame.captured, frame.sequence), default=None)

    def current(self):
        with self.lock:
            if self.error:
                return None, self.error
            now = time.monotonic()
            if self.latest is None or now - self.latest.received > self.fresh_seconds:
                return None, "The preview is stale. Check the camera connection."
            if self.latest.captured is not None and ustreamer_now() - self.latest.captured > getattr(self.provider, "max_age", 2):
                return None, "The camera is responding but its preview is stale."
            return self.latest, None

    def frame_status(self):
        with self.lock:
            if self.latest is None:
                return {"last_frame_unix": None, "age_seconds": None}
            if self.latest.captured is None:
                age = time.monotonic() - self.latest.received
            else:
                age = ustreamer_now() - self.latest.captured
            # µStreamer rounds its clock to milliseconds, so very recent frames can round into the future.
            age = max(0, age)
            return {"last_frame_unix": round(time.time() - age, 3), "age_seconds": round(age, 3)}


def orient(jpeg, rotation, horizontal, vertical):
    from PIL import Image

    with Image.open(BytesIO(jpeg)) as source:
        image = source.rotate(-rotation, expand=True) if rotation else source
        if horizontal:
            image = image.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        if vertical:
            image = image.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
        result = BytesIO()
        image.save(result, "JPEG", quality=90)
        return result.getvalue()
