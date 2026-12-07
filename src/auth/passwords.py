"""Password hashing and password rules.

Hashing uses PBKDF2-HMAC-SHA256 from the Python standard library (no extra
packages), with a random 16-byte salt per password and 600,000 iterations
(the OWASP 2023 recommendation). Stored format:

    pbkdf2_sha256$<iterations>$<salt b64>$<hash b64>

Plain-text passwords are never stored or logged.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import string
from dataclasses import dataclass

ALGORITHM = "pbkdf2_sha256"
ITERATIONS = 600_000
COMMON_FRAGMENTS = ("password", "passw0rd", "airtel", "123456", "qwerty", "welcome", "letmein",
                    "admin123", "abc123", "111111")


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode("ascii")


def hash_password(password: str, iterations: int | None = None) -> str:
    iterations = iterations or ITERATIONS
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"{ALGORITHM}${iterations}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, stored: str | None) -> bool:
    """Constant-time check. False for empty/malformed hashes."""
    if not stored or not password:
        return False
    try:
        algo, iters, salt_b64, hash_b64 = stored.split("$")
        if algo != ALGORITHM:
            return False
        salt, expected = base64.b64decode(salt_b64), base64.b64decode(hash_b64)
        digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, int(iters))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest, expected)


# A real hash of a random value: verified against for unknown usernames so a
# wrong username takes as long as a wrong password (no user enumeration).
_DUMMY_HASH: str | None = None


def dummy_verify(password: str) -> None:
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH = hash_password(secrets.token_urlsafe(16))
    verify_password(password or "x", _DUMMY_HASH)


@dataclass(frozen=True)
class RuleCheck:
    label: str
    ok: bool


def password_rules(password: str, confirm: str, username: str, min_len: int = 12,
                   max_len: int = 50) -> list[RuleCheck]:
    """The rules shown on the 'Set your password' screen, each with pass/fail."""
    pw = password or ""
    low = pw.lower()
    return [
        RuleCheck(f"Be {min_len} to {max_len} characters long", min_len <= len(pw) <= max_len),
        RuleCheck("Include a letter and a number",
                  any(c.isalpha() for c in pw) and any(c.isdigit() for c in pw)),
        RuleCheck("Not contain your username",
                  bool(pw) and bool(username) and username.lower() not in low),
        RuleCheck("Not be a common password",
                  bool(pw) and not any(f in low for f in COMMON_FRAGMENTS)),
        RuleCheck("Match the confirmation", bool(pw) and pw == confirm),
    ]


def generate_temp_password(length: int = 14) -> str:
    """Random temporary password that satisfies the rules (letters + digits)."""
    alphabet = string.ascii_letters + string.digits
    while True:
        pw = "".join(secrets.choice(alphabet) for _ in range(length))
        if any(c.isalpha() for c in pw) and any(c.isdigit() for c in pw) and \
                not any(f in pw.lower() for f in COMMON_FRAGMENTS):
            return pw
