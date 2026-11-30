"""Passwords, session tokens and encryption of stored secrets.

- Passwords: PBKDF2-HMAC-SHA256, random salt, 390k iterations (stdlib only).
- Sessions: random 256-bit token in an HttpOnly cookie; only its SHA-256 hash is stored.
- Secrets at rest (MCP bearer tokens, OAuth tokens): Fernet. The key comes from the
  SPM_SECRET_KEY environment variable, else a key file created next to the database
  (git-ignored). Nothing secret is ever sent to the browser.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

ITERATIONS = 390_000
SESSION_DAYS = 7


def hash_password(password: str, *, iterations: int = ITERATIONS) -> str:
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256${iterations}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iters, salt_b64, dk_b64 = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), base64.b64decode(salt_b64), int(iters))
        return hmac.compare_digest(dk, base64.b64decode(dk_b64))
    except (ValueError, TypeError):
        return False


def new_session_token() -> tuple[str, str]:
    """Returns (token_for_cookie, hash_for_database)."""
    token = secrets.token_urlsafe(32)
    return token, hash_token(token)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _fernet(key_file: Path) -> Fernet:
    env = os.environ.get("SPM_SECRET_KEY")
    if env:
        return Fernet(env.encode())
    if not key_file.exists():
        key_file.parent.mkdir(parents=True, exist_ok=True)
        key_file.write_bytes(Fernet.generate_key())
    return Fernet(key_file.read_bytes().strip())


def encrypt(text: str, key_file: Path) -> str:
    return _fernet(key_file).encrypt(text.encode("utf-8")).decode("ascii")


def decrypt(blob: str, key_file: Path) -> str | None:
    try:
        return _fernet(key_file).decrypt(blob.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError):
        return None
