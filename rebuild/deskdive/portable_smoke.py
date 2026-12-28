"""Prove the exact optimized EXE runs portable, without its build tree.

Runs the same actual Windows setup and local scripted-model input checks
against a standalone file named JayFlow.exe. No release/upload, hosted API
or user desktop. The tested digest is emitted only after both checks pass.
"""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main(binary):
    binary = binary.resolve(strict=True)
    expected = digest(binary)
    scripts = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory(prefix="jayflow-portable-", ignore_cleanup_errors=True) as folder:
        root = Path(folder)
        standalone = root / "standalone"
        standalone.mkdir()
        exe = standalone / "JayFlow.exe"
        shutil.copyfile(binary, exe)
        if digest(exe) != expected or list(standalone.iterdir()) != [exe]:
            raise RuntimeError("Standalone copy mismatch")
        # Both scripts create independent fresh working directories and
        # stripped environments; neither relies on files beside the EXE.
        for name in ("desktop_smoke.py", "model_pipeline_smoke.py"):
            subprocess.run(
                [sys.executable, str(scripts / name), str(exe)],
                cwd=root, check=True, timeout=150,
            )
        if digest(exe) != expected or list(standalone.iterdir()) != [exe]:
            raise RuntimeError("Executable or standalone directory changed")
        print(f"portable_smoke=VERIFIED_STANDALONE_STUB bytes={exe.stat().st_size} sha256={expected} filename={exe.name} real_model_test=NOT_RUN")


if __name__ == "__main__":
    if sys.platform != "win32" or os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("JAYFLOW_DESKTOP_SMOKE") != "1":
        raise SystemExit("Disposable Windows CI only.")
    main(Path(sys.argv[1]))
