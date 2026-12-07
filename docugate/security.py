"""Users, passwords, login lockout and role checks."""
import hashlib
import hmac
import os
import re
from dataclasses import dataclass

from . import db, features

ROLES = ("Admin", "QA", "QC", "Manufacturing")
MAX_FAILED = 5


@dataclass
class Session:
    conn: object
    username: str
    full_name: str
    role: str


def require(s, *roles):
    if s.role not in roles:
        raise PermissionError(f"{s.role} cannot do this. Needs: {', '.join(roles)}")


def _hash(password, salt_hex):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt_hex), 200_000).hex()


def check_policy(password):
    if len(password) < 8 or not re.search(r"\d", password):
        raise ValueError("Password needs at least 8 characters and one digit")


def add_user(conn, username, full_name, role, password, actor="system"):
    if role not in ROLES:
        raise ValueError(f"Role must be one of {ROLES}")
    check_policy(password)
    salt = os.urandom(16).hex()
    with db.tx(conn):
        conn.execute("INSERT INTO users(username,full_name,role,pw_hash,salt) VALUES(?,?,?,?,?)",
                     (username, full_name, role, _hash(password, salt), salt))
        db.audit(conn, actor, "ADD_USER", username, role)


def login(conn, username, password):
    u = conn.execute("SELECT * FROM users WHERE username=? AND active=1", (username,)).fetchone()
    if u is None:
        raise PermissionError("Invalid user ID or password")
    if u["locked"]:
        raise PermissionError("Account locked. Contact Admin")
    if hmac.compare_digest(_hash(password, u["salt"]), u["pw_hash"]):
        with db.tx(conn):
            conn.execute("UPDATE users SET failed=0 WHERE id=?", (u["id"],))
            db.audit(conn, username, "LOGIN", username)
        return Session(conn, username, u["full_name"], u["role"])
    failed = u["failed"] + 1
    with db.tx(conn):
        conn.execute("UPDATE users SET failed=?, locked=? WHERE id=?",
                     (failed, 1 if failed >= MAX_FAILED else 0, u["id"]))
        db.audit(conn, username, "LOGIN_FAILED", username, f"attempt {failed}")
        if failed >= MAX_FAILED:
            db.audit(conn, username, "ACCOUNT_LOCKED", username)
    raise PermissionError("Invalid user ID or password")


def unlock(s, username):
    require(s, "Admin")
    with db.tx(s.conn):
        s.conn.execute("UPDATE users SET locked=0, failed=0 WHERE username=?", (username,))
        db.audit(s.conn, s.username, "UNLOCK_USER", username)


def verify_user(conn, username, password):
    """Check a password for any active user. Wrong attempts count towards the lockout."""
    u = conn.execute("SELECT * FROM users WHERE username=? AND active=1", (username,)).fetchone()
    if u is None:
        raise PermissionError("Signature rejected: unknown user")
    if u["locked"]:
        raise PermissionError("Account locked. Contact Admin")
    if password and hmac.compare_digest(_hash(password, u["salt"]), u["pw_hash"]):
        return u
    failed = u["failed"] + 1
    with db.tx(conn):
        conn.execute("UPDATE users SET failed=?, locked=? WHERE id=?", (failed, 1 if failed >= MAX_FAILED else 0, u["id"]))
        db.audit(conn, username, "ESIGN_FAILED", username, f"attempt {failed}")
        if failed >= MAX_FAILED:
            db.audit(conn, username, "ACCOUNT_LOCKED", username)
    raise PermissionError("Signature rejected: wrong password")


def check_password(s, password):
    """Re-authentication at the moment of signing (21 CFR Part 11)."""
    return verify_user(s.conn, s.username, password)


def record_signature(conn, s, meaning, entity, detail=""):
    """Store the signature manifestation: who, when, meaning. Call inside a transaction."""
    ts = db.now().strftime("%Y-%m-%d %H:%M:%S")
    conn.execute("INSERT INTO signatures(ts,username,full_name,meaning,entity,detail) VALUES(?,?,?,?,?,?)",
                 (ts, s.username, s.full_name or s.username, meaning, entity, detail))
    db.audit(conn, s.username, "ESIGN", entity, f"{meaning}. {detail}".strip())


def signature_text(row):
    return f"Electronically signed by {row['full_name']} ({row['username']}) on {row['ts']}. Meaning: {row['meaning']}"


def need_sign(s, edition, password):
    """Pro and above: check the password before anything is written."""
    if features.has(edition, "esign"):
        check_password(s, password)


def sign(s, edition, meaning, entity, detail=""):
    if features.has(edition, "esign"):
        record_signature(s.conn, s, meaning, entity, detail)
