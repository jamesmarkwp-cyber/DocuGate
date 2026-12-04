"""Per-system licence: signed token bound to the machine ID, valid 2 years, offline."""
import base64
import hashlib
import json
import platform
import uuid
from datetime import date

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

PUBLIC_KEY_B64 = ""  # vendor public key, filled in at release (see tools/make_license.py init)
GRACE_DAYS = 30
BANNER_DAYS = 60
TRIAL_DAYS = 30
TRIAL_SET_CAP = 25


class LicenseError(Exception):
    pass


def machine_id():
    raw = f"{uuid.getnode()}-{platform.node()}-{platform.machine()}"
    h = hashlib.sha256(raw.encode()).hexdigest()[:16].upper()
    return "-".join(h[i:i + 4] for i in range(0, 16, 4))


def add_years(d, n):
    try:
        return d.replace(year=d.year + n)
    except ValueError:  # 29 Feb
        return d.replace(year=d.year + n, day=28)


def _b64(b):
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _unb64(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def make_token(private_key, payload):
    body = json.dumps(payload, sort_keys=True).encode()
    return f"{_b64(body)}.{_b64(private_key.sign(body))}"


def read_token(token, public_key=None):
    if public_key is None:
        if not PUBLIC_KEY_B64:
            raise LicenseError("No vendor public key built into this copy")
        public_key = Ed25519PublicKey.from_public_bytes(base64.b64decode(PUBLIC_KEY_B64))
    try:
        body_b64, sig_b64 = token.strip().split(".")
        body = _unb64(body_b64)
        public_key.verify(_unb64(sig_b64), body)
        return json.loads(body)
    except (ValueError, InvalidSignature) as e:
        raise LicenseError("Licence key is not valid") from e


def license_status(token, machine, today, public_key=None):
    """state: active | grace | readonly | invalid. writable is False when read-only."""
    try:
        p = read_token(token, public_key)
    except LicenseError as e:
        return {"state": "invalid", "writable": False, "reason": str(e)}
    if p["machine"] != machine:
        return {"state": "invalid", "writable": False, "reason": "Licence belongs to another system"}
    days_left = (date.fromisoformat(p["expires"]) - today).days
    if days_left >= 0:
        state = "active"
    elif days_left >= -GRACE_DAYS:
        state = "grace"
    else:
        state = "readonly"
    return {"state": state, "writable": state in ("active", "grace"), "edition": p["edition"],
            "customer": p.get("customer", ""), "expires": p["expires"], "days_left": days_left,
            "banner": state != "readonly" and days_left <= BANNER_DAYS}


def trial_status(first_run, today):
    left = TRIAL_DAYS - (today - first_run).days
    return {"state": "trial" if left >= 0 else "expired", "days_left": left,
            "watermark": True, "set_cap": TRIAL_SET_CAP, "writable": left >= 0}
