"""Users, passwords, login lockout and role checks."""
import hashlib
import hmac
import os
import re
from dataclasses import dataclass

from . import db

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
