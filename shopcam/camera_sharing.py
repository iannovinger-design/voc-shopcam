"""Bounded delivery of the recorder's latest JPEGs."""
import threading
import time

from waitress.channel import ClientDisconnected, HTTPChannel
from waitress.server import create_server


class CameraStreamChannel(HTTPChannel):
    """Bound Waitress backpressure for the two long-lived camera routes."""

    STREAM_PATHS = ("/camera/primary/stream.mjpg", "/camera/secondary/stream.mjpg")
    WRITE_STALL_SECONDS = 10

    def _flush_outbufs_below_high_watermark(self):
        if not self.requests or self.requests[0].path not in self.STREAM_PATHS:
            return super()._flush_outbufs_below_high_watermark()

        with self.outbuf_lock:
            pending = self.total_outbufs_len
            deadline = time.monotonic() + self.WRITE_STALL_SECONDS
            while self.connected and self.total_outbufs_len > self.adj.outbuf_high_watermark:
                _, failed = self._flush_exception(self._flush_some, do_close=False)
                if failed:
                    self.server.pull_trigger()
                    raise ClientDisconnected
                if self.total_outbufs_len <= self.adj.outbuf_high_watermark:
                    return
                if self.total_outbufs_len < pending:
                    pending = self.total_outbufs_len
                    deadline = time.monotonic() + self.WRITE_STALL_SECONDS
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self.will_close = True
                    self.server.pull_trigger()
                    raise ClientDisconnected
                self.server.pull_trigger()
                self.outbuf_lock.wait(remaining)


def create_camera_server(app, **settings):
    server = create_server(app, **settings)
    server.channel_class = CameraStreamChannel
    return server


class ViewerLimitReached(Exception):
    pass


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
            if self.closed.is_set():
                return None
            if self.viewers >= self.VIEWERS:
                raise ViewerLimitReached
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