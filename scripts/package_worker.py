"""Deterministic worker zip with a secret scan (spec Phase 12).

Builds ``dist/mdc-worker.zip``: the code a phone needs to run a worker and nothing else.

* Contents: ``mdc/__init__.py``, ``mdc/cli.py`` (for ``reference --check-hash`` and ``bench`` on
  the phone; it imports coordinator modules only inside other commands), the ``.py`` files of
  ``mdc/common``, ``mdc/tasks`` and ``mdc/worker`` except ``mdc/common/config.py`` (the
  coordinator's YAML loader), ``requirements-worker.txt``, ``scripts/termux_setup.sh``,
  ``scripts/termux_menu.sh`` and a generated ``WORKER_README.txt``. Never ``mdc/coordinator`` or
  ``mdc/dashboard``.
* Deterministic: entries sorted, every timestamp 1980-01-01 00:00:00, fixed modes (0644, 0755
  for ``.sh``), fixed compression, no comment. The same sources always give the same SHA-256,
  so the hash printed here is the one ``sha256sum -c`` checks on the phone.
* Secret scan: the build refuses a file named like a credential (``*.join``, ``devices.json``,
  ``admin_token``, ``*.pem``, ``*.key``) or containing a join-code *value* or a PEM private-key
  block. The scan matches values, not words: the worker code itself mentions the ``MDC1.``
  prefix and the PEM header in its parsers and redaction rules.
* Writes ``mdc-worker.zip.sha256`` next to the zip and prints the hash and the exact commands
  for the laptop and the phone. Join codes are never served over HTTP; only this zip is.

Usage: ``python scripts/package_worker.py [--root DIR] [--out DIR] [--quiet]``
(``scripts/package_worker.sh`` is a thin wrapper).
"""

from __future__ import annotations

import argparse
import hashlib
import re
import sys
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ZIP_NAME = "mdc-worker.zip"
FIXED_DATE = (1980, 1, 1, 0, 0, 0)  # the earliest date a zip entry can hold
FILE_MODE = 0o644
EXEC_MODE = 0o755
UNIX_SYSTEM = 3  # "made on Unix", the same in WSL, Linux CI and Windows
COMPRESS_LEVEL = 9

PACKAGE_DIRS = ("mdc/common", "mdc/tasks", "mdc/worker")
SINGLE_FILES = (
    "mdc/__init__.py",
    "mdc/cli.py",
    "requirements-worker.txt",
    "scripts/termux_menu.sh",
    "scripts/termux_setup.sh",
)
EXCLUDED = frozenset({"mdc/common/config.py"})
README_NAME = "WORKER_README.txt"

SECRET_NAMES = frozenset({"devices.json", "admin_token"})
SECRET_SUFFIXES = (".join", ".pem", ".key")
# A real join code is the prefix plus a long base64url payload (about 200 characters); the
# prefix alone, as in the parser, is not a secret. Built by concatenation so this file does not
# itself look like a join code.
JOIN_CODE_RE = re.compile(rb"MDC1" + rb"\.[A-Za-z0-9_-]{32,}")
PEM_KEY_RE = re.compile(rb"-----BEGIN (?:[A-Z]+ )*PRIVATE" + rb" KEY-----\s*[A-Za-z0-9+/=]{16,}")

README = """\
TESAR-Live worker (code only; contains no credentials)

1. Check the download:      sha256sum -c mdc-worker.zip.sha256
2. Unzip:                   unzip -o mdc-worker.zip -d mdc-worker && cd mdc-worker
3. Install (Termux):        sh scripts/termux_setup.sh
4. Get your join file by scanning the QR code shown on the laptop (never over HTTP):
       termux-clipboard-get > phone-a.join && chmod 600 phone-a.join
5. Check the setup:         python -m mdc.worker --diag --join-file phone-a.join
6. Start the worker:        python -m mdc.worker --join-file phone-a.join --device-class phone \\
                                --battery termux
   If discovery fails add:  --coordinator LAPTOP_IP:50010
   Or use the menu for steps 4 to 6:  sh scripts/termux_menu.sh
   Home-screen button (Termux:Widget): sh scripts/termux_menu.sh install
7. Same results as the laptop?  python -m mdc.cli reference --check-hash   (prints MATCH)

Full guide: docs/DEPLOYMENT_TERMUX.md in the project repository.
"""


class SecretFound(RuntimeError):
    """A file that must never ship was about to go into the zip."""


@dataclass(frozen=True)
class Entry:
    """One file of the zip: its archive name and bytes."""

    name: str
    data: bytes

    @property
    def mode(self) -> int:
        """Unix permission bits in the zip: executable only for shell scripts."""
        return EXEC_MODE if self.name.endswith(".sh") else FILE_MODE


def collect_files(root: Path = ROOT) -> list[Entry]:
    """Every entry of the worker zip, sorted by archive name."""
    entries = [Entry(README_NAME, README.encode("ascii"))]
    for name in SINGLE_FILES:
        entries.append(Entry(name, (root / name).read_bytes()))
    for package in PACKAGE_DIRS:
        for path in sorted((root / package).rglob("*.py")):
            name = path.relative_to(root).as_posix()
            if "__pycache__" in path.parts or name in EXCLUDED:
                continue
            entries.append(Entry(name, path.read_bytes()))
    return sorted(entries, key=lambda e: e.name)


def scan_secrets(entries: Sequence[Entry]) -> list[str]:
    """Problems found (empty when clean): credential file names, join codes, private keys."""
    problems = []
    for entry in entries:
        base = entry.name.rsplit("/", 1)[-1]
        if base in SECRET_NAMES or base.endswith(SECRET_SUFFIXES):
            problems.append(f"{entry.name}: credential file name")
        if JOIN_CODE_RE.search(entry.data):
            problems.append(f"{entry.name}: contains a join code")
        if PEM_KEY_RE.search(entry.data):
            problems.append(f"{entry.name}: contains a private key")
    return problems


def build_zip(entries: Sequence[Entry], out_path: Path) -> Path:
    """Write the zip deterministically; refuses (``SecretFound``) if the scan finds anything."""
    problems = scan_secrets(entries)
    if problems:
        raise SecretFound("; ".join(problems))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(out_path.name + ".tmp")
    with zipfile.ZipFile(tmp, "w") as zf:
        for entry in sorted(entries, key=lambda e: e.name):
            info = zipfile.ZipInfo(entry.name, date_time=FIXED_DATE)
            info.create_system = UNIX_SYSTEM
            info.external_attr = (0o100000 | entry.mode) << 16  # regular file + mode
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, entry.data, compresslevel=COMPRESS_LEVEL)
    tmp.replace(out_path)  # never leave a half-written zip under the real name
    return out_path


def sha256_file(path: Path) -> str:
    """Hex SHA-256 of a file."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 16), b""):
            digest.update(block)
    return digest.hexdigest()


def write_checksum(zip_path: Path, digest: str) -> Path:
    """``<zip>.sha256`` in the format ``sha256sum -c`` reads (two spaces, bare file name)."""
    path = zip_path.with_name(zip_path.name + ".sha256")
    path.write_text(f"{digest}  {zip_path.name}\n", encoding="ascii")
    return path


def laptop_address() -> str:
    """The laptop's LAN address for the commands, or a placeholder."""
    try:
        sys.path.insert(0, str(ROOT))
        from mdc.coordinator.beacon import local_addresses  # noqa: PLC0415

        found = local_addresses()
    except Exception:
        found = []
    return found[0] if found else "LAPTOP_IP"


def instructions(zip_path: Path, digest: str, address: str) -> str:
    """The exact commands for the laptop and the phone."""
    url = f"http://{address}:8000"
    return f"""\
Built {zip_path} ({zip_path.stat().st_size} bytes)
SHA-256: {digest}

On the laptop (serves the code zip only; join codes never go over HTTP):
  python -m http.server 8000 --directory {zip_path.parent}
On the phone (Termux):
  curl -O {url}/{zip_path.name}
  curl -O {url}/{zip_path.name}.sha256
  sha256sum -c {zip_path.name}.sha256        # must print: {zip_path.name}: OK
Then stop the HTTP server on the laptop (Ctrl+C).
Join file: scan the QR from `python -m mdc.cli enroll --name phone-a --qr`, or `adb push`."""


def main(argv: Sequence[str] | None = None) -> int:
    """Build the zip; exit 1 if the secret scan refuses it."""
    parser = argparse.ArgumentParser(description="Build the deterministic worker zip")
    parser.add_argument("--root", type=Path, default=ROOT, help="repository root")
    parser.add_argument("--out", type=Path, default=None, help="output directory (default dist/)")
    parser.add_argument("--quiet", action="store_true", help="print only the SHA-256")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    out_dir = args.out if args.out is not None else root / "dist"
    try:
        zip_path = build_zip(collect_files(root), out_dir / ZIP_NAME)
    except SecretFound as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    digest = sha256_file(zip_path)
    write_checksum(zip_path, digest)
    print(digest if args.quiet else instructions(zip_path, digest, laptop_address()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
