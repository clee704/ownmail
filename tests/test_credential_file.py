"""The encrypted credential file: what it stores, protects and refuses."""

import base64
import getpass
import json
import os
import stat
import subprocess
import sys
import threading
import warnings
from contextlib import suppress
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import keyring
import pytest
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
from google.oauth2.credentials import Credentials
from keyring.backend import KeyringBackend
from keyring.backends.fail import Keyring as NoKeyring

from ownmail import attachment_text, cli, credential_file, pdf_export, sanitizer
from ownmail.credential_file import CredentialFile, CredentialFileError
from ownmail.keychain import KeychainStorage
from ownmail.providers import cleanup_auth

ACCOUNT = "reader@example.org"
PRODUCTION_SCRYPT = dict(credential_file.SCRYPT)
DAMAGED = "^[^,]* is damaged"  # Without the hint that the passphrase may be wrong


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """Use a cheap key derivation, a temporary home and no real keychain."""
    monkeypatch.setitem(credential_file.SCRYPT, "n", 16)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv(credential_file.PASSPHRASE, "correct horse")
    monkeypatch.delenv(credential_file.PASSPHRASE_FILE, raising=False)
    monkeypatch.setattr(sys, "stdin", MagicMock(isatty=lambda: False))
    before = keyring.get_keyring()
    keyring.set_keyring(NoKeyring())
    yield
    keyring.set_keyring(before)


@pytest.fixture
def path():
    return credential_file.default_path()


def test_every_kind_of_secret_survives_a_restart(path):
    credential_file.use_credential_file()
    client = json.dumps({"installed": {"client_id": "client"}})
    token = Credentials(
        "access", refresh_token="refresh", token_uri="https://t.example", client_id="c", client_secret="s"
    )
    expiry = datetime.now(timezone.utc) + timedelta(hours=1)
    cleanup = Credentials(
        "cleanup-access", "cleanup-refresh", None, "https://t.example", "c", "s", ["scope"], granted_scopes=["scope"]
    )
    cleanup.expiry = expiry.replace(tzinfo=None)
    storage = KeychainStorage()
    storage.save_client_credentials("gmail", client)
    storage.save_gmail_token(ACCOUNT, token)
    storage.save_gmail_cleanup_token(ACCOUNT, cleanup)
    storage.save_imap_password(ACCOUNT, "app password", "imap.example.org", 993)
    stored = path.read_text()
    for secret in ("access", "refresh", "client_id", "app password", ACCOUNT, "correct horse"):
        assert secret not in stored

    credential_file.use_credential_file()  # Forgets the key, as a new process does
    assert storage.load_client_credentials("gmail") == client
    fields = ("token", "refresh_token", "token_uri", "client_id", "client_secret")
    for saved, loaded in (
        (token, storage.load_gmail_token(ACCOUNT)),
        (cleanup, storage.load_gmail_cleanup_token(ACCOUNT)),
    ):
        assert [getattr(loaded, name) for name in fields] == [getattr(saved, name) for name in fields]
    assert (loaded.expiry, loaded.granted_scopes) == (cleanup.expiry, ["scope"])
    assert storage.load_imap_password(ACCOUNT, "imap.example.org", 993) == "app password"
    storage.delete_imap_password(ACCOUNT)
    storage.delete_imap_password(ACCOUNT)
    assert storage.load_imap_password(ACCOUNT, "imap.example.org", 993) is None
    assert storage.load_client_credentials("gmail") == client

    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_each_write_uses_a_new_nonce(path):
    store = CredentialFile(path)
    nonces = set()
    for _ in range(3):
        store.set_password("s", "u", "same")
        nonces.add(json.loads(path.read_text())["nonce"])
    assert len(nonces) == 3


def test_a_wrong_passphrase_never_replaces_the_file(path, monkeypatch):
    CredentialFile(path).set_password("s", "u", "secret")
    before = path.read_bytes()
    monkeypatch.setenv(credential_file.PASSPHRASE, "wrong")
    other = CredentialFile(path)
    for use in (lambda: other.get_password("s", "u"), lambda: other.set_password("s", "v", "x")):
        with pytest.raises(CredentialFileError, match="passphrase is wrong"):
            use()
    assert path.read_bytes() == before
    monkeypatch.setenv(credential_file.PASSPHRASE, "correct horse")
    assert other.get_password("s", "u") == "secret"  # A failed attempt is not remembered


@pytest.mark.parametrize(
    "change,message",
    [
        ({"version": 2}, "cannot read"),
        ({"n": 2**18}, DAMAGED),
        ({"n": "16"}, DAMAGED),
        ({"p": 0}, DAMAGED),
        ({"p": 4}, "wrong, or"),
        ({"n": 8}, "weaker settings .* delete it and run 'ownmail setup'"),
        ({"r": 4}, "weaker settings"),
        ({"p": 2}, "weaker settings"),
        ({"salt": "AAAA"}, "wrong, or"),
        ({"nonce": "!"}, DAMAGED),
        ({"data": "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"}, "wrong, or"),
    ],
)
def test_a_changed_file_is_refused(path, change, message):
    CredentialFile(path).set_password("s", "u", "secret")
    path.write_text(json.dumps(json.loads(path.read_text()) | change))
    with pytest.raises(CredentialFileError, match=message):
        CredentialFile(path).get_password("s", "u")


@pytest.mark.parametrize(
    "content", ["", "[]", "{}", "\ufffd", "[" * 200_000], ids=["empty", "list", "object", "text", "deep"]
)
def test_a_file_of_another_kind_is_refused(path, content):
    path.parent.mkdir(parents=True)
    path.write_text(content)
    path.chmod(0o600)
    with pytest.raises(CredentialFileError, match=DAMAGED):
        CredentialFile(path).get_password("s", "u")


def test_a_directory_in_its_place_is_refused(path):
    path.mkdir(parents=True)
    for use in (lambda s: s.get_password("s", "u"), lambda s: s.set_password("s", "u", "x")):
        with pytest.raises(CredentialFileError, match="Cannot open .*: Is a directory"):
            use(CredentialFile(path))


def test_the_file_has_the_documented_format(path, monkeypatch):
    """doc-13: AES-256-GCM, scrypt with N=2^15, r=8 and p=3, and authenticated settings."""
    monkeypatch.setattr(credential_file, "SCRYPT", PRODUCTION_SCRYPT)
    CredentialFile(path).set_password("s", "u", "secret")
    document = json.loads(path.read_text())
    salt, nonce, data = (base64.b64decode(document.pop(name)) for name in ("salt", "nonce", "data"))
    assert document == {"version": 1, "n": 2**15, "r": 8, "p": 3}
    assert (len(salt), len(nonce)) == (16, 12)
    key = Scrypt(salt=salt, length=32, n=2**15, r=8, p=3).derive(b"correct horse")
    settings = json.dumps(document | {"salt": base64.b64encode(salt).decode()}, sort_keys=True).encode()
    assert json.loads(AESGCM(key).decrypt(nonce, data, settings)) == {"s": {"u": "secret"}}
    with pytest.raises(InvalidTag):
        AESGCM(key).decrypt(nonce, data, None)


def test_a_pipe_in_its_place_does_not_block(path):
    path.parent.mkdir(parents=True)
    os.mkfifo(path, 0o600)
    with pytest.raises(CredentialFileError, match=DAMAGED):
        CredentialFile(path).get_password("s", "u")


def test_a_strict_umask_leaves_the_file_readable(path):
    path.parent.mkdir(parents=True)  # With this umask, pytest could not delete the folder
    before = os.umask(0o477)
    try:
        CredentialFile(path).set_password("s", "u", "secret")
    finally:
        os.umask(before)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_an_existing_directory_becomes_private(path):
    path.parent.mkdir(parents=True, mode=0o755)
    CredentialFile(path).set_password("s", "u", "secret")
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


@pytest.mark.parametrize("mode", [0o640, 0o604])
def test_a_file_that_others_can_open_is_refused(path, mode):
    CredentialFile(path).set_password("s", "u", "secret")
    path.chmod(mode)
    with pytest.raises(CredentialFileError, match="chmod 600"):
        CredentialFile(path).get_password("s", "u")
    path.chmod(0o600)
    with patch("os.getuid", return_value=os.getuid() + 1), pytest.raises(CredentialFileError, match="another user"):
        CredentialFile(path).get_password("s", "u")
    target = path.rename(path.with_name("elsewhere"))
    path.symlink_to(target)
    with pytest.raises(CredentialFileError, match="Cannot open"):
        CredentialFile(path).get_password("s", "u")


def test_a_failed_write_keeps_the_old_file(path):
    store = CredentialFile(path)
    store.set_password("s", "u", "old")
    with patch("os.replace", side_effect=OSError(28, "No space left on device")):
        with pytest.raises(CredentialFileError, match="No space left"):
            store.set_password("s", "u", "new")
    assert store.get_password("s", "u") == "old"
    assert {entry.name for entry in path.parent.iterdir()} == {"credentials", "credentials.lock"}


def test_simultaneous_writers_keep_each_other_s_secrets(path):
    stores = [CredentialFile(path) for _ in range(6)]  # Each has its own lock, as a process does
    threads = [threading.Thread(target=s.set_password, args=("s", f"u{i}", str(i))) for i, s in enumerate(stores)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert [CredentialFile(path).get_password("s", f"u{i}") for i in range(6)] == list("012345")


def test_a_lock_that_is_never_released_is_reported(path, monkeypatch):
    monkeypatch.setattr(credential_file, "LOCK_SECONDS", 0)
    path.parent.mkdir(parents=True)
    with credential_file.ProcessLock(path.with_name("credentials.lock")):
        with pytest.raises(CredentialFileError, match="keeps .* locked"):
            CredentialFile(path).set_password("s", "u", "x")


class TestPassphrase:
    def read(self, new=False):
        return credential_file._read_passphrase(credential_file.default_path(), new)

    def test_file_comes_before_variable_and_prompt(self, tmp_path, monkeypatch):
        source = tmp_path / "passphrase"
        source.write_text(" from file \n")
        source.chmod(0o600)
        monkeypatch.setenv(credential_file.PASSPHRASE_FILE, str(source))
        monkeypatch.setattr(sys, "stdin", MagicMock(isatty=lambda: True))
        with patch("getpass.getpass", return_value="from prompt"):
            assert self.read() == " from file "
            monkeypatch.delenv(credential_file.PASSPHRASE_FILE)
            assert self.read() == "correct horse"
            monkeypatch.delenv(credential_file.PASSPHRASE)
            assert self.read() == "from prompt"

    @pytest.fixture
    def readable(self, tmp_path, monkeypatch):
        """A passphrase file that the group can read, behind a link."""
        source = tmp_path / "source"
        source.write_text("from file\n")
        source.chmod(0o640)
        link = tmp_path / "passphrase"
        link.symlink_to(source)
        monkeypatch.setenv(credential_file.PASSPHRASE_FILE, str(link))
        return source

    @pytest.mark.skipif(os.name == "nt", reason="Windows has no such modes")
    @pytest.mark.parametrize("mode", [0o640, 0o604, 0o444])
    def test_a_file_that_others_can_read_is_refused(self, readable, monkeypatch, mode):
        readable.chmod(mode)
        monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(readable.parent / "other"))
        with pytest.raises(CredentialFileError, match=f"chmod 600 {readable.resolve()}$"):
            self.read()
        readable.chmod(0o400)
        assert self.read() == "from file"

    @pytest.mark.skipif(os.name == "nt", reason="Windows has no such modes")
    def test_a_systemd_credential_is_accepted(self, readable, monkeypatch):
        """systemd gives access with an access list, which shows as mode 0440."""
        monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(readable.parent))
        assert self.read() == "from file"
        monkeypatch.chdir(readable.parent)
        monkeypatch.setenv("CREDENTIALS_DIRECTORY", ".")
        with pytest.raises(CredentialFileError, match="chmod 600"):
            self.read()

    @pytest.mark.skipif(os.name == "nt", reason="Windows has no such modes")
    @pytest.mark.parametrize("error", [PermissionError, RuntimeError])
    def test_an_unusable_systemd_folder_changes_nothing(self, readable, monkeypatch, error):
        resolve = Path.resolve

        def fail(path, *args, **kwargs):
            if path.name == "unusable":
                raise error
            return resolve(path, *args, **kwargs)

        monkeypatch.setattr(Path, "resolve", fail)
        monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(readable.parent / "unusable"))
        with pytest.raises(CredentialFileError, match="chmod 600"):
            self.read()
        readable.chmod(0o600)
        assert self.read() == "from file"

    @pytest.mark.skipif(not os.path.isdir("/dev/fd"), reason="Needs /dev/fd")
    def test_a_pipe_is_accepted(self, monkeypatch):
        reader, writer = os.pipe()
        try:
            os.write(writer, b"from pipe\n")
            os.close(writer)
            monkeypatch.setenv(credential_file.PASSPHRASE_FILE, f"/dev/fd/{reader}")
            assert self.read() == "from pipe"
        finally:
            os.close(reader)

    def test_an_unreadable_file_does_not_fall_back(self, tmp_path, monkeypatch):
        monkeypatch.setenv(credential_file.PASSPHRASE_FILE, str(tmp_path / "missing"))
        with pytest.raises(CredentialFileError, match="No such file"):
            self.read()

    def test_a_new_passphrase_is_repeated(self, monkeypatch):
        monkeypatch.delenv(credential_file.PASSPHRASE)
        monkeypatch.setattr(sys, "stdin", MagicMock(isatty=lambda: True))
        with patch("getpass.getpass", side_effect=["one", "two"]), pytest.raises(CredentialFileError, match="differ"):
            self.read(new=True)

    def test_a_terminal_that_shows_the_passphrase_is_refused(self, monkeypatch):
        monkeypatch.delenv(credential_file.PASSPHRASE)
        monkeypatch.setattr(sys, "stdin", MagicMock(isatty=lambda: True))

        def visible(_):
            warnings.warn("Can not control echo", getpass.GetPassWarning, stacklevel=1)
            return "seen"

        with patch("getpass.getpass", visible), pytest.raises(CredentialFileError, match="cannot hide"):
            self.read()

    def test_an_empty_path_does_not_fall_back(self, monkeypatch):
        monkeypatch.setenv(credential_file.PASSPHRASE_FILE, "")
        with pytest.raises(CredentialFileError, match=credential_file.PASSPHRASE_FILE):
            self.read()

    def test_a_closed_input_names_the_choices(self, monkeypatch):
        monkeypatch.delenv(credential_file.PASSPHRASE)
        monkeypatch.setattr(sys, "stdin", None)
        with pytest.raises(CredentialFileError, match="No passphrase"):
            self.read()

    def test_an_empty_passphrase_is_refused(self, monkeypatch):
        monkeypatch.setenv(credential_file.PASSPHRASE, "")
        with pytest.raises(CredentialFileError, match="The passphrase is empty"):
            self.read()

    def test_a_passphrase_that_is_not_text_is_refused(self, monkeypatch):
        monkeypatch.setenv(credential_file.PASSPHRASE, "inv\udcffented")
        with pytest.raises(CredentialFileError, match="not UTF-8"):
            self.read()

    def test_the_prompt_comes_before_the_lock(self, monkeypatch):
        path = credential_file.default_path()
        CredentialFile(path).set_password("s", "u", "secret")
        monkeypatch.delenv(credential_file.PASSPHRASE)
        monkeypatch.setattr(sys, "stdin", MagicMock(isatty=lambda: True))

        def answer(_):
            with credential_file.ProcessLock(path.with_name("credentials.lock")):
                return "correct horse"

        with patch("getpass.getpass", side_effect=answer) as prompt:
            CredentialFile(path).set_password("s", "v", "x")
            CredentialFile(path).delete_password("s", "v")
        assert prompt.call_count == 2

    def test_a_run_without_a_passphrase_names_the_choices(self, monkeypatch):
        monkeypatch.delenv(credential_file.PASSPHRASE)
        with pytest.raises(CredentialFileError, match="OWNMAIL_PASSPHRASE_FILE .* OWNMAIL_PASSPHRASE,"):
            self.read()

    def test_a_server_thread_never_prompts(self, monkeypatch):
        monkeypatch.delenv(credential_file.PASSPHRASE)
        monkeypatch.setattr(sys, "stdin", MagicMock(isatty=lambda: True))
        errors = []

        def request():
            try:
                self.read()
            except CredentialFileError as e:
                errors.append(e)

        with patch("getpass.getpass") as prompt:
            thread = threading.Thread(target=request)
            thread.start()
            thread.join()
        assert errors and not prompt.called


def test_keyring_never_chooses_the_file_by_itself():
    assert CredentialFile not in set(KeyringBackend.get_viable_backends())


def run_cli(tmp_path, monkeypatch, config, *arguments):
    (tmp_path / "config.yaml").write_text(config)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["ownmail", *arguments])
    cli.main()


def test_config_turns_the_file_on(tmp_path, monkeypatch):
    run_cli(tmp_path, monkeypatch, "archive_root: archive\n", "sources", "list")
    assert isinstance(keyring.get_keyring(), NoKeyring)
    run_cli(tmp_path, monkeypatch, "archive_root: archive\ncredential_store: file\n", "sources", "list")
    assert isinstance(keyring.get_keyring(), CredentialFile)
    assert keyring.get_keyring().path == tmp_path / "config" / "ownmail" / "credentials"


@pytest.mark.parametrize("command", [("sources", "list"), ("setup",)], ids=["sources", "setup"])
def test_config_refuses_an_unknown_store(tmp_path, monkeypatch, capsys, command):
    with patch("builtins.input", side_effect=AssertionError("asked before checking")), pytest.raises(SystemExit):
        run_cli(tmp_path, monkeypatch, "archive_root: archive\ncredential_store: plain\n", *command)
    assert "credential_store must be one of: keychain, file" in capsys.readouterr().out


def test_setup_without_a_keychain_names_the_setting(tmp_path, monkeypatch, capsys):
    with (
        patch("builtins.input", side_effect=AssertionError("asked before checking")),
        pytest.raises(SystemExit) as exit,
    ):
        run_cli(tmp_path, monkeypatch, "archive_root: archive\n", "setup")
    assert exit.value.code == 1
    assert "credential_store: file" in capsys.readouterr().out


@pytest.mark.parametrize("store,hint", [("file", "OWNMAIL_PASSPHRASE_FILE"), ("keychain", "credential_store: file")])
@pytest.mark.parametrize("command", ["authorize-cleanup", "cleanup", "cleanup --apply"])
def test_cleanup_commands_say_how_to_make_credentials_available(
    path, tmp_path, monkeypatch, capsys, store, hint, command
):
    CredentialFile(path).set_password("s", "u", "x")
    monkeypatch.delenv(credential_file.PASSPHRASE)
    (tmp_path / "archive").mkdir()
    config = f"""
archive_root: archive
credential_store: {store}
sources:
  - {{name: work, type: gmail_api, account: {ACCOUNT}, auth: {{secret_ref: "keychain:oauth-token/{ACCOUNT}"}}}}
"""
    name, *options = command.split()
    with pytest.raises(SystemExit) as exit:
        run_cli(tmp_path, monkeypatch, config, name, "--source", "work", *options)
    assert exit.value.code == 1
    assert hint in capsys.readouterr().out


def test_cleanup_reports_a_missing_passphrase(path, monkeypatch):
    credential_file.use_credential_file()
    KeychainStorage().save_imap_password(ACCOUNT, "x", "imap.example.org", 993)
    monkeypatch.delenv(credential_file.PASSPHRASE)
    credential_file.use_credential_file()
    provider = MagicMock(account=ACCOUNT, _keychain=KeychainStorage())
    expiry = datetime.now(timezone.utc) + timedelta(hours=1)
    creds = Credentials("t", "r", None, "https://t.example", "c", "s", ["scope"], granted_scopes=["scope"])
    creds.expiry = expiry.replace(tzinfo=None)
    refreshed = MagicMock(valid=False)
    refreshed.refresh = lambda _: refreshed.configure_mock(valid=True, token="new")
    failing_save = MagicMock(account=ACCOUNT)
    failing_save._keychain.load_gmail_cleanup_token.return_value = refreshed
    failing_save._keychain.save_gmail_cleanup_token.side_effect = CredentialFileError("No passphrase")
    with patch.object(cleanup_auth, "_validate_credentials"), patch.object(cleanup_auth, "_service_for_account"):
        for use in (
            lambda: cleanup_auth.authorize(provider),
            lambda: cleanup_auth.authenticate(provider),
            lambda: cleanup_auth.authenticate(failing_save),
            lambda: KeychainStorage().save_gmail_cleanup_token(ACCOUNT, creds),
        ):
            with pytest.raises(CredentialFileError, match="No passphrase"):
                use()


def test_helper_processes_do_not_get_the_passphrase(tmp_path, monkeypatch):
    monkeypatch.setenv(credential_file.PASSPHRASE_FILE, "/run/secrets/ownmail")
    monkeypatch.setattr(sanitizer, "_SANITIZER_DIR", str(tmp_path))
    for name in ("package.json", "package-lock.json"):
        (tmp_path / name).write_text("{}")
    environments = []

    def record(*args, **kwargs):
        environments.append(kwargs["env"])
        raise OSError("not started")

    monkeypatch.setattr(subprocess, "Popen", record)
    monkeypatch.setattr(subprocess, "run", record)
    for start in (
        lambda: sanitizer.HtmlSanitizer()._install("npm", {"dependencies": {"example": "^1.0.0"}}),
        sanitizer.HtmlSanitizer().start,
        lambda: pdf_export._run_renderer("node", timeout=1),
        attachment_text.AttachmentReader()._worker,
    ):
        with (
            patch.object(sanitizer.HtmlSanitizer, "_ensure_deps", return_value=True),
            patch.object(sanitizer.HtmlSanitizer, "is_node_available", return_value=True),
            suppress(OSError),
        ):
            start()
    assert len(environments) == 4
    for environment in environments:
        assert not any(name.startswith("OWNMAIL_PASSPHRASE") for name in environment)
        assert environment["PATH"] == os.environ["PATH"]
