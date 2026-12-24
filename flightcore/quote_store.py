"""Short-lived, best-effort SQLite cache of decoded one-way offers, never HTML."""

import json
import logging
import sqlite3
import time
from contextlib import closing, contextmanager

logger = logging.getLogger(__name__)
MAX_ROWS = 10000
PRUNE_INTERVAL = 60


def _key(value):
    return json.dumps(value, separators=(",", ":"))


class QuoteStore:
    """One connection per operation. An unreadable database is a cache miss."""

    def __init__(self, path, ttl):
        self.path = path
        self.ttl = ttl
        self.next_prune = 0

    @contextmanager
    def _open(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=0.25)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS legs_v1 "
                "(k TEXT PRIMARY KEY, saved REAL NOT NULL, body TEXT NOT NULL)"
            )
            yield db

    def load(self, keys):
        if not keys or not self.path.exists():
            return {}
        lookup = {_key(key): pair for pair, key in keys.items()}
        placeholders = ",".join("?" for _ in lookup)
        hits = {}
        try:
            with self._open() as db:
                now = time.time()
                rows = db.execute(
                    f"SELECT k, body FROM legs_v1 WHERE k IN ({placeholders}) "
                    "AND saved > ? AND saved <= ?",
                    (*lookup, now - self.ttl, now),
                )
                for key, body in rows:
                    try:
                        result = json.loads(body)
                        pair = lookup[key]
                        if self._valid(pair, result):
                            hits[pair] = result
                    except (ValueError, TypeError, KeyError, AttributeError, IndexError):
                        continue
        except (sqlite3.Error, OSError) as exc:
            logger.warning("Cannot read flight cache: %s", exc)
        return hits

    @staticmethod
    def _valid(pair, result):
        quotes = result["quotes"]
        return (
            isinstance(quotes, list)
            and result["empty"] is (not quotes)
            and result["unverified"] == 0
            and all(
                (q["segments"][0]["from_code"], q["segments"][-1]["to_code"]) == pair
                and q["price"] > 0
                and q["checked_at"]
                and q["currency"]
                for q in quotes
            )
        )

    def save(self, keys, found):
        now = time.time()
        # A rejected row may belong to any pair in this group.
        try:
            valid = all(self._valid(pair, result) for pair, result in found.items())
            with self._open() as db:
                if valid:
                    db.executemany(
                        "INSERT OR REPLACE INTO legs_v1 VALUES (?, ?, ?)",
                        [(_key(keys[p]), now, json.dumps(r)) for p, r in found.items()],
                    )
                else:
                    db.executemany(
                        "DELETE FROM legs_v1 WHERE k=?", [(_key(keys[p]),) for p in found]
                    )
                if now >= self.next_prune:
                    db.execute(
                        "DELETE FROM legs_v1 WHERE saved <= ? OR saved > ?", (now - self.ttl, now)
                    )
                    db.execute(
                        "DELETE FROM legs_v1 WHERE rowid IN "
                        "(SELECT rowid FROM legs_v1 ORDER BY saved DESC LIMIT -1 OFFSET ?)",
                        (MAX_ROWS,),
                    )
                    self.next_prune = now + PRUNE_INTERVAL
        except (
            sqlite3.Error,
            OSError,
            TypeError,
            ValueError,
            KeyError,
            AttributeError,
            IndexError,
        ) as exc:
            logger.warning("Cannot update flight cache: %s", exc)

    def clear(self):
        if self.path.exists():
            with self._open() as db:
                db.execute("DELETE FROM legs_v1")
