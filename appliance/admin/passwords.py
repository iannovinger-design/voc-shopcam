"""One password policy for initial enrollment and later changes."""
import ctypes
from collections import deque
import hmac
import os
import threading
import time

_crypt_lock = threading.Lock()


def valid_password(password):
    if not isinstance(password, str) or len(password) < 8:
        raise ValueError("Use at least 8 characters. A longer passphrase is welcome.")
    if any(ord(char) < 32 or ord(char) == 127 for char in password):
        raise ValueError("Use ordinary text without tabs or line breaks.")
    if len(password.encode("utf-8")) > 72:
        raise ValueError("This password is too long to save. Shorten it and try again.")
    return password


def crypt(password, salt=None):
    library = ctypes.CDLL("libcrypt.so.1")
    function = library.crypt
    function.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    function.restype = ctypes.c_char_p
    with _crypt_lock:
        if salt is None:
            make_salt = library.crypt_gensalt
            make_salt.argtypes = [ctypes.c_char_p, ctypes.c_ulong, ctypes.c_char_p, ctypes.c_int]
            make_salt.restype = ctypes.c_char_p
            salt = make_salt(b"$2b$", 12, os.urandom(16), 16)
            if not salt:
                raise RuntimeError("Password hashing unavailable")
        result = function(password.encode("utf-8"), salt)
    if not result or not result.startswith((b"$2", b"$y$", b"$6$")):
        raise RuntimeError("Password hashing unavailable")
    return result


def verify(password, digest):
    if not isinstance(digest, str) or not digest.startswith(("$2", "$y$", "$6$")):
        return False
    limit = 72 if digest.startswith("$2") else 1024
    if not isinstance(password, str) or "\0" in password or not 0 < len(password.encode("utf-8")) <= limit:
        return False
    return hmac.compare_digest(crypt(password, digest.encode("ascii")), digest.encode("ascii"))


class Attempts:
    def __init__(self, *, limit=5, seconds=60, clock=time.monotonic):
        self.failures = deque()
        self.limit = limit
        self.seconds = seconds
        self.clock = clock

    def blocked(self):
        now = self.clock()
        while self.failures and self.failures[0] <= now - self.seconds:
            self.failures.popleft()
        return len(self.failures) >= self.limit

    def record(self, verified):
        if verified:
            self.failures.clear()
        else:
            self.failures.append(self.clock())
