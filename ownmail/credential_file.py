"""Credentials in one encrypted file, for servers without a system keychain.

A keyring backend that `credential_store: file` in config.yaml turns on, so the
rest of ownmail reads and writes secrets as it does with a system keychain. The
file protects copies of itself, such as backups. It does not protect against
someone who controls the account that runs ownmail and can read the passphrase.
"""

import base64
import getpass
import json
import os
import stat
import tempfile
import time
import warnings
from collections.abc import Callable
from contextlib import contextmanager, suppress
from pathlib import Path

import keyring
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
from keyring.backend import KeyringBackend
from keyring.errors import KeyringError, NoKeyringError, PasswordDeleteError

from ownmail.download_lock import LockHeld, ProcessLock
from ownmail.file_access import access_problem
from ownmail.terminal import at_terminal

PASSPHRASE = "OWNMAIL_PASSPHRASE"
PASSPHRASE_FILE = "OWNMAIL_PASSPHRASE_FILE"

VERSION = 1
SCRYPT = {"n": 2**15, "r": 8, "p": 3}
# Upper bounds for a file's own parameters, so a damaged one cannot exhaust memory
MAX_SCRYPT = {"n": 2**17, "r": 8, "p": 16}
LOCK_SECONDS = 10
# Refuse a link, and do not wait for the other end of a pipe
_OPEN_FLAGS = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)


class CredentialFileError(KeyringError):
    """The credential file cannot be used. Messages never contain a secret."""


# Errors that the user must see, because they say how to make credentials available
STORE_ERRORS = (CredentialFileError, NoKeyringError)


def default_path() -> Path:
    root = os.environ.get("XDG_CONFIG_HOME", "")
    return (Path(root) if os.path.isabs(root) else Path.home() / ".config") / "ownmail" / "credentials"


def use_credential_file(path: Path | None = None) -> None:
    """Make keyring calls in this process use the encrypted file."""
    keyring.set_keyring(CredentialFile(path or default_path()))


def helper_environment() -> dict[str, str]:
    """Return the environment for helpers that need no credentials, without the passphrase."""
    return {name: value for name, value in os.environ.items() if name not in (PASSPHRASE, PASSPHRASE_FILE)}


def _passphrase_file_problem(path: Path, status: os.stat_result) -> str | None:
    """Say why another user can read the passphrase, or return None."""
    if not stat.S_ISREG(status.st_mode):  # A pipe from a shell or a password manager leaves no copy to protect
        return None
    path = path.resolve()
    problem = access_problem(path, status, private=True)
    service = os.environ.get("CREDENTIALS_DIRECTORY", "")
    if problem and os.path.isabs(service):
        # systemd keeps this folder private. It gives a file of root to the service through
        # an access list, which looks like access for the group.
        with suppress(OSError, RuntimeError):
            if path.parent == Path(service).resolve():
                return None
    return problem


def _read_passphrase(path: Path, new: bool) -> str:
    """Read the passphrase from a file, a variable or a prompt, in that order."""
    if PASSPHRASE_FILE in os.environ:
        try:
            with open(os.environ[PASSPHRASE_FILE], encoding="utf-8") as file:
                problem = _passphrase_file_problem(Path(os.environ[PASSPHRASE_FILE]), os.fstat(file.fileno()))
                if problem:
                    raise CredentialFileError(problem)
                passphrase = file.read().rstrip("\r\n")
        except (OSError, UnicodeDecodeError) as e:
            raise CredentialFileError(
                f"Cannot read the file that {PASSPHRASE_FILE} names: {getattr(e, 'strerror', None) or 'not UTF-8 text'}"
            ) from None
    elif PASSPHRASE in os.environ:
        passphrase = os.environ[PASSPHRASE]
    elif at_terminal():
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)  # It would show what the user types
                passphrase = getpass.getpass(f"{'New passphrase' if new else 'Passphrase'} for {path}: ")
                repeated = getpass.getpass("Repeat the passphrase: ") if new else passphrase
        except getpass.GetPassWarning:
            raise CredentialFileError("This terminal cannot hide the passphrase. Use another way to give it.") from None
        if repeated != passphrase:
            raise CredentialFileError("The passphrases differ")
    else:
        raise CredentialFileError(
            f"No passphrase for {path}. Set {PASSPHRASE_FILE} to the path of a file that contains it, "
            f"set {PASSPHRASE}, or run ownmail in a terminal."
        )
    if not passphrase:
        raise CredentialFileError("The passphrase is empty")
    try:
        passphrase.encode()
    except UnicodeEncodeError:
        raise CredentialFileError("The passphrase is not UTF-8 text") from None
    return passphrase


def _header(document: dict) -> dict:
    """Return the part of the file that is readable without the passphrase, and authenticated with the data."""
    return {name: document[name] for name in ("version", *SCRYPT, "salt")}


class CredentialFile(KeyringBackend):
    """Every secret of one user in one AES-256-GCM encrypted file."""

    def __init__(self, path: Path):
        # The base class would take attributes from KEYRING_PROPERTY_ variables.
        self.path = path
        self._passphrase = None
        self._keys = {}

    # The base class has no priority, so keyring never chooses this backend by itself.

    def get_password(self, service: str, username: str) -> str | None:
        _, secrets = self._read()
        return secrets.get(service, {}).get(username)

    def set_password(self, service: str, username: str, password: str) -> None:
        self.change_password(service, username, lambda _: password)

    def change_password(self, service: str, username: str, change: Callable[[str | None], str | None]) -> None:
        """Replace a password with what change returns for it, while no other process can write the file.

        None leaves the file as it is.
        """
        if self._passphrase is None:  # Ask before taking the lock
            self._passphrase = _read_passphrase(self.path, new=not self.path.exists())
        with self._locked():
            header, secrets = self._read()
            passwords = secrets.setdefault(service, {})
            changed = change(passwords.get(username))
            if changed is not None:
                passwords[username] = changed
                self._write(header, secrets)

    def delete_password(self, service: str, username: str) -> None:
        self._read()  # Asks for the passphrase before taking the lock
        with self._locked():
            header, secrets = self._read()
            if username not in secrets.get(service, {}):
                raise PasswordDeleteError("No such credential")
            del secrets[service][username]
            self._write(header, secrets)

    def _read(self) -> tuple[dict | None, dict]:
        """Return the file's header and secrets. A missing file holds none."""
        try:
            with open(self.path, "rb", opener=lambda path, flags: os.open(path, flags | _OPEN_FLAGS)) as file:
                status = os.fstat(file.fileno())
                raw = file.read() if stat.S_ISREG(status.st_mode) else b""
        except FileNotFoundError:
            return None, {}
        except OSError as e:
            raise CredentialFileError(f"Cannot open {self.path}: {e.strerror}") from None
        problem = access_problem(self.path, status, private=True)
        if problem:
            raise CredentialFileError(problem)
        try:
            document = json.loads(raw)
            if document["version"] != VERSION:
                raise CredentialFileError(f"This version of ownmail cannot read {self.path}")
            header = _header(document)
            if any(
                type(header[name]) is not int or not 0 < header[name] <= limit for name, limit in MAX_SCRYPT.items()
            ):
                raise ValueError("Unusable parameters")
            if any(header[name] < least for name, least in SCRYPT.items()):
                raise CredentialFileError(
                    f"{self.path} protects its passphrase with weaker settings than ownmail writes, so another program "
                    "wrote or changed it. Restore the file from a backup. If you have none, delete it and run "
                    "'ownmail setup' again for each account."
                )
            nonce, data = (base64.b64decode(document[name], validate=True) for name in ("nonce", "data"))
            key = self._key(header)
        except (ValueError, TypeError, KeyError, RecursionError):
            raise CredentialFileError(f"{self.path} is damaged") from None
        try:
            return header, json.loads(AESGCM(key).decrypt(nonce, data, self._authenticated(header)))
        except (InvalidTag, ValueError):
            self._passphrase = None
            self._keys.clear()
            raise CredentialFileError(f"The passphrase is wrong, or {self.path} is damaged") from None

    def _write(self, header: dict | None, secrets: dict) -> None:
        if header is None:
            header = {"version": VERSION, **SCRYPT, "salt": base64.b64encode(os.urandom(16)).decode()}
        nonce = os.urandom(12)
        data = AESGCM(self._key(header)).encrypt(nonce, json.dumps(secrets).encode(), self._authenticated(header))
        document = header | {"nonce": base64.b64encode(nonce).decode(), "data": base64.b64encode(data).decode()}
        try:
            descriptor, name = tempfile.mkstemp(dir=self.path.parent, prefix=".credentials-")
            try:
                os.chmod(name, 0o600)  # The umask can remove the owner's access
                with os.fdopen(descriptor, "w") as file:
                    json.dump(document, file)
                    file.flush()
                    os.fsync(file.fileno())
                os.replace(name, self.path)
            except BaseException:
                Path(name).unlink(missing_ok=True)
                raise
        except OSError as e:
            raise CredentialFileError(f"Cannot write {self.path}: {e.strerror}") from None

    @staticmethod
    def _authenticated(header: dict) -> bytes:
        return json.dumps(header, sort_keys=True).encode()

    def _key(self, header: dict) -> bytes:
        """Derive the key once per process, because that takes about a second by design."""
        if self._passphrase is None:
            self._passphrase = _read_passphrase(self.path, new=False)
        parameters = tuple(header[name] for name in ("salt", *SCRYPT))
        if parameters not in self._keys:
            salt, n, r, p = parameters
            scrypt = Scrypt(salt=base64.b64decode(salt, validate=True), length=32, n=n, r=r, p=p)
            self._keys[parameters] = scrypt.derive(self._passphrase.encode())
        return self._keys[parameters]

    @contextmanager
    def _locked(self):
        """Hold the file's lock, because a download and the web server can both save a token."""
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if stat.S_IMODE(self.path.parent.stat().st_mode) & 0o077:
                self.path.parent.chmod(0o700)  # Another user could hold the lock file
            lock = ProcessLock(self.path.with_name("credentials.lock"))
            deadline = time.monotonic() + LOCK_SECONDS
            while True:
                try:
                    lock.__enter__()
                    break
                except LockHeld:
                    if time.monotonic() > deadline:
                        raise CredentialFileError(f"Another process keeps {self.path} locked") from None
                    time.sleep(0.05)
        except OSError as e:
            raise CredentialFileError(f"Cannot write to {self.path.parent}: {e.strerror}") from None
        try:
            yield
        finally:
            lock.__exit__(None, None, None)
