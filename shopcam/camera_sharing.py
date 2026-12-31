"""Bounded delivery of the recorder's latest JPEGs."""
import threading
import time


class CameraSharing:
    # Waitress has six workers. Keep at least four available for short requests.
    VIEWERS = 2
    FRAME_LIMIT = 2 * 1024 * 1024
    BYTES_PER_SECOND = 4 * 1024 * 1024
    FRAME_INTERVAL = 0.25

    def __init__(self, enabled):
        self.lock = threading.Lock()
        self.closed = threading.Event()
        if not enabled:
            self.closed.set()
        self.viewers = 0
        self.remaining = self.BYTES_PER_SECOND
        self.updated = time.monotonic()

    @property
    def enabled(self):
        with self.lock:
            return not self.closed.is_set()

    def enable(self, enabled):
        with self.lock:
            if not enabled:
                self.closed.set()
            elif self.closed.is_set():
                self.closed = threading.Event()

    def acquire(self):
        with self.lock:
            if self.closed.is_set() or self.viewers >= self.VIEWERS:
                return None
            self.viewers += 1
            return self.closed

    def release(self):
        with self.lock:
            self.viewers -= 1

    def spend(self, closed, size):
        with self.lock:
            if closed.is_set():
                return False
            now = time.monotonic()
            self.remaining = min(self.BYTES_PER_SECOND,
                                 self.remaining + (now - self.updated) * self.BYTES_PER_SECOND)
            self.updated = now
            if size > self.remaining:
                return False
            self.remaining -= size
            return True

    def frames(self, camera, closed):
        last = None
        while not closed.is_set():
            frame, _ = camera.current()
            if frame is None or len(frame.jpeg) > self.FRAME_LIMIT:
                break
            if frame.sequence != last:
                header = (b"--shopcam\r\nContent-Type: image/jpeg\r\nContent-Length: "
                          + str(len(frame.jpeg)).encode("ascii") + b"\r\n\r\n")
                if self.spend(closed, len(header) + len(frame.jpeg) + 2):
                    last = frame.sequence
                    yield header + frame.jpeg + b"\r\n"
            closed.wait(self.FRAME_INTERVAL)