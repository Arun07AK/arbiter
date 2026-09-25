"""Verify an Arbiter participation record offline.

    python tools/verify_record.py record.json
    python tools/verify_record.py http://localhost:8080/api/v1/records/rec_xxx
    python tools/verify_record.py record.json --key <base64 public key>

`record.json` is what GET /api/v1/records/{id} returns. The check uses only
the canonical payload, the signature and a public key; it does not trust the
"valid" field the server reports. Pass --key (from a copy of
/.well-known/arbiter-key.json you saved earlier) to make sure the record was
signed by the instance you expect and not just by whoever produced the file.
Requires PyNaCl (already in requirements.txt).
"""

from __future__ import annotations

import argparse
import base64
import json
import sys
import urllib.request

from nacl.exceptions import BadSignatureError
from nacl.signing import VerifyKey


def load(src: str) -> dict:
    if src.startswith(("http://", "https://")):
        with urllib.request.urlopen(src, timeout=10) as r:  # noqa: S310 (user supplied URL, by design)
            return json.load(r)
    with open(src, encoding="utf-8") as f:
        return json.load(f)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("record")
    ap.add_argument("--key", help="expected base64 Ed25519 public key")
    a = ap.parse_args()
    rec = load(a.record)
    payload = rec["payload_canonical"]
    key = a.key or rec["public_key"]
    if a.key and rec.get("public_key") and rec["public_key"] != a.key:
        print("WARNING: record names a different public key than the one you trust")
    canonical = json.dumps(json.loads(payload), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    if canonical != payload:
        print("INVALID: payload is not in canonical form")
        return 1
    try:
        VerifyKey(base64.b64decode(key)).verify(payload.encode(), base64.b64decode(rec["signature"]))
    except (BadSignatureError, ValueError) as e:
        print(f"INVALID: signature does not match ({e.__class__.__name__})")
        return 1
    p = json.loads(payload)
    who = p.get("subject", {}).get("name")
    ev = p.get("event", {}).get("name")
    extra = f"rank {p['rank']}" if p.get("rank") else f"{p.get('reviews_completed', '?')} reviews"
    print(f"VALID: {p.get('role')} record for {who} at {ev} ({extra}), issued {p.get('issued_at')} by "
          f"{p.get('issuer')} key {rec.get('key_id')}{'' if a.key else ' (key taken from the record itself)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
