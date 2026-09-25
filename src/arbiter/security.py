"""Passwords, session tokens, and small hashing helpers. Standard library only."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

PBKDF2_ITERATIONS = 240_000


def hash_password(password: str, iterations: int = PBKDF2_ITERATIONS) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    return f"pbkdf2_sha256${iterations}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iters, salt_b64, hash_b64 = stored.split("$")
    except ValueError:
        return False
    if algo != "pbkdf2_sha256":
        return False
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), base64.b64decode(salt_b64), int(iters))
    return hmac.compare_digest(dk, base64.b64decode(hash_b64))


def new_token(prefix: str = "ses") -> str:
    return f"{prefix}_{secrets.token_urlsafe(24)}"


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def canonical_email(email: str) -> str:
    """Canonical form used only to detect one person holding many accounts.

    Lowercase, strip +tags everywhere, and strip dots in the local part for
    providers known to ignore them.
    """
    email = email.strip().lower()
    local, _, domain = email.partition("@")
    local = local.split("+", 1)[0]
    if domain in {"gmail.com", "googlemail.com"}:
        local = local.replace(".", "")
        domain = "gmail.com"
    return f"{local}@{domain}"


def load_or_create_secret(path) -> str:
    """A random per instance secret kept in the data volume (used to key IP hashes)."""
    if path.exists():
        return path.read_text().strip()
    path.parent.mkdir(parents=True, exist_ok=True)
    value = secrets.token_hex(32)
    path.write_text(value)
    try:
        path.chmod(0o600)
    except OSError:  # pragma: no cover
        pass
    return value


def ip_hash(ip: str | None, salt: str = "arbiter") -> str:
    """We keep a keyed hash of the client IP, never the IP itself.

    The key is a random per instance secret (see main.py), so the IPv4
    space cannot be brute forced back from a leaked database alone.
    """
    if not ip:
        return ""
    return hmac.new(salt.encode(), ip.encode(), hashlib.sha256).hexdigest()[:32]
