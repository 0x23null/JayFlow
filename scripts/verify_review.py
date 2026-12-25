#!/usr/bin/env python3
"""Verify an Anti review against the maintainer-approved public key fingerprint.

Does NOT fetch GitHub, change permissions, approve or merge anything. Callers
must independently obtain current PR/base/head and inspect CI, unresolved
findings, scope, sensitive changes, and release gates before a merge.
"""
import argparse
import re
import subprocess
import tempfile
from pathlib import Path

REPO = "0x23null/JayFlow"
PRINCIPAL = "anti-review"
NAMESPACE = "jayflow-review-v1"

def checked_read(path: Path, limit: int) -> bytes:
    with path.open("rb") as f:
        data = f.read(limit + 1)
    if not data or len(data) > limit:
        raise ValueError(f"invalid size for {path.name}")
    return data

def verify(review: bytes, signature: bytes, public_key: bytes, *,
           fingerprint: str, pr: int, head: str, base: str) -> None:
    if not re.fullmatch(r"SHA256:[A-Za-z0-9+/]{43}", fingerprint):
        raise ValueError("expected an independently maintainer-approved SHA256 fingerprint")
    if pr <= 0 or not re.fullmatch(r"[0-9a-f]{40}", head) or not re.fullmatch(r"[0-9a-f]{40}", base):
        raise ValueError("invalid PR number or full commit SHA")
    if len(review) > 32768 or b"\r" in review or not review.endswith(b"\n"):
        raise ValueError("review must be exact UTF-8 LF text, ending in a newline")
    body = review.decode("utf-8", errors="strict")
    prefix = (
        f"JAYFLOW-REVIEW-V1\nrepo={REPO}\npr={pr}\nhead={head}\n"
        f"base={base}\nreviewer=Anti\nverdict=APPROVE\nnotes:\n"
    )
    if not body.startswith(prefix) or not body[len(prefix):].strip():
        raise ValueError("review is not an approval for this exact repo, PR, head and base")
    # Only a single Ed25519 public key is accepted. Comments are ignored;
    # options, certificates, and injected allowed-signers lines are rejected.
    key_line = public_key.decode("ascii", errors="strict").strip()
    if "\n" in key_line or "\r" in key_line:
        raise ValueError("public key must be a single line")
    parts = key_line.split()
    if len(parts) < 2 or parts[0] != "ssh-ed25519" or not re.fullmatch(r"[A-Za-z0-9+/=]+", parts[1]):
        raise ValueError("expected an SSH Ed25519 public key")
    key = f"ssh-ed25519 {parts[1]}\n"
    if len(signature) > 16384 or not signature.startswith(b"-----BEGIN SSH SIGNATURE-----"):
        raise ValueError("invalid SSH review signature")
    with tempfile.TemporaryDirectory(prefix="jayflow-review-") as tmp:
        root = Path(tmp)
        pub = root / "review.pub"
        pub.write_text(key, encoding="ascii")
        found = subprocess.run(
            ["ssh-keygen", "-lf", str(pub), "-E", "sha256"],
            check=True, capture_output=True, text=True, timeout=10,
        ).stdout.split()
        if len(found) < 2 or found[1] != fingerprint:
            raise ValueError("public key does not match the approved fingerprint")
        allowed = root / "allowed_signers"
        allowed.write_text(f'{PRINCIPAL} namespaces="{NAMESPACE}" {key}', encoding="ascii")
        sig = root / "review.sig"
        sig.write_bytes(signature)
        result = subprocess.run(
            ["ssh-keygen", "-Y", "verify", "-f", str(allowed), "-I", PRINCIPAL,
             "-n", NAMESPACE, "-s", str(sig)],
            input=review, capture_output=True, timeout=10,
        )
        if result.returncode != 0:
            raise ValueError("review signature failed")

def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--review", type=Path, required=True)
    p.add_argument("--signature", type=Path, required=True)
    p.add_argument("--public-key", type=Path, required=True)
    p.add_argument("--fingerprint", required=True, help="maintainer-approved, independently pinned SHA256:…")
    p.add_argument("--pr", type=int, required=True)
    p.add_argument("--head", required=True)
    p.add_argument("--base", required=True)
    a = p.parse_args()
    try:
        verify(checked_read(a.review, 32768), checked_read(a.signature, 16384),
               checked_read(a.public_key, 2048), fingerprint=a.fingerprint,
               pr=a.pr, head=a.head, base=a.base)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print(f"REVIEW NOT VERIFIED: {exc}")
        return 1
    print(f"VERIFIED Anti review for {REPO} PR #{a.pr} head={a.head} base={a.base}")
    print("This is evidence of review identity only; CI, scope, blockers and maintainer gates remain required.")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
