"""Set numbers (0001/26) and company-defined batch numbers."""
import json
import re

from . import db

DEFAULT_SCHEME = {"prefix": "B", "use_product_code": True, "year": "YY", "month": False,
                  "sep": "-", "pad": 4, "reset": "yearly"}


def _bump(conn, name, period):
    r = conn.execute("SELECT period,value FROM counters WHERE name=?", (name,)).fetchone()
    n = r["value"] + 1 if r and r["period"] == period else 1
    conn.execute("INSERT INTO counters(name,period,value) VALUES(?,?,?) "
                 "ON CONFLICT(name) DO UPDATE SET period=excluded.period, value=excluded.value",
                 (name, period, n))
    return n


def next_set_no(conn, today):
    """Auto sequence per year, e.g. 0001/26. Call inside a transaction."""
    return f"{_bump(conn, 'set', str(today.year)):04d}/{today:%y}"


def next_training_no(conn, today):
    """Training copies of SOPs: T-0001/26, restarting each year."""
    return f"T-{_bump(conn, 'training', str(today.year)):04d}/{today:%y}"


def get_scheme(conn):
    r = conn.execute("SELECT value FROM settings WHERE key='batch_scheme'").fetchone()
    return json.loads(r["value"]) if r else dict(DEFAULT_SCHEME)


def set_scheme(conn, scheme, user):
    """QA defines the batch numbering scheme. Locked once any batch number exists."""
    if not re.fullmatch(r"[A-Za-z0-9]{0,6}", scheme["prefix"]):
        raise ValueError("Prefix: up to 6 letters or digits")
    if scheme["year"] not in ("YY", "YYYY", ""):
        raise ValueError("Year must be YY, YYYY or empty")
    if scheme["sep"] not in ("-", "/", ""):
        raise ValueError("Separator must be -, / or empty")
    if not 3 <= int(scheme["pad"]) <= 6:
        raise ValueError("Running number needs 3 to 6 digits")
    if scheme["reset"] not in ("yearly", "monthly", "per_product", "never"):
        raise ValueError("Reset must be yearly, monthly, per_product or never")
    # A scheme must be unable to repeat a number, so the reset period has to show in the number.
    if scheme["reset"] == "yearly" and not scheme["year"]:
        raise ValueError("A yearly reset needs the year in the batch number")
    if scheme["reset"] == "monthly" and not (scheme["year"] and scheme.get("month")):
        raise ValueError("A monthly reset needs the year and month in the batch number")
    if scheme["reset"] == "per_product" and not scheme["use_product_code"]:
        raise ValueError("A per-product reset needs the product code in the batch number")
    with db.tx(conn):
        if conn.execute("SELECT 1 FROM batches LIMIT 1").fetchone():
            raise ValueError("Scheme is locked because batch numbers already exist")
        conn.execute("INSERT INTO settings(key,value) VALUES('batch_scheme',?) "
                     "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(scheme),))
        db.audit(conn, user, "SET_BATCH_SCHEME", "batch_scheme", json.dumps(scheme))


def format_batch(scheme, code, today, n):
    parts = [scheme["prefix"]] if scheme["prefix"] else []
    if scheme["use_product_code"]:
        parts.append(code)
    if scheme["year"] == "YY":
        parts.append(f"{today:%y}")
    elif scheme["year"] == "YYYY":
        parts.append(str(today.year))
    if scheme.get("month"):
        parts.append(f"{today.month:02d}")
    parts.append(f"{n:0{int(scheme['pad'])}d}")
    return scheme["sep"].join(parts)


def reserve_batch(conn, product_code, today, product_id=None):
    """Generate the next batch number and put it in the register as Reserved."""
    scheme = get_scheme(conn)
    reset = scheme["reset"]
    name, period = "batch", str(today.year)
    if reset == "monthly":
        period = f"{today.year}{today.month:02d}"
    elif reset == "never":
        period = "all"
    elif reset == "per_product":
        name, period = f"batch:{product_code}", "all"
    batch_no = format_batch(scheme, product_code, today, _bump(conn, name, period))
    cur = conn.execute("INSERT INTO batches(batch_no,status,product_id) VALUES(?, 'Reserved', ?)",
                       (batch_no, product_id))
    return batch_no, cur.lastrowid


def void_batch(conn, batch_no, reason, user):
    """A voided number keeps its reason and is never reused. Call inside a transaction."""
    if not reason.strip():
        raise ValueError("A reason is required to void a batch number")
    r = conn.execute("SELECT status FROM batches WHERE batch_no=?", (batch_no,)).fetchone()
    if r is None or r["status"] != "Reserved":
        raise ValueError("Only a reserved batch number can be voided")
    conn.execute("UPDATE batches SET status='Voided', void_reason=? WHERE batch_no=?",
                 (reason.strip(), batch_no))
    db.audit(conn, user, "VOID_BATCH", batch_no, reason.strip())
