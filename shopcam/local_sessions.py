"""Short-lived, transport-bound browser sessions for new appliances."""
import secrets
from threading import Lock
from time import monotonic


class Sessions:
    def __init__(self):
        self.entries = {}
        self.lock = Lock()

    def get(self, identifier, secure):
        with self.lock:
            entry = self.entries.get(identifier)
            if entry and entry["expires"] > monotonic() and entry["secure"] == secure:
                return entry

    def start(self, secure, authenticated=False, replace=None):
        now = monotonic()
        with self.lock:
            self.entries.pop(replace, None)
            self.entries = {key: value for key, value in self.entries.items() if value["expires"] > now}
            if len(self.entries) >= 512:
                # Let abandoned anonymous forms expire without evicting active operators.
                unused = next((key for key, value in self.entries.items() if not value["authenticated"]), None)
                if unused is None:
                    return None, None
                del self.entries[unused]
            identifier = secrets.token_urlsafe(32)
            entry = {"secure": secure, "authenticated": authenticated, "csrf": secrets.token_urlsafe(32),
                     "expires": now + (12 * 3600 if authenticated else 600)}
            self.entries[identifier] = entry
            return identifier, entry

    def remove(self, identifier):
        with self.lock:
            self.entries.pop(identifier, None)

    def revoke(self, http_only=False):
        with self.lock:
            self.entries = ({key: value for key, value in self.entries.items() if value["secure"]}
                            if http_only else {})
