"""Apply exactly the committed patch to pristine, pinned upstream Git blobs.

Windows runner checkout line-ending conversion varies. Normalize only the
tracked paths touched by the patch, and refuse any non-EOL divergence.
No upstream code is executed by this preparation step.
"""
from pathlib import Path
import subprocess
import sys

PIN = "9a5fb9011aed3fc96e622193b4cd1970949c69d7"
PATCH = "rebuild/deskdive/native-hud.patch"


def git(root, *args, data=None):
    return subprocess.check_output(
        ["git", "-C", str(root), *args], input=data
    )


def lf(data):
    return data.replace(b"\r\n", b"\n")


def main():
    repo = Path(sys.argv[1]).resolve()
    engine = Path(sys.argv[2]).resolve()
    if git(engine, "rev-parse", "HEAD").strip().decode() != PIN:
        raise RuntimeError("Pinned source mismatch")
    patch = git(repo, "cat-file", "blob", f"HEAD:{PATCH}")
    if patch != lf(patch):
        raise RuntimeError("Committed patch is not canonical LF")
    if lf((repo / PATCH).read_bytes()) != patch:
        raise RuntimeError("Working patch differs from committed blob")
    entries = git(engine, "apply", "--numstat", "-z", "-", data=patch)
    tracked = set(git(engine, "ls-files", "-z").split(b"\0"))
    normalized = 0
    for entry in entries.split(b"\0"):
        if not entry:
            continue
        added, removed, raw_path = entry.split(b"\t", 2)
        if not added.isdigit() or not removed.isdigit() or not raw_path:
            raise RuntimeError("Only text additions/modifications are supported")
        relative = Path(raw_path.decode("utf-8"))
        path = engine / relative
        if relative.is_absolute() or ".." in relative.parts or path.is_symlink() or not path.resolve().is_relative_to(engine):
            raise RuntimeError("Unsafe patch path")
        if raw_path not in tracked:
            if path.exists():
                raise RuntimeError(f"Unexpected existing new file: {relative}")
            continue
        canonical = git(engine, "cat-file", "blob", f"{PIN}:{relative.as_posix()}")
        actual = path.read_bytes()
        if actual != canonical:
            if lf(actual) != lf(canonical):
                raise RuntimeError(f"Upstream file mismatch: {relative}")
            path.write_bytes(canonical)
            normalized += 1
    git(engine, "apply", "--check", "-", data=patch)
    git(engine, "apply", "-", data=patch)
    print(f"Applied exact pinned patch; normalized {normalized} checkout files")


if __name__ == "__main__":
    main()
