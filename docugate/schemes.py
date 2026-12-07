"""Named batch numbering schemes designed by QA (Pro and above). A scheme is approved with an
e-signature, versioned, and the numbers it has issued are never renumbered."""
import datetime as dt

from . import db, features, numbering, security
from .security import require

KEYS = ("prefix", "site", "use_product_code", "year", "month", "sep", "pad", "reset")


def _clean(settings):
    d = {"prefix": "", "site": "", "use_product_code": True, "year": "YY", "month": False, "sep": "-",
         "pad": 4, "reset": "yearly"}
    d.update({k: v for k, v in settings.items() if k in KEYS})
    d["prefix"], d["site"] = d["prefix"].strip(), d["site"].strip()
    d["use_product_code"], d["month"] = bool(d["use_product_code"]), bool(d["month"])
    d["pad"] = int(d["pad"])
    return d


def _check(edition, settings):
    if not features.has(edition, "numbering_builder"):
        raise PermissionError("The numbering scheme builder is not part of this edition")
    d = _clean(settings)
    if d["site"] and not features.has(edition, "site_numbering"):
        raise PermissionError("Site-specific numbering is not part of this edition")
    numbering.validate_scheme(d)
    return d


def _insert(conn, user, name, version, d):
    return conn.execute(
        "INSERT INTO numbering_schemes(name,version,prefix,site,use_product_code,year,month,sep,pad,reset,created_by,created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (name, version, d["prefix"], d["site"], int(d["use_product_code"]), d["year"], int(d["month"]), d["sep"],
         d["pad"], d["reset"], user, db.now().strftime("%Y-%m-%d %H:%M:%S"))).lastrowid


def define_scheme(s, name, settings, edition="Base", password=""):
    require(s, "QA")
    name = name.strip()
    if not name or len(name) > 40:
        raise ValueError("A scheme name of up to 40 characters is required")
    d = _check(edition, settings)
    if s.conn.execute("SELECT 1 FROM numbering_schemes WHERE name=?", (name,)).fetchone():
        raise ValueError(f"A scheme called '{name}' already exists. Revise it instead")
    security.need_sign(s, edition, password)
    with db.tx(s.conn):
        sid = _insert(s.conn, s.username, name, 1, d)
        db.audit(s.conn, s.username, "DEFINE_SCHEME", name, f"v1 {d}")
        security.sign(s, edition, "Approved numbering scheme", f"scheme:{name}", "v1")
    return sid


def revise_scheme(s, name, settings, edition="Base", password=""):
    """A change makes a new version. The old version is retired; numbers already issued stay as they are
    and the running number carries on."""
    require(s, "QA")
    d = _check(edition, settings)
    cur = s.conn.execute("SELECT id, version FROM numbering_schemes WHERE name=? AND status='Active' "
                         "ORDER BY version DESC LIMIT 1", (name,)).fetchone()
    if cur is None:
        raise LookupError(f"No active scheme called '{name}'")
    security.need_sign(s, edition, password)
    with db.tx(s.conn):
        s.conn.execute("UPDATE numbering_schemes SET status='Retired' WHERE id=?", (cur["id"],))
        sid = _insert(s.conn, s.username, name, cur["version"] + 1, d)
        db.audit(s.conn, s.username, "REVISE_SCHEME", name, f"v{cur['version'] + 1} {d}")
        security.sign(s, edition, "Approved numbering scheme", f"scheme:{name}", f"v{cur['version'] + 1}")
    return sid


def list_schemes(conn, active_only=False):
    rows = conn.execute("SELECT * FROM numbering_schemes " + ("WHERE status='Active' " if active_only else "") +
                        "ORDER BY name, version").fetchall()
    out = []
    for r in rows:
        used = conn.execute("SELECT COUNT(*) FROM batches WHERE scheme_id=?", (r["id"],)).fetchone()[0]
        d = {k: r[k] for k in KEYS}
        d["use_product_code"], d["month"] = bool(d["use_product_code"]), bool(d["month"])
        out.append({"id": r["id"], "name": r["name"], "version": r["version"], "status": r["status"], "used": used,
                    "locked": used > 0, "settings": d, "example": preview(d)})
    return out


def preview(settings, code="MET", today=None, n=1):
    return numbering.format_batch(_clean(settings), code, today or db.now().date(), n)
