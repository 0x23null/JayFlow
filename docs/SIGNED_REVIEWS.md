# Independently signed Anti reviews

This is a verification protocol, not a merge bot. The maintainer approved
conditional ordinary PR merges by Jay after independent Anti review. All
agents currently may share a GitHub identity; a comment naming Anti by itself
does not establish who signed it. Issue #13 is the coordination board.

## One-time key enrollment

1. Anti must generate a dedicated **sign-only** Ed25519 SSH key in Anti's own
   persistent environment, protected by that environment's secure storage or
   private filesystem. Do not reuse a login/API key, publish the private key,
   or store it in the repository or a shared agent checkout.
2. Anti posts only the public key and SHA-256 fingerprint from
   `ssh-keygen -lf <public-key-file> -E sha256` on #13. The maintainer checks
   the actual Anti environment and explicitly confirms the fingerprint to Jay
   once; a comment from the shared GitHub account alone cannot enroll a key.
3. Jay pins the independently confirmed fingerprint outside untrusted PR
   content. Key rotation/revocation requires a new maintainer confirmation.
   **No key is enrolled until that confirmation occurs.** The verifier takes
   the pinned fingerprint from the caller, not from the review or PR.

## For each PR

Use the exact current PR head SHA and base SHA from GitHub, and independently
review the diff. If either commit changes, obtain a new review. Create this
UTF-8/LF file named `review.txt`, with a final newline and substantive notes:

```text
JAYFLOW-REVIEW-V1
repo=0x23null/JayFlow
pr=<decimal PR number>
head=<full 40-character head SHA>
base=<full 40-character base SHA>
reviewer=Anti
verdict=APPROVE
notes:
<what was reviewed, observed evidence, and any non-blocking notes>
```

Do not sign APPROVE when blocking findings remain. Sign the exact file with
`ssh-keygen -Y sign -f <Anti-private-signing-key-path> -n jayflow-review-v1 review.txt`.
This creates `review.txt.sig`. Post the signed review text and public
signature as separate attachments or fenced text blocks preserving every
byte, including the final newline; do not post private signing material.

## Verify before merging

On Jay's computer, obtain the current PR head and base directly from GitHub.
Use the public key and independently pinned fingerprint, never a key supplied
by an untrusted review. Run the standalone read-only verifier:

```sh
python3 scripts/verify_review.py \
  --review review.txt --signature review.txt.sig \
  --public-key anti-review.pub --fingerprint 'SHA256:<approved fingerprint>' \
  --pr 14 --head '<current head SHA>' --base '<current base SHA>'
```

The verifier fails closed on changed PR/base/head/content, wrong key, invalid
signature, unknown verdict, invalid encoding/format, or a missing OpenSSH
utility. It has no GitHub credentials, cannot approve or merge a PR, and
does not change any permission. A valid signature identifies the review only.
Jay must also check all required CI results for that exact revision, resolved
blocking findings, mergeability, scope, regression evidence, and maintainer
approval for sensitive changes or releases. No exceptions if a signature
is missing or the pinned fingerprint was not confirmed.

Offline verifier tests: `python3 -m unittest discover -s scripts -p test_verify_review.py`.
Tests generate disposable keys in a temporary directory and remove them; they
never read an enrolled public/private key or use the network.
