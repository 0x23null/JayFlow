"""Offline tests using disposable keys, never real reviewer credentials."""
import subprocess
import tempfile
import unittest
from pathlib import Path

from verify_review import verify

class VerifyReviewTest(unittest.TestCase):
    def test_valid_review_and_fail_closed(self):
        with tempfile.TemporaryDirectory(prefix="jayflow-review-test-") as tmp:
            root = Path(tmp)
            secret = root / "throwaway"
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(secret)],
                           check=True, capture_output=True, timeout=10)
            public_path = root / "throwaway.pub"
            public = public_path.read_bytes()
            fingerprint = subprocess.check_output(
                ["ssh-keygen", "-lf", str(public_path), "-E", "sha256"], text=True).split()[1]
            head, base = "a"*40, "b"*40
            text = (
                "JAYFLOW-REVIEW-V1\nrepo=0x23null/JayFlow\npr=17\n"
                f"head={head}\nbase={base}\nreviewer=Anti\n"
                "verdict=APPROVE\nnotes:\nVerified the scope and test evidence.\n"
            ).encode()
            path = root / "review.txt"
            path.write_bytes(text)
            subprocess.run(["ssh-keygen", "-Y", "sign", "-f", str(secret), "-n",
                            "jayflow-review-v1", str(path)], check=True, capture_output=True, timeout=10)
            signature = (root / "review.txt.sig").read_bytes()
            args = dict(fingerprint=fingerprint, pr=17, head=head, base=base)
            verify(text, signature, public, **args)
            for changed in (dict(head="c"*40), dict(base="c"*40), dict(pr=18),
                            dict(fingerprint="SHA256:"+"A"*43)):
                with self.assertRaises(ValueError):
                    verify(text, signature, public, **(args | changed))
            with self.assertRaises(ValueError):
                verify(text.replace(b"Verified", b"Edited"), signature, public, **args)
            with self.assertRaises(ValueError):
                verify(text.replace(b"APPROVE", b"REQUEST_CHANGES"), signature, public, **args)
            with self.assertRaises(ValueError):
                verify(text, b"-----BEGIN SSH SIGNATURE-----\ninvalid\n", public, **args)
            with self.assertRaises(ValueError):
                verify(text, signature, public+b"\nssh-ed25519 AAAA\n", **args)

if __name__ == "__main__":
    unittest.main()
