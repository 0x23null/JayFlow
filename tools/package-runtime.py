"""Build the AIO archive from pinned Freefall release assets, never a local install."""
import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

MSI = "Freefall-windows-x64.msi"
SBOM = "freefall-sbom.spdx.json"
SUMS = "eceb8a0d544d27b82f4eeea6c69c52f58f81df671d25716a777643a4832ea938"


def verify(path, expected):
    if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        raise SystemExit(f"Checksum mismatch for {path.name}")


def package(assets, output):
    sums = assets / "SHA256SUMS"
    verify(sums, SUMS)
    expected = {name: digest for digest, name in
                (line.split() for line in sums.read_text().splitlines())}
    for name in (MSI, SBOM):
        verify(assets / name, expected[name])

    with tempfile.TemporaryDirectory() as temp:
        subprocess.run(["msiextract", "-C", temp, assets / MSI],
                       stdout=subprocess.DEVNULL, check=True)
        (root,) = [p.parent for p in Path(temp).rglob("Freefall/brain")]
        entries = {p.relative_to(root).as_posix(): p
                   for p in (root / "brain").rglob("*") if p.is_file()}
        entries["brain/Freefall-LICENSE.txt"] = root / "LICENSE.txt"
        entries["brain/" + SBOM] = assets / SBOM
        for name in ("python.exe", "python313.dll", "python313.zip", "python313._pth",
                     "Lib/site-packages/freefall/cli.py"):
            if "brain/python/" + name not in entries:
                raise SystemExit(f"Incomplete MSI: missing {name}")
        with zipfile.ZipFile(output, "w") as archive:
            for name, source in sorted(entries.items()):
                info = zipfile.ZipInfo(name)  # fixed 1980 timestamp
                info.create_system = 3
                info.external_attr = 0o100644 << 16
                archive.writestr(info, source.read_bytes(), zipfile.ZIP_DEFLATED, 9)
    print(hashlib.sha256(output.read_bytes()).hexdigest())


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("Usage: package-runtime.py ASSET_DIR OUTPUT_ZIP")
    package(Path(sys.argv[1]).resolve(), Path(sys.argv[2]))
