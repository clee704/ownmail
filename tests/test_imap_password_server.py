"""A stored IMAP password goes only to the server that it was saved for."""

import imaplib
import json
from unittest.mock import MagicMock

import keyring
import pytest
from keyring.backend import KeyringBackend
from keyring.errors import KeyringError, PasswordDeleteError

from ownmail import cli, credential_file
from ownmail.archive import EmailArchive
from ownmail.config import get_sources, load_config, validate_config
from ownmail.keychain import KeychainStorage, PasswordNotForServer
from ownmail.providers.imap import ImapProvider

ACCOUNT = "alice@example.com"
OLD_ENTRY = f"imap-password/{ACCOUNT}"
ENTRY = f"imap-password-by-server/{ACCOUNT}"
HOME = ("imap.example.com", 993)
OTHER = ("imap.other.test", 993)


class MemoryKeychain(KeyringBackend):
    priority = 0

    def __init__(self):
        self.entries = {}

    def get_password(self, service, username):
        return self.entries.get(username)

    def set_password(self, service, username, password):
        self.entries[username] = password

    def delete_password(self, service, username):
        if self.entries.pop(username, None) is None:
            raise PasswordDeleteError


@pytest.fixture(params=["keychain", "file"])
def store(request, tmp_path, monkeypatch):
    monkeypatch.setitem(credential_file.SCRYPT, "n", 16)
    monkeypatch.setenv(credential_file.PASSPHRASE, "correct horse")
    monkeypatch.delenv(credential_file.PASSPHRASE_FILE, raising=False)
    path = tmp_path / "private" / "credentials"
    backend = MemoryKeychain() if request.param == "keychain" else credential_file.CredentialFile(path)
    before = keyring.get_keyring()
    keyring.set_keyring(backend)
    yield backend
    keyring.set_keyring(before)


@pytest.fixture
def storage(store):
    return KeychainStorage()


@pytest.fixture
def server(monkeypatch):
    """Stand in for every mail server; `logins` lists where each password went."""
    fake = MagicMock(logins=[], reject=False)

    def connect(host, port, **_):
        def login(account, password):
            fake.logins.append((host, port, password))
            if fake.reject:
                raise imaplib.IMAP4.error("[AUTHENTICATIONFAILED] Invalid credentials")

        return MagicMock(login=login)

    monkeypatch.setattr("ownmail.providers.imap.Connection", connect)
    return fake


def sign_in(storage, address):
    host, port = address
    ImapProvider(ACCOUNT, storage, host=host, port=port).authenticate()


@pytest.mark.parametrize("address", [OTHER, ("imap.example.com", 1993), ("imap.example.com.other.test", 993)])
def test_another_server_gets_no_password(storage, server, address):
    storage.save_imap_password(ACCOUNT, "s3cret", *HOME)
    with pytest.raises(PasswordNotForServer) as error:
        sign_in(storage, address)
    assert server.logins == []
    for part in (ACCOUNT, "imap.example.com:993", f"{address[0]}:{address[1]}", "ownmail setup"):
        assert part in str(error.value)
    assert "s3cret" not in str(error.value)


@pytest.mark.parametrize("address", [HOME, ("IMAP.Example.com", 993), ("imap.example.com.", 993)])
def test_spelling_does_not_make_another_server(storage, address):
    storage.save_imap_password(ACCOUNT, "s3cret", *HOME)
    assert storage.load_imap_password(ACCOUNT, *address) == "s3cret"


def test_an_old_password_is_tied_to_the_server_that_accepts_it(store, storage, server):
    store.set_password("ownmail", OLD_ENTRY, "s3cret")
    sign_in(storage, HOME)
    with pytest.raises(PasswordNotForServer):
        sign_in(storage, OTHER)
    sign_in(storage, HOME)
    assert server.logins == [(*HOME, "s3cret")] * 2
    # An earlier version of ownmail reads this entry
    assert store.get_password("ownmail", OLD_ENTRY) == "s3cret"


def test_a_server_that_rejects_an_old_password_is_not_recorded(store, storage, server):
    store.set_password("ownmail", OLD_ENTRY, "s3cret")
    server.reject = True
    with pytest.raises(RuntimeError, match="Authentication failed"):
        sign_in(storage, OTHER)
    server.reject = False
    sign_in(storage, HOME)
    with pytest.raises(PasswordNotForServer):
        sign_in(storage, OTHER)


def test_a_sign_in_survives_a_store_that_cannot_record_the_server(store, storage, server, monkeypatch, capsys):
    store.set_password("ownmail", OLD_ENTRY, "s3cret")
    monkeypatch.setattr(store, "set_password", MagicMock(side_effect=KeyringError("about s3cret")))
    sign_in(storage, HOME)
    output = capsys.readouterr().out
    assert "Could not record the server" in output and "Connected to" in output
    assert "s3cret" not in output


def test_a_late_sign_in_does_not_replace_what_setup_saved(store, storage):
    store.set_password("ownmail", OLD_ENTRY, "old")
    storage.save_imap_password(ACCOUNT, "new", *OTHER)
    storage.tie_imap_password(ACCOUNT, "old", *HOME)
    assert storage.load_imap_password(ACCOUNT, *OTHER) == "new"
    with pytest.raises(PasswordNotForServer):
        storage.load_imap_password(ACCOUNT, *HOME)


def test_one_account_keeps_a_password_for_each_server(store, storage):
    storage.save_imap_password(ACCOUNT, "first", *HOME)
    storage.save_imap_password(ACCOUNT, "second", *OTHER)
    assert storage.load_imap_password(ACCOUNT, *HOME) == "first"
    assert storage.load_imap_password(ACCOUNT, *OTHER) == "second"
    assert store.get_password("ownmail", OLD_ENTRY) == "second"


@pytest.mark.parametrize("completed", [0, 1])
def test_an_interrupted_save_never_combines_a_password_with_the_wrong_server(store, storage, monkeypatch, completed):
    storage.save_imap_password(ACCOUNT, "old", *HOME)
    writes = [store.set_password] * completed

    def write(*args):
        if not writes:
            raise KeyboardInterrupt
        writes.pop()(*args)

    monkeypatch.setattr(store, "set_password", write)
    with pytest.raises(KeyboardInterrupt):
        storage.save_imap_password(ACCOUNT, "new", *OTHER)
    assert storage.load_imap_password(ACCOUNT, *HOME) == "old"
    if completed:
        assert storage.load_imap_password(ACCOUNT, *OTHER) == "new"
    else:
        with pytest.raises(PasswordNotForServer):
            storage.load_imap_password(ACCOUNT, *OTHER)


@pytest.mark.parametrize("damaged", ["s3cret", '["s3cret"]', '{"imap.example.com:993": ["s3cret"]}'])
def test_a_damaged_entry_is_refused_until_setup_replaces_it(store, storage, damaged):
    store.set_password("ownmail", OLD_ENTRY, "s3cret")
    store.set_password("ownmail", ENTRY, damaged)
    with pytest.raises(PasswordNotForServer, match="damaged. Run 'ownmail setup'") as error:
        storage.load_imap_password(ACCOUNT, *HOME)
    assert "s3cret" not in str(error.value)
    assert error.value.__context__ is None  # A JSON error holds the whole text
    storage.save_imap_password(ACCOUNT, "new", *HOME)
    assert storage.load_imap_password(ACCOUNT, *HOME) == "new"


def test_delete_leaves_no_copy(store, storage):
    storage.save_imap_password(ACCOUNT, "s3cret", *HOME)
    storage.delete_imap_password(ACCOUNT)
    storage.delete_imap_password(ACCOUNT)
    assert store.get_password("ownmail", OLD_ENTRY) is None
    assert store.get_password("ownmail", ENTRY) is None


def source(name, address, account=ACCOUNT):
    return {"name": name, "type": "imap", "account": account, "host": address[0], "port": address[1]}


def test_a_refused_source_does_not_stop_the_others(storage, server, tmp_path, monkeypatch, capsys):
    storage.save_imap_password(ACCOUNT, "s3cret", *HOME)
    archive = EmailArchive(tmp_path / "archive")
    backup = MagicMock(return_value={"success_count": 0, "error_count": 0, "interrupted": False})
    monkeypatch.setattr(archive, "backup", backup)
    assert cli.cmd_download(archive, {"sources": [source("moved", OTHER), source("home", HOME)]}) is False
    assert server.logins == [(*HOME, "s3cret")]
    assert "imap.other.test:993, so no password was sent" in capsys.readouterr().out


@pytest.mark.parametrize(
    "account, address, answers",
    [
        (ACCOUNT, ("imap.new.test", 1993), ["imap.new.test"]),
        ("alice@gmail.com", ("mail.proxy.test", 993), ["Mail.Proxy.test"]),
        ("alice@gmail.com", ("imap.gmail.com", 993), []),
    ],
)
def test_setup_saves_the_password_for_the_server_in_the_configuration(
    storage, server, tmp_path, monkeypatch, account, address, answers
):
    """The step that the refusal names makes the next download work."""
    storage.save_imap_password(account, "old", *HOME)
    config = {"sources": [source("mail", address, account)]}
    replies = iter([account, *answers, ""])
    monkeypatch.setattr("builtins.input", lambda _: next(replies))
    monkeypatch.setattr("getpass.getpass", lambda _: "new")
    monkeypatch.chdir(tmp_path)
    cli.cmd_setup(storage, config, None, method="imap")
    assert storage.load_imap_password(account, *address) == "new"
    assert not (tmp_path / "config.yaml").exists()  # An empty answer names the configured source


def test_setup_writes_a_configuration_without_a_secret(storage, server, tmp_path, monkeypatch):
    replies = iter([ACCOUNT, HOME[0], "", ""])
    monkeypatch.setattr("builtins.input", lambda _: next(replies))
    monkeypatch.setattr("getpass.getpass", lambda _: "s3cret")
    monkeypatch.chdir(tmp_path)
    cli.cmd_setup(storage, {}, None, method="imap")
    config = load_config(tmp_path / "config.yaml")
    assert validate_config(config) == []
    assert get_sources(config) == [{"name": ACCOUNT, "type": "imap", "host": HOME[0], "account": ACCOUNT}]
    assert "s3cret" not in json.dumps(config)
