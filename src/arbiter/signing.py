"""Ed25519 signing for publicly verifiable participation records.

The instance generates a key pair on first boot and keeps the private key in
the data volume. The public key is published at /.well-known/arbiter-key.json
and embedded in every record, so a record can be verified offline with any
Ed25519 library (see tools/verify_record.py).
"""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path

from nacl.exceptions import BadSignatureError
from nacl.signing import SigningKey, VerifyKey


def canonical(payload: dict) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


class Signer:
    def __init__(self, key: SigningKey):
        self._key = key
        self.public_key_b64 = base64.b64encode(bytes(key.verify_key)).decode()
        self.key_id = "ed25519:" + hashlib.sha256(bytes(key.verify_key)).hexdigest()[:16]

    @classmethod
    def load_or_create(cls, path: Path) -> "Signer":
        if path.exists():
            key = SigningKey(base64.b64decode(path.read_text().strip()))
        else:
            key = SigningKey.generate()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(base64.b64encode(bytes(key)).decode())
            try:
                path.chmod(0o600)
            except OSError:  # pragma: no cover
                pass
        return cls(key)

    def sign(self, payload: dict) -> tuple[str, str]:
        body = canonical(payload)
        sig = self._key.sign(body).signature
        return body.decode(), base64.b64encode(sig).decode()


def verify(payload_json: str, signature_b64: str, public_key_b64: str) -> bool:
    try:
        VerifyKey(base64.b64decode(public_key_b64)).verify(
            payload_json.encode(), base64.b64decode(signature_b64)
        )
        return True
    except (BadSignatureError, ValueError):
        return False
