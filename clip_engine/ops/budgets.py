"""Buffer API call budget: per-day counter, rate-limit header parse, cache TTLs.

Buffer's measured limits: 600 requests / 24h and 150 / 15 min. The old sc-queue
polled channels+posts every 2 minutes and burned the day. Non-essential calls
(channel list, scheduled/sent mirror) are skipped when remaining < 60.
"""
import json
import time
from datetime import datetime, timezone

DAILY_LIMIT = 600
WINDOW_15M_LIMIT = 150
GITHUB_MODELS_DAILY = 120
DAILY_LIMITS = {"buffer": DAILY_LIMIT, "github_models": GITHUB_MODELS_DAILY}


class BudgetExceeded(Exception):
    """Local Buffer call budget would be exceeded."""
LOW_REMAINING = 60
CHANNELS_TTL_S = 6 * 3600
MIRROR_INTERVAL_S = 30 * 60

# last parsed rate-limit header values (in-process)
RATE = {"remaining": None, "retry_after": None, "limit": None}

_OVERRIDE_CON = None


def set_connection(con):
    """Tests inject a temp sqlite connection so send() never touches state.db."""
    global _OVERRIDE_CON
    _OVERRIDE_CON = con


def connection():
    if _OVERRIDE_CON is not None:
        return _OVERRIDE_CON
    from clip_engine import store as state
    return state.connect()


def ensure_schema(con):
    con.executescript("""
CREATE TABLE IF NOT EXISTS budgets (
  name TEXT NOT NULL,
  day TEXT NOT NULL,
  count INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (name, day)
);
CREATE TABLE IF NOT EXISTS kv (
  key TEXT PRIMARY KEY,
  value TEXT,
  updated_at REAL
);
CREATE TABLE IF NOT EXISTS budget_events (
  name TEXT NOT NULL,
  ts REAL NOT NULL
);
""")
    con.commit()


def day_key(now=None):
    now = time.time() if now is None else now
    return datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")


def _to_int(v):
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return int(v)
    s = str(v).strip()
    # "limit=600, remaining=42, reset=..." or a bare number
    if "remaining=" in s.lower():
        for part in s.replace(",", " ").split():
            if part.lower().startswith("remaining="):
                try:
                    return int(float(part.split("=", 1)[1]))
                except ValueError:
                    return None
    try:
        return int(float(s.split()[0]))
    except (ValueError, IndexError):
        return None


def parse_rate_headers(headers):
    """Parse Buffer `ratelimit` / `x-ratelimit-remaining` / `retry-after`.

    `headers` may be a dict, an email.message.Message, or http.client.HTTPMessage.
    """
    out = {"remaining": None, "retry_after": None, "limit": None}
    if headers is None:
        return out

    def get(*names):
        for n in names:
            v = None
            if hasattr(headers, "get"):
                try:
                    v = headers.get(n)
                except Exception:
                    v = None
                if v in (None, ""):
                    try:
                        v = headers.get(n.lower())
                    except Exception:
                        v = None
            if v in (None, "") and isinstance(headers, dict):
                lower = {str(k).lower(): val for k, val in headers.items()}
                v = lower.get(n.lower())
            if v not in (None, ""):
                return v
        return None

    remaining = _to_int(get("x-ratelimit-remaining", "ratelimit-remaining"))
    if remaining is None:
        remaining = _to_int(get("ratelimit"))
    out["remaining"] = remaining
    out["limit"] = _to_int(get("x-ratelimit-limit", "ratelimit-limit"))
    out["retry_after"] = _to_int(get("retry-after"))
    return out


def note_headers(headers):
    parsed = parse_rate_headers(headers)
    for k, v in parsed.items():
        if v is not None:
            RATE[k] = v
    return parsed


def remaining_low(threshold=LOW_REMAINING):
    r = RATE.get("remaining")
    return r is not None and r < threshold


def increment(con=None, name="buffer", n=1, now=None):
    con = con or connection()
    ensure_schema(con)
    now = time.time() if now is None else now
    day = day_key(now)
    con.execute(
        "INSERT INTO budgets (name, day, count) VALUES (?, ?, ?)"
        " ON CONFLICT(name, day) DO UPDATE SET count = count + ?",
        (name, day, n, n))
    for _ in range(n):
        con.execute("INSERT INTO budget_events (name, ts) VALUES (?, ?)",
                    (name, now))
    con.commit()
    return today_count(con, name, now)


def window_count(con=None, name="buffer", now=None, window=900):
    con = con or connection()
    ensure_schema(con)
    now = time.time() if now is None else now
    row = con.execute(
        "SELECT COUNT(*) FROM budget_events WHERE name=? AND ts > ?",
        (name, now - window)).fetchone()
    return int(row[0])


def daily_limit_for(name="buffer"):
    return DAILY_LIMITS.get(name, DAILY_LIMIT)


def prepare_send(con=None, name="buffer", now=None, sleeper=None):
    """Count, then refuse/wait BEFORE the HTTP request."""
    con = con or connection()
    ensure_schema(con)
    now = time.time() if now is None else now
    limit = daily_limit_for(name)
    if today_count(con, name, now) >= limit:
        raise BudgetExceeded(f"daily {limit}")
    if name != "buffer":
        return True
    if window_count(con, name, now) >= WINDOW_15M_LIMIT:
        row = con.execute(
            "SELECT MIN(ts) FROM budget_events WHERE name=? AND ts > ?",
            (name, now - 900)).fetchone()
        oldest = float(row[0] or now)
        wait = max(0.0, oldest + 900 - now)
        if sleeper and wait > 0:
            sleeper(wait)
            if window_count(con, name, now=now + wait) < WINDOW_15M_LIMIT:
                return True
        raise BudgetExceeded("15min 150")
    return True


def today_count(con=None, name="buffer", now=None):
    con = con or connection()
    ensure_schema(con)
    row = con.execute(
        "SELECT count FROM budgets WHERE name=? AND day=?",
        (name, day_key(now))).fetchone()
    if not row:
        return 0
    return int(row[0] if not hasattr(row, "keys") else row["count"])


def log_tick(con=None, name="buffer", now=None):
    con = con or connection()
    n = today_count(con, name, now)
    rem = RATE.get("remaining")
    rem_s = "n/a" if rem is None else str(rem)
    print(f"[budget] {name} calls today={n}/{daily_limit_for(name)} "
          f"hdr_remaining={rem_s}", flush=True)
    return n


def kv_get(con, key):
    ensure_schema(con)
    row = con.execute(
        "SELECT value, updated_at FROM kv WHERE key=?", (key,)).fetchone()
    if not row:
        return None
    value, updated_at = row[0], row[1]
    return {"value": value, "updated_at": updated_at}


def kv_set(con, key, value, now=None):
    ensure_schema(con)
    now = time.time() if now is None else now
    con.execute(
        "INSERT INTO kv (key, value, updated_at) VALUES (?, ?, ?)"
        " ON CONFLICT(key) DO UPDATE SET value=excluded.value,"
        " updated_at=excluded.updated_at",
        (key, value, now))
    con.commit()


def cache_get_json(con, key, ttl, now=None):
    """Return decoded JSON if the kv row is younger than ttl, else None."""
    now = time.time() if now is None else now
    row = kv_get(con, key)
    if not row or row["updated_at"] is None:
        return None
    if now - float(row["updated_at"]) > ttl:
        return None
    try:
        return json.loads(row["value"]) if row["value"] is not None else None
    except (TypeError, ValueError):
        return None


def cache_set_json(con, key, obj, now=None):
    kv_set(con, key, json.dumps(obj), now=now)
