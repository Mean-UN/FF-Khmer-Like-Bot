"""Persistent, cross-worker sliding-window request quota."""
import math
import sqlite3
import time


class JwtRateLimit:
    LIMIT = 250
    WINDOW = 60

    def __init__(self, path, limit=None, window=None, min_interval=0):
        self.path = path
        self.limit = self.LIMIT if limit is None else int(limit)
        self.window = self.WINDOW if window is None else int(window)
        self.min_interval = max(0.0, float(min_interval))

    def reserve(self):
        """Reserve an attempt; return zero if admitted, otherwise retry seconds."""
        db = sqlite3.connect(self.path, timeout=30)
        try:
            with db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("CREATE TABLE IF NOT EXISTS jwt_attempts (created REAL NOT NULL)")
                now = time.time()
                db.execute("DELETE FROM jwt_attempts WHERE created <= ?", (now - self.window,))
                count, oldest, latest = db.execute(
                    "SELECT COUNT(*), MIN(created), MAX(created) FROM jwt_attempts").fetchone()
                interval_wait = 0.0
                if latest is not None and self.min_interval:
                    interval_wait = max(0.0, latest + self.min_interval - now)
                if count >= self.limit:
                    window_wait = max(0.0, oldest + self.window - now)
                    return max(1, math.ceil(max(window_wait, interval_wait)))
                if interval_wait > 0:
                    return max(1, math.ceil(interval_wait)) if interval_wait >= 1 else interval_wait
                db.execute("INSERT INTO jwt_attempts VALUES (?)", (now,))
                return 0
        finally:
            db.close()

    def wait(self):
        """Wait for a reservation without holding a database lock."""
        while True:
            retry_after = self.reserve()
            if not retry_after:
                return
            time.sleep(min(retry_after, 1))
