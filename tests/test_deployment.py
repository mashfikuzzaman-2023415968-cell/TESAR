"""Worker deployment (Phase 12): the deterministic worker zip, its secret scan, and that the
unzipped tree runs a worker with nothing but the standard library and numpy."""

from __future__ import annotations

import hashlib
import importlib.util
import os
import subprocess
import sys
import zipfile
from pathlib import Path
from types import ModuleType

import pytest

from mdc.common.auth import make_secret
from mdc.common.credentials import JoinCode, encode_join_code

REPO = Path(__file__).resolve().parents[1]


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


PW = _load("package_worker")


def _build(out: Path, root: Path = REPO) -> Path:
    return PW.build_zip(PW.collect_files(root), out / PW.ZIP_NAME)


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _build(tmp_path_factory.mktemp("zip"))


@pytest.fixture(scope="module")
def unzipped(built: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    target = tmp_path_factory.mktemp("unzipped")
    with zipfile.ZipFile(built) as zf:
        zf.extractall(target)
    return target


# Built at run time so no key-shaped literal is committed (the repo-wide scan forbids one).
PEM_HEAD = b"-----BEGIN %sPRIVATE" + b" KEY-----\n"


def _names(path: Path) -> list[str]:
    with zipfile.ZipFile(path) as zf:
        return zf.namelist()


def _fake_join_code() -> str:
    return encode_join_code(
        JoinCode(
            "192.168.0.10",
            50010,
            "w_0123456789abcdef",
            "phone-a",
            make_secret(),
            "sha256:" + "a" * 64,
        )
    )


# ------------------------------------------------------------------ contents


def test_zip_has_exactly_the_worker_files(built: Path) -> None:
    names = _names(built)
    assert names == sorted(names)
    top = {"WORKER_README.txt", "requirements-worker.txt", "scripts/termux_setup.sh"}
    top.add("scripts/termux_menu.sh")
    assert top <= set(names)
    assert {"mdc/__init__.py", "mdc/cli.py", "mdc/worker/__main__.py", "mdc/tasks/base.py"} <= set(
        names
    )
    expected_py = {
        p.relative_to(REPO).as_posix()
        for pkg in ("mdc/common", "mdc/tasks", "mdc/worker")
        for p in (REPO / pkg).rglob("*.py")
        if "__pycache__" not in p.parts
    } - {"mdc/common/config.py"}
    assert {n for n in names if n.startswith(("mdc/common/", "mdc/tasks/", "mdc/worker/"))} == (
        expected_py
    )


def test_zip_has_no_coordinator_dashboard_or_config(built: Path) -> None:
    for name in _names(built):
        assert not name.startswith(("mdc/coordinator/", "mdc/dashboard/")), name
        assert not name.endswith("config.py"), name
        assert "__pycache__" not in name and not name.endswith("/"), name


def test_entries_have_fixed_timestamps_and_modes(built: Path) -> None:
    with zipfile.ZipFile(built) as zf:
        assert zf.comment == b""
        for info in zf.infolist():
            assert info.date_time == (1980, 1, 1, 0, 0, 0)
            assert info.create_system == 3
            mode = (info.external_attr >> 16) & 0o777
            assert mode == (0o755 if info.filename.endswith(".sh") else 0o644), info.filename


# ------------------------------------------------------------------ determinism


def test_two_builds_are_byte_identical(built: Path, tmp_path: Path) -> None:
    again = _build(tmp_path)
    assert again.read_bytes() == built.read_bytes()
    assert PW.sha256_file(again) == hashlib.sha256(built.read_bytes()).hexdigest()


def test_file_mtimes_do_not_change_the_zip(tmp_path: Path) -> None:
    # A copy of the needed sources with different modification times builds the same bytes.
    copy = tmp_path / "src"
    for name in [
        *PW.SINGLE_FILES,
        *(e.name for e in PW.collect_files(REPO) if e.name.startswith("mdc/")),
    ]:
        target = copy / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((REPO / name).read_bytes())
        os.utime(target, (1_700_000_000, 1_700_000_000))
    first = _build(tmp_path / "a", copy).read_bytes()
    assert first == _build(tmp_path / "b").read_bytes()


def test_checksum_file_is_in_sha256sum_format(built: Path) -> None:
    digest = PW.sha256_file(built)
    path = PW.write_checksum(built, digest)
    assert path.read_text(encoding="ascii") == f"{digest}  {PW.ZIP_NAME}\n"


# ------------------------------------------------------------------ secret scan


def test_scan_accepts_the_real_tree() -> None:
    # The sources mention the join prefix and the PEM header in parsers and redaction rules.
    assert PW.scan_secrets(PW.collect_files(REPO)) == []


@pytest.mark.parametrize(
    ("name", "data", "reason"),
    [
        ("mdc/worker/leak.py", b"CODE = '" + b"%s" + b"'\n", "join code"),
        (
            "notes.txt",
            PEM_HEAD % b"" + b"MIIEvQIBADANBgkqhkiG9w0BAQEFAASC\n",
            "private key",
        ),
        (
            "notes.txt",
            PEM_HEAD % b"EC " + b"MHcCAQEEIBkg4LVWM9nuwNSk3yByxZpY\n",
            "private key",
        ),
        ("phone-a.join", b"anything", "credential file name"),
        ("state/devices.json", b"{}", "credential file name"),
        ("admin_token", b"x", "credential file name"),
        ("tls/key.pem", b"x", "credential file name"),
    ],
    # Explicit ids: the default ones would put the key-shaped bytes into test ids, and from
    # there into tests/gate_baseline.json, which the forbidden-pattern scan reads.
    ids=[
        "join-code",
        "pem-key",
        "ec-pem-key",
        "join-file",
        "devices-json",
        "admin-token",
        "pem-file",
    ],
)
def test_scan_refuses_secrets(name: str, data: bytes, reason: str) -> None:
    if b"%s" in data:
        data = data.replace(b"%s", _fake_join_code().encode())
    problems = PW.scan_secrets([PW.Entry(name, data)])
    assert problems and reason in problems[0]


def test_build_refuses_and_writes_nothing(tmp_path: Path) -> None:
    entries = [*PW.collect_files(REPO), PW.Entry("phone-a.join", _fake_join_code().encode())]
    with pytest.raises(PW.SecretFound):
        PW.build_zip(entries, tmp_path / PW.ZIP_NAME)
    assert not (tmp_path / PW.ZIP_NAME).exists()


def test_main_exits_1_on_a_planted_secret(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "repo"
    for name in [
        *PW.SINGLE_FILES,
        *(e.name for e in PW.collect_files(REPO) if e.name.startswith("mdc/")),
    ]:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes((REPO / name).read_bytes())
    (root / "mdc/worker/oops.py").write_text(f"JOIN = {_fake_join_code()!r}\n")
    assert PW.main(["--root", str(root), "--out", str(tmp_path / "dist")]) == 1
    err = capsys.readouterr().err
    assert "refused" in err and "mdc/worker/oops.py" in err
    assert "MDC1." not in err  # the refusal names the file, never the secret


# ------------------------------------------------------------------ output


def test_main_prints_hash_and_phone_commands(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert PW.main(["--out", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    digest = PW.sha256_file(tmp_path / PW.ZIP_NAME)
    assert f"SHA-256: {digest}" in out
    assert f"python -m http.server 8000 --directory {tmp_path}" in out
    assert ":8000/mdc-worker.zip" in out and "sha256sum -c mdc-worker.zip.sha256" in out
    assert "stop the HTTP server" in out
    assert (tmp_path / "mdc-worker.zip.sha256").read_text().startswith(digest)


def test_quiet_prints_only_the_hash(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert PW.main(["--out", str(tmp_path), "--quiet"]) == 0
    assert capsys.readouterr().out.strip() == PW.sha256_file(tmp_path / PW.ZIP_NAME)


def test_shell_scripts() -> None:
    wrapper = (REPO / "scripts/package_worker.sh").read_text()
    assert "scripts/package_worker.py" in wrapper and "exec" in wrapper
    setup = (REPO / "scripts/termux_setup.sh").read_text()
    for line in (
        "pkg update -y && pkg upgrade -y",
        "pkg install -y python python-numpy termux-api unzip",
        "termux-wake-lock",
        "termux-battery-status || true",
    ):
        assert line in setup
    for script in ("package_worker.sh", "termux_setup.sh", "termux_menu.sh"):
        assert os.access(REPO / "scripts" / script, os.X_OK)


def test_readme_never_suggests_http_for_join_codes(built: Path) -> None:
    with zipfile.ZipFile(built) as zf:
        text = zf.read("WORKER_README.txt").decode("ascii")
    assert "never over HTTP" in text
    assert "termux-clipboard-get > phone-a.join && chmod 600 phone-a.join" in text
    assert "--device-class phone" in text and "--battery termux" in text


# ------------------------------------------------------------------ the unzipped tree


def _run_isolated(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    # -E -s: ignore PYTHONPATH and the user site; the current directory stays first on the path,
    # as when a phone runs ``python -m mdc.worker`` inside the unzipped folder.
    return subprocess.run(
        [sys.executable, "-E", "-s", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def _from_tree(module: str, *argv: str) -> str:
    """Code that checks ``mdc`` comes from the current directory, then runs ``module`` as -m."""
    return (
        "import os, runpy, sys\n"
        "import mdc\n"
        "assert os.path.dirname(os.path.dirname(os.path.abspath(mdc.__file__))) == os.getcwd(), "
        "mdc.__file__\n"
        f"sys.argv = [{module!r}, *{list(argv)!r}]\n"
        f"runpy.run_module({module!r}, run_name='__main__', alter_sys=True)\n"
    )


def test_unzipped_worker_imports_no_laptop_modules(unzipped: Path) -> None:
    probe = (
        "import os, sys\n"
        "import mdc.worker.__main__, mdc.worker.worker, mdc.cli\n"
        "assert os.path.abspath(mdc.__file__).startswith(os.getcwd()), mdc.__file__\n"
        "laptop = {'yaml', 'PIL', 'cryptography'}\n"
        "bad = sorted(m for m in sys.modules if m.split('.')[0] in laptop"
        " or m.startswith(('mdc.coordinator', 'mdc.dashboard')))\n"
        "print('BAD', bad)\n"
    )
    result = _run_isolated(unzipped, "-c", probe)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "BAD []"


def test_unzipped_tree_runs_the_worker_cli_and_check_hash(unzipped: Path) -> None:
    help_out = _run_isolated(unzipped, "-c", _from_tree("mdc.worker", "--help"))
    assert help_out.returncode == 0, help_out.stderr
    assert "--join-file" in help_out.stdout
    check = _run_isolated(unzipped, "-c", _from_tree("mdc.cli", "reference", "--check-hash"))
    assert check.returncode == 0, check.stdout + check.stderr
    assert check.stdout.startswith("MATCH ")


# ------------------------------------------------------------------ the phone menu


class Phone:
    """The unzipped worker with stand-ins for the Termux commands."""

    def __init__(self, tree: Path, tmp: Path) -> None:
        self.tree, self.home, self.bin = tree, tmp / "home", tmp / "bin"
        self.clipboard, self.calls = tmp / "clipboard", tmp / "calls"
        self.home.mkdir()
        self.bin.mkdir()
        self.calls.touch()
        self._command("termux-clipboard-get", f'cat "{self.clipboard}"')
        self._command("termux-clipboard-set", f'printf %s "$1" >"{self.clipboard}"')
        for name in ("termux-wake-lock", "termux-wake-unlock"):
            self._command(name, f'echo {name} >>"{self.calls}"')
        # A worker start is only recorded; every other python call is real.
        self._command(
            "python",
            f'if [ "$1 $2" = "-m mdc.worker" ]; then echo "$@" >>"{self.calls}"; exit 0; fi\n'
            f'exec "{sys.executable}" -E -s "$@"',
        )

    def _command(self, name: str, body: str) -> None:
        path = self.bin / name
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)

    def menu(self, keys: str, *args: str) -> subprocess.CompletedProcess[str]:
        env = {"HOME": str(self.home), "PATH": f"{self.bin}:/usr/bin:/bin", "TERM": "dumb"}
        return subprocess.run(
            ["/bin/sh", str(self.tree / "scripts/termux_menu.sh"), *args],
            input=keys,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )


@pytest.fixture
def phone(unzipped: Path, tmp_path_factory: pytest.TempPathFactory) -> Phone:
    return Phone(unzipped, tmp_path_factory.mktemp("phone"))


def test_menu_adds_the_phone_and_protects_the_code(phone: Phone) -> None:
    code = _fake_join_code()
    phone.clipboard.write_text(code)
    result = phone.menu("2\n\n\n5\n")
    saved = phone.home / ".mdc-worker/phone.join"
    assert result.returncode == 0 and 'now "phone-a"' in result.stdout, result.stderr
    assert saved.read_text().strip() == code and saved.stat().st_mode & 0o777 == 0o600
    assert phone.clipboard.read_text() == ""
    assert code not in result.stdout + result.stderr
    # Something else in the clipboard is refused, not shown, and the working code stays.
    phone.clipboard.write_text("my private note")
    result = phone.menu("2\n\n\n5\n")
    assert "not a join code" in result.stdout and "private note" not in result.stdout
    assert saved.read_text().strip() == code and phone.clipboard.read_text() == "my private note"


def test_button_connects_at_once_with_the_saved_address(phone: Phone) -> None:
    phone.clipboard.write_text(_fake_join_code())
    phone.menu("2\n\n\n3\nnot an address\n\n3\n192.168.0.10\n\n5\n")
    assert phone.menu("\n5\n", "connect").returncode == 0
    saved = phone.home / ".mdc-worker/phone.join"
    assert phone.calls.read_text().splitlines() == [
        "termux-wake-lock",
        f"-m mdc.worker --join-file {saved} --device-class phone --battery auto"
        " --coordinator 192.168.0.10:50010",
        "termux-wake-unlock",
    ]


def test_a_second_tap_replaces_the_running_worker(phone: Phone) -> None:
    phone.clipboard.write_text(_fake_join_code())
    phone.menu("2\n\n\n5\n")
    saved = phone.home / ".mdc-worker/phone.join"
    sleeper = [sys.executable, "-c", "import time; time.sleep(60)", "mdc.worker", "--join-file"]
    with (
        subprocess.Popen([*sleeper, str(saved)]) as first,
        subprocess.Popen([*sleeper, "other.join"]) as other,
    ):
        try:
            result = phone.menu("\n5\n", "connect")
            assert "already running" in result.stdout
            assert first.wait(10) != 0
            assert other.poll() is None  # another device's worker is left alone
        finally:
            first.kill()
            other.kill()
    assert phone.calls.read_text().count("mdc.worker") == 1


def test_menu_uses_a_join_file_copied_by_hand(phone: Phone) -> None:
    assert "Add this phone first" in phone.menu("1\n\n5\n").stdout
    assert "mdc.worker" not in phone.calls.read_text()
    by_hand = phone.tree / "phone-a.join"
    by_hand.write_text(_fake_join_code())
    by_hand.chmod(0o600)
    shown = phone.menu("1\n\n5\n").stdout
    by_hand.unlink()  # the unzipped tree is shared by the tests of this file
    assert "Phone:   phone-a" in shown
    assert f"--join-file {by_hand} " in phone.calls.read_text()


def test_install_creates_a_private_button(phone: Phone) -> None:
    assert phone.menu("", "install").returncode == 0
    button = phone.home / ".shortcuts/TESAR"
    assert button.stat().st_mode & 0o777 == 0o700
    assert button.parent.stat().st_mode & 0o777 == 0o700
    assert button.read_text().endswith(f'"{phone.tree}/scripts/termux_menu.sh" connect\n')
    assert phone.menu("", "nonsense").returncode == 2
