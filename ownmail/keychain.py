"""Secure credential storage using the system keychain, or an encrypted file."""

import contextlib
import json
import threading
from collections.abc import Callable
from datetime import datetime, timezone

import keyring
from google.oauth2.credentials import Credentials
from keyring.backends.fail import Keyring as NoKeyring

from ownmail.credential_file import STORE_ERRORS, CredentialFile

# Service name for all ownmail credentials
SERVICE = "ownmail"

# The Inbox checks sign in from several threads. A reader must also not see the moment in
# which the macOS keychain has deleted an entry and not yet added its new content.
_IMAP_LOCK = threading.Lock()


class PasswordNotForServer(RuntimeError):
    """The stored IMAP password was not saved for this server. Messages never contain it."""


def host_name(host: str) -> str:
    """Return one spelling of a host name: case and a final dot do not make another server."""
    return str(host).lower().removesuffix(".")


def _server(host: str, port: int) -> str:
    return f"{host_name(host)}:{port}"


def _imap_passwords(account: str, stored: str | None) -> dict[str, str] | None:
    """Read an account's entry by server; None if it has none."""
    if stored is None:
        return None
    try:
        passwords = json.loads(stored)
    except (ValueError, RecursionError):
        passwords = None  # The error holds the text, so raise outside this block
    if not isinstance(passwords, dict) or not all(isinstance(value, str) for value in passwords.values()):
        raise PasswordNotForServer(f"The stored password of {account} is damaged. Run 'ownmail setup' to replace it.")
    return passwords


def _cleanup_credentials(data: dict) -> Credentials:
    """Validate the separate cleanup token record before constructing credentials."""
    if not isinstance(data, dict):
        raise ValueError("Invalid cleanup authorization")
    for field in ("token", "token_uri", "client_id", "client_secret"):
        if not isinstance(data.get(field), str) or not data[field].strip():
            raise ValueError("Invalid cleanup authorization")
    refresh_token = data["refresh_token"]
    if refresh_token is not None and (not isinstance(refresh_token, str) or not refresh_token.strip()):
        raise ValueError("Invalid cleanup authorization")
    for field in ("scopes", "granted_scopes"):
        value = data[field]
        if not isinstance(value, list) or any(not isinstance(scope, str) or not scope.strip() for scope in value):
            raise ValueError("Invalid cleanup authorization")
    if not data["granted_scopes"]:
        raise ValueError("Cleanup authorization has no verified granted scopes")
    expiry = datetime.fromisoformat(data["expiry"].replace("Z", "+00:00"))
    if expiry.tzinfo is None or expiry.utcoffset() is None:
        raise ValueError("Cleanup authorization has no verified expiry")
    return Credentials(
        token=data["token"],
        refresh_token=refresh_token,
        token_uri=data["token_uri"],
        client_id=data["client_id"],
        client_secret=data["client_secret"],
        scopes=data["scopes"],
        granted_scopes=data["granted_scopes"],
        # google-auth compares expiry with a naive UTC clock.
        expiry=expiry.astimezone(timezone.utc).replace(tzinfo=None),
    )


class KeychainStorage:
    """Store credentials securely through keyring.

    keyring uses the system keychain, or the encrypted file that
    `credential_store: file` turns on (see credential_file.py).

    Keychain structure:
    - Service: "ownmail" (constant)
    - Account keys:
        - "client-credentials/gmail" - OAuth client ID for Gmail
        - "client-credentials/outlook" - OAuth client ID for Outlook
        - "oauth-token/<email>" - OAuth token per Gmail/Outlook account
        - "oauth-token-cleanup/<email>" - Separately authorized Gmail cleanup token
        - "imap-password-by-server/<email>" - JSON object with a password per "<host>:<port>"
        - "imap-password/<email>" - The last saved IMAP password alone, for earlier versions of
          ownmail. This version uses it only while the account has no entry by server.
    """

    def __init__(self, service: str = SERVICE):
        """Initialize keychain storage.

        Args:
            service: Keychain service name (default: "ownmail")
        """
        self.service = service

    def check_available(self) -> None:
        """Raise NoKeyringError when this system has no place to store credentials."""
        backend = keyring.get_keyring()
        if isinstance(backend, NoKeyring):
            backend.get_password(self.service, "")  # Raises, and explains

    # -------------------------------------------------------------------------
    # Client Credentials (per provider)
    # -------------------------------------------------------------------------

    def save_client_credentials(self, provider: str, credentials_json: str) -> None:
        """Save OAuth client credentials for a provider.

        Args:
            provider: Provider name (e.g., 'gmail', 'outlook')
            credentials_json: JSON string of OAuth client credentials
        """
        # Validate JSON
        try:
            data = json.loads(credentials_json)
            if "installed" not in data and "web" not in data:
                raise ValueError("Invalid credentials format")
        except json.JSONDecodeError as e:
            raise ValueError(f"Invalid JSON: {e}") from e

        account_key = f"client-credentials/{provider}"
        keyring.set_password(self.service, account_key, credentials_json)

    def load_client_credentials(self, provider: str) -> str | None:
        """Load OAuth client credentials for a provider.

        Args:
            provider: Provider name (e.g., 'gmail', 'outlook')

        Returns:
            JSON string of credentials, or None if not found
        """
        account_key = f"client-credentials/{provider}"
        return keyring.get_password(self.service, account_key)

    def has_client_credentials(self, provider: str) -> bool:
        """Check if client credentials exist for a provider."""
        return self.load_client_credentials(provider) is not None

    def delete_client_credentials(self, provider: str) -> None:
        """Delete client credentials for a provider."""
        account_key = f"client-credentials/{provider}"
        try:
            keyring.delete_password(self.service, account_key)
        except keyring.errors.PasswordDeleteError:
            pass

    # -------------------------------------------------------------------------
    # Gmail OAuth Tokens (per account)
    # -------------------------------------------------------------------------

    def save_gmail_token(self, account: str, creds: Credentials) -> None:
        """Save Gmail OAuth token for an account.

        Args:
            account: Email address (e.g., 'alice@gmail.com')
            creds: Google OAuth Credentials object
        """
        token_data = {
            "token": creds.token,
            "refresh_token": creds.refresh_token,
            "token_uri": creds.token_uri,
            "client_id": creds.client_id,
            "client_secret": creds.client_secret,
            "scopes": list(creds.scopes) if creds.scopes else [],
        }
        account_key = f"oauth-token/{account}"
        keyring.set_password(self.service, account_key, json.dumps(token_data))
        print(f"✓ OAuth token saved for {account}")

    def load_gmail_token(self, account: str) -> Credentials | None:
        """Load Gmail OAuth token for an account.

        Args:
            account: Email address

        Returns:
            Google Credentials object, or None if not found
        """
        account_key = f"oauth-token/{account}"
        token_json = keyring.get_password(self.service, account_key)
        if not token_json:
            return None

        try:
            token_data = json.loads(token_json)
            return Credentials(
                token=token_data["token"],
                refresh_token=token_data["refresh_token"],
                token_uri=token_data["token_uri"],
                client_id=token_data["client_id"],
                client_secret=token_data["client_secret"],
                scopes=token_data["scopes"],
            )
        except (json.JSONDecodeError, KeyError) as e:
            print(f"Warning: Could not parse stored token for {account}: {e}")
            return None

    def delete_gmail_token(self, account: str) -> None:
        """Delete Gmail OAuth token for an account."""
        account_key = f"oauth-token/{account}"
        try:
            keyring.delete_password(self.service, account_key)
        except keyring.errors.PasswordDeleteError:
            pass

    def save_gmail_cleanup_token(self, account: str, creds: Credentials) -> None:
        """Save cleanup credentials after the caller verifies the account and grant."""
        try:
            if not isinstance(account, str) or not account.strip():
                raise ValueError("Missing account")
            expiry = creds.expiry
            if not isinstance(expiry, datetime):
                raise ValueError("Missing expiry")
            if expiry.tzinfo is None:
                expiry = expiry.replace(tzinfo=timezone.utc)
            for scopes in (creds.scopes, creds.granted_scopes):
                if scopes is not None and not isinstance(scopes, (list, tuple)):
                    raise ValueError("Invalid scopes")
            token_data = {
                "token": creds.token,
                "refresh_token": creds.refresh_token,
                "token_uri": creds.token_uri,
                "client_id": creds.client_id,
                "client_secret": creds.client_secret,
                "scopes": list(creds.scopes) if creds.scopes is not None else [],
                "granted_scopes": list(creds.granted_scopes) if creds.granted_scopes is not None else [],
                "expiry": expiry.astimezone(timezone.utc).isoformat(),
            }
            _cleanup_credentials(token_data)
            token_json = json.dumps(token_data)
        except Exception:
            raise ValueError("Invalid cleanup authorization") from None
        try:
            keyring.set_password(self.service, f"oauth-token-cleanup/{account}", token_json)
        except STORE_ERRORS:
            raise
        except Exception:
            raise RuntimeError("Could not save cleanup authorization") from None

    def load_gmail_cleanup_token(self, account: str) -> Credentials | None:
        """Load a valid cleanup record without changing any stored credentials."""
        if not isinstance(account, str) or not account.strip():
            return None
        try:
            token_json = keyring.get_password(self.service, f"oauth-token-cleanup/{account}")
            if not token_json:
                return None
            return _cleanup_credentials(json.loads(token_json))
        except STORE_ERRORS:
            raise  # Says what to do, and never contains a secret
        except Exception:
            return None

    # -------------------------------------------------------------------------
    # IMAP Passwords (per account)
    # -------------------------------------------------------------------------

    def save_imap_password(self, account: str, password: str, host: str, port: int) -> None:
        """Save the IMAP password of an account for one server.

        Passwords for other servers stay. The password and its server are one
        entry, so an interrupted write cannot combine a password with the
        wrong server.

        Args:
            account: Email address
            password: IMAP password or app-specific password
            host: Server that accepted the password
            port: Port of that server
        """

        def add(stored: str | None) -> str:
            try:
                passwords = _imap_passwords(account, stored) or {}
            except PasswordNotForServer:
                passwords = {}  # Damaged, and this replaces it
            return json.dumps(passwords | {_server(host, port): password})

        with _IMAP_LOCK:
            self._change_entry(f"imap-password-by-server/{account}", add)
            self._change_entry(f"imap-password/{account}", lambda _: password)

    def load_imap_password(self, account: str, host: str, port: int) -> str | None:
        """Load the IMAP password that an account has for this server.

        A password from an earlier version has no server until
        tie_imap_password records one, and is returned for any server.

        Returns:
            Password string, or None if the account has no password

        Raises:
            PasswordNotForServer: The account has passwords for other servers only
        """
        untied = None
        with _IMAP_LOCK:
            stored = keyring.get_password(self.service, f"imap-password-by-server/{account}")
            if stored is None:
                untied = keyring.get_password(self.service, f"imap-password/{account}")
                # Setup in another process writes that entry last, so look again: if there is still no
                # entry by server, this is not the password that setup saves for another server
                stored = keyring.get_password(self.service, f"imap-password-by-server/{account}")
        passwords = _imap_passwords(account, stored)
        if passwords is None:
            return untied
        server = _server(host, port)
        if server not in passwords:
            raise PasswordNotForServer(
                f"The password of {account} was saved for {', '.join(passwords)}, and the configuration names "
                f"{server}, so no password was sent. If you changed the server, run 'ownmail setup' to save "
                "the password for it. Otherwise, correct 'host' and 'port' in the configuration."
            )
        return passwords[server]

    def tie_imap_password(self, account: str, password: str, host: str, port: int) -> None:
        """Record the server of a password from an earlier version, after that server accepted it."""
        entry = json.dumps({_server(host, port): password})
        try:
            with _IMAP_LOCK:
                self._change_entry(
                    f"imap-password-by-server/{account}", lambda stored: entry if stored is None else stored
                )
        except Exception as e:
            # The sign-in succeeded, and the next one tries this again
            print(f"Warning: Could not record the server of the password of {account} ({type(e).__name__})")

    def delete_imap_password(self, account: str) -> None:
        """Delete the IMAP passwords of an account."""
        # In this order, an interruption leaves no password without a server
        with _IMAP_LOCK:
            for account_key in (f"imap-password/{account}", f"imap-password-by-server/{account}"):
                with contextlib.suppress(keyring.errors.PasswordDeleteError):
                    keyring.delete_password(self.service, account_key)

    def _change_entry(self, account_key: str, change: Callable[[str | None], str]) -> None:
        """Replace an entry with what change returns for it, and write only a difference."""

        def difference(stored: str | None) -> str | None:
            changed = change(stored)
            return None if changed == stored else changed

        backend = keyring.get_keyring()
        if isinstance(backend, CredentialFile):
            backend.change_password(self.service, account_key, difference)
            return
        stored = keyring.get_password(self.service, account_key)
        changed = difference(stored)
        if changed is None:
            return
        try:
            keyring.set_password(self.service, account_key, changed)
        except BaseException:
            # The macOS keychain deletes the entry before it adds the new content
            if stored is not None:
                with contextlib.suppress(Exception):
                    keyring.set_password(self.service, account_key, stored)
            raise

    # -------------------------------------------------------------------------
    # Legacy compatibility (single-account)
    # -------------------------------------------------------------------------

    def load_legacy_token(self) -> Credentials | None:
        """Load legacy single-account OAuth token.

        For backward compatibility with v0.1.x archives.
        """
        token_json = keyring.get_password(self.service, "oauth-token")
        if not token_json:
            return None

        try:
            token_data = json.loads(token_json)
            return Credentials(
                token=token_data["token"],
                refresh_token=token_data["refresh_token"],
                token_uri=token_data["token_uri"],
                client_id=token_data["client_id"],
                client_secret=token_data["client_secret"],
                scopes=token_data["scopes"],
            )
        except (json.JSONDecodeError, KeyError):
            return None

    def load_legacy_client_credentials(self) -> str | None:
        """Load legacy single-account client credentials.

        For backward compatibility with v0.1.x archives.
        """
        return keyring.get_password(self.service, "client-credentials")
