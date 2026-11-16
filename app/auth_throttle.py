"""Database-backed authentication attempt limits shared by application workers."""
import hashlib
import time

LIMIT = 20
WINDOW = 300


def reserve(con, client, now=None):
    """Count every attempt before password verification, including concurrent requests."""
    now = int(time.time() if now is None else now)
    key = hashlib.sha256(str(client or "unknown").encode()).hexdigest()
    con.execute("CREATE TABLE IF NOT EXISTS login_attempts (client_hash TEXT NOT NULL, attempted_at INTEGER NOT NULL)")
    con.execute("CREATE INDEX IF NOT EXISTS login_attempts_window ON login_attempts(client_hash, attempted_at)")
    con.execute("DELETE FROM login_attempts WHERE attempted_at <= ?", (now - WINDOW,))
    count = con.execute("SELECT count(*) FROM login_attempts WHERE client_hash=?", (key,)).fetchone()[0]
    if count >= LIMIT:
        return False
    con.execute("INSERT INTO login_attempts VALUES (?, ?)", (key, now))
    return True
