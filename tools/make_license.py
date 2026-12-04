"""Vendor-side licence tool. Keep private.key secret; never ship it.
  python tools/make_license.py init
  python tools/make_license.py issue --edition Pro --machine XXXX-XXXX-XXXX-XXXX --customer "Acme Pharma"
Renewal = issue a new key for the same machine (valid 2 years from --issued)."""
import argparse
import base64
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

from docugate import licensing  # noqa: E402

KEY_FILE = Path("private.key")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")
    p = sub.add_parser("issue")
    p.add_argument("--edition", required=True, choices=["Base", "Pro", "MaxPro"])
    p.add_argument("--machine", required=True)
    p.add_argument("--customer", required=True)
    p.add_argument("--issued", default=date.today().isoformat())
    a = ap.parse_args()
    if a.cmd == "init":
        key = Ed25519PrivateKey.generate()
        KEY_FILE.write_bytes(key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                                               serialization.NoEncryption()))
        pub = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        print("Put this in docugate/licensing.py PUBLIC_KEY_B64:\n" + base64.b64encode(pub).decode())
        return
    key = Ed25519PrivateKey.from_private_bytes(KEY_FILE.read_bytes())
    issued = date.fromisoformat(a.issued)
    print(licensing.make_token(key, {"edition": a.edition, "machine": a.machine, "customer": a.customer,
                                     "issued": issued.isoformat(),
                                     "expires": licensing.add_years(issued, 2).isoformat()}))


if __name__ == "__main__":
    main()
