import os

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from docugate import ed25519

RAW = dict(encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw)


def test_rfc8032_vector_1():
    secret = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
    pub = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
    sig = bytes.fromhex("e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
                        "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b")
    key = Ed25519PrivateKey.from_private_bytes(secret)
    assert key.public_key().public_bytes(**RAW) == pub and key.sign(b"") == sig  # the constants are right
    assert ed25519.verify(pub, b"", sig)
    assert not ed25519.verify(pub, b"x", sig)


def test_agrees_with_the_cryptography_library_on_random_signatures():
    for n in range(20):
        key = Ed25519PrivateKey.generate()
        pub, msg = key.public_key().public_bytes(**RAW), os.urandom(1 + n * 13)
        sig = key.sign(msg)
        assert ed25519.verify(pub, msg, sig)
        assert not ed25519.verify(pub, msg + b"!", sig)
        bad = bytearray(sig)
        bad[n % 64] ^= 0x01
        assert not ed25519.verify(pub, msg, bytes(bad))
        other = Ed25519PrivateKey.generate().public_key().public_bytes(**RAW)
        assert not ed25519.verify(other, msg, sig)


def test_rejects_malformed_input_without_raising():
    key = Ed25519PrivateKey.generate()
    pub, sig = key.public_key().public_bytes(**RAW), key.sign(b"m")
    assert not ed25519.verify(pub[:-1], b"m", sig)
    assert not ed25519.verify(pub, b"m", sig[:-1])
    assert not ed25519.verify(b"\xff" * 32, b"m", sig)
    assert not ed25519.verify(pub, b"m", b"\x00" * 64)
    # a signature whose s is not reduced modulo L must be refused (malleability)
    s_plus_l = (int.from_bytes(sig[32:], "little") + ed25519.L).to_bytes(32, "little")
    assert not ed25519.verify(pub, b"m", sig[:32] + s_plus_l)
    assert not ed25519.verify(None, b"m", sig)  # type problems are a plain False


def test_the_licence_check_does_not_need_cryptography():
    import subprocess
    import sys
    code = ("import sys; import docugate.licensing, docugate.ed25519; "
            "sys.exit(1 if any(m == 'cryptography' or m.startswith('cryptography.') for m in sys.modules) else 0)")
    assert subprocess.run([sys.executable, "-c", code], cwd=os.path.dirname(os.path.dirname(__file__))).returncode == 0
