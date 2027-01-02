"""Host-managed auth store of the MCP server and the web reader: passkeys, enrollment links, OAuth and sessions."""

import hashlib
import json
import os
import re
import secrets
import sqlite3
import stat
import sys
import time
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from ownmail.config import get_db_dir
from ownmail.file_access import make_private_folder
from ownmail.json_reads import read_config
from ownmail.search_readonly import SearchUnavailable
from ownmail.terminal import printable
from ownmail.web_hosts import normalize_host

SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE passkeys (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    host TEXT NOT NULL,
    label TEXT NOT NULL,
    credential_id BLOB NOT NULL UNIQUE,
    public_key BLOB NOT NULL,
    user_handle BLOB NOT NULL UNIQUE,
    sign_count INTEGER NOT NULL,
    created INTEGER NOT NULL,
    last_used INTEGER
);
CREATE TABLE enrollments (
    digest BLOB PRIMARY KEY NOT NULL,
    host TEXT NOT NULL,
    label TEXT NOT NULL,
    expires INTEGER NOT NULL
);
PRAGMA user_version = 1;
COMMIT;
"""

# Two processes can upgrade the same store, so repeating this is harmless.
OAUTH_SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS clients (
    id TEXT PRIMARY KEY NOT NULL,
    info TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS grants (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id TEXT NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
    resource TEXT NOT NULL,
    scope TEXT NOT NULL,
    code_challenge TEXT NOT NULL,
    redirect_uri TEXT NOT NULL,
    redirect_uri_explicit INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS tokens (
    digest BLOB PRIMARY KEY NOT NULL,
    grant_id INTEGER NOT NULL REFERENCES grants(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    expires INTEGER NOT NULL,
    used INTEGER
);
PRAGMA user_version = 2;
COMMIT;
"""

# Releases that know nothing of web sessions accept only version 2 and ignore this table, so
# the version stays the same and going back to one of them keeps every passkey working.
# Only a web sign-in creates it, because the MCP server can run with a store it cannot write to.
SESSION_SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS sessions (
    digest BLOB PRIMARY KEY NOT NULL,
    passkey_id INTEGER NOT NULL REFERENCES passkeys(id) ON DELETE CASCADE,
    created INTEGER NOT NULL,
    last_used INTEGER NOT NULL
);
COMMIT;
"""

# Codes of approval requests that the owner confirmed on the host. Only the host command creates and fills this table,
# so strangers cannot write to it. Earlier releases ignore it.
CONFIRMATION_SCHEMA = """
CREATE TABLE IF NOT EXISTS confirmations (
    code TEXT PRIMARY KEY NOT NULL,
    expires INTEGER NOT NULL
)
"""
# Time to go back to the page and use the passkey.
CONFIRMATION_LIFETIME = 300

# Releases without these columns read and write the other ones by name, so here too the version stays the same. A
# grant from such a release keeps NULL, which means unknown.
GRANT_TIMES = ("approved", "last_used")

SESSION_LIFETIME = 30 * 24 * 3600
SESSION_IDLE = 14 * 24 * 3600
# Browsing would otherwise write to the store on every request.
SESSION_USE_INTERVAL = 3600

# A server gives up early, because a browser or client waits for the answer. A host command such as revoke must get
# its turn even while the servers keep writing.
SERVER_LOCK_TIMEOUT = 1
COMMAND_LOCK_TIMEOUT = 10

MAX_NAME_SHOWN = 60
CLIENTS_STAY = (
    "MCP clients that were approved stay connected. To see them, run ownmail mcp clients. "
    "To end their access, run ownmail mcp revoke."
)


class StoreUnavailable(Exception):
    """The passkey store could not be opened or read. The message, if any, is for the host's owner."""


class Refused(Exception):
    """An enrollment or sign-in failed."""


class Unconfirmed(Exception):
    """The owner has not confirmed this approval request on the host, or the confirmation has expired."""


def log(message: str) -> None:
    """Write to the server's log. A closed or broken log must not change the answer to a request."""
    try:
        print(message, file=sys.stderr)
    except (OSError, ValueError):
        pass


def passkey_host(value: str) -> str:
    """Return the HTTPS authority and reject IP literals and loopback names."""
    host = normalize_host(value)
    if host:
        host = host.removesuffix(":443")
        name = host.partition(":")[0]
        labels = name.split(".")
        if (
            1 < len(labels)
            and len(name) <= 253
            and labels[-1] != "localhost"
            and re.fullmatch("[a-z][a-z0-9-]*", labels[-1])
            and all(re.fullmatch("[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels)
        ):
            return host
    raise ValueError("Use a DNS name with an optional HTTPS port, such as mail.example.")


def token_digest(token: str) -> bytes:
    if not isinstance(token, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{43}", token):
        raise Refused
    return hashlib.sha256(token.encode("ascii")).digest()


class PasskeyStore:
    """Only the host's enroll command can initialize the store."""

    def __init__(self, root: Path, config: dict, lock_timeout: float = SERVER_LOCK_TIMEOUT):
        if config.get("db_dir") is not None and not isinstance(config["db_dir"], str):
            raise SearchUnavailable("db_dir must be a directory path")
        self.path = (get_db_dir(config) or root) / "ownmail-mcp-auth.db"
        self.lock_timeout = lock_timeout

    def present(self) -> bool:
        try:
            self.path.lstat()
        except FileNotFoundError:
            return False
        except OSError:
            # A permissions error must never select the uninitialized loopback mode.
            return True
        return True

    def _make_private(self, info: os.stat_result) -> None:
        """Take away the access of group and others, or refuse a store that is not ours to change."""
        if os.name == "nt" or not info.st_mode & 0o077:  # Windows reports no such bits
            return
        if info.st_uid != os.getuid():
            raise StoreUnavailable(f"Refused {self.path}: other users can access it, and another user owns it.")
        # Change it by path. Closing a second descriptor of the file would drop SQLite's locks in this process.
        os.chmod(self.path, info.st_mode & 0o700)
        log(
            f"Warning: group or others had access to {self.path}, so ownmail made it private. If another user may "
            "have read it, run ownmail mcp revoke and connect your clients again."
        )

    @contextmanager
    def connect(self, *, create=False, grant_times=False):
        """Open the store in a transaction. With grant_times True, first add the GRANT_TIMES columns if missing."""
        try:
            if create:
                make_private_folder(self.path.parent)
                try:
                    os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
                except FileExistsError:
                    pass
            info = self.path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise StoreUnavailable
            self._make_private(info)
            uri = self.path.absolute().as_uri() + "?mode=rw"
            with closing(sqlite3.connect(uri, uri=True, timeout=self.lock_timeout)) as db, db:
                db.row_factory = sqlite3.Row
                # A failed first enroll, or opening the path in a SQLite shell, leaves a file with no tables
                # and no data.
                if create and not db.execute("SELECT 1 FROM sqlite_master").fetchone():
                    db.executescript(SCHEMA)
                if db.execute("PRAGMA user_version").fetchone()[0] == 1:
                    db.executescript(OAUTH_SCHEMA)
                if db.execute("PRAGMA user_version").fetchone()[0] != 2:
                    raise StoreUnavailable
                db.execute(
                    "SELECT id, host, label, credential_id, public_key, user_handle, sign_count, created, last_used FROM passkeys LIMIT 1"
                )
                db.execute("SELECT digest, host, label, expires FROM enrollments LIMIT 1")
                db.execute("SELECT id, info FROM clients LIMIT 1")
                db.execute(
                    "SELECT id, client_id, resource, scope, code_challenge, redirect_uri, redirect_uri_explicit FROM grants LIMIT 1"
                )
                db.execute("SELECT digest, grant_id, kind, expires, used FROM tokens LIMIT 1")
                db.execute("PRAGMA foreign_keys = ON")
                if grant_times:
                    _add_grant_times(db)
                yield db
        except (OSError, sqlite3.Error) as error:
            raise StoreUnavailable from error

    def known_host(self, host: str) -> bool:
        with self.connect() as db:
            return (
                db.execute(
                    """SELECT 1 FROM passkeys WHERE host = ?
                   UNION ALL SELECT 1 FROM enrollments WHERE host = ? AND expires > ? LIMIT 1""",
                    (host, host, int(time.time())),
                ).fetchone()
                is not None
            )

    def issue(self, host: str, label: str) -> str:
        host = passkey_host(host)
        label = label.strip()
        if not label.isprintable() or not 1 <= len(label) <= 64:
            raise ValueError("Use a passkey label of 1 to 64 printable characters.")
        token = secrets.token_urlsafe(32)
        now = int(time.time())
        with self.connect(create=True) as db:
            db.execute("DELETE FROM enrollments WHERE expires <= ?", (now,))
            db.execute("INSERT INTO enrollments VALUES (?, ?, ?, ?)", (token_digest(token), host, label, now + 600))
        # A tab that already shows the page loads the link only when more than the part after # differs.
        return f"https://{host}/passkey?link={secrets.token_hex(4)}#enroll={token}"

    def enrollment(self, host: str, digest: bytes) -> str:
        with self.connect() as db:
            row = db.execute(
                "SELECT label FROM enrollments WHERE digest = ? AND host = ? AND expires > ?",
                (digest, host, int(time.time())),
            ).fetchone()
            if not row:
                raise Refused
            return row["label"]

    def register(self, host: str, digest: bytes, user_handle: bytes, verified) -> None:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            now = int(time.time())
            row = db.execute(
                "SELECT label FROM enrollments WHERE digest = ? AND host = ? AND expires > ?",
                (digest, host, now),
            ).fetchone()
            if not row:
                raise Refused
            try:
                db.execute(
                    """INSERT INTO passkeys (host, label, credential_id, public_key, user_handle, sign_count, created)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        host,
                        row["label"],
                        verified.credential_id,
                        verified.credential_public_key,
                        user_handle,
                        verified.sign_count,
                        now,
                    ),
                )
            except sqlite3.IntegrityError as error:
                raise Refused from error
            db.execute("DELETE FROM enrollments WHERE digest = ?", (digest,))

    def credential(self, host: str, credential_id: bytes, user_handle: bytes | None) -> sqlite3.Row:
        with self.connect() as db:
            row = db.execute(
                "SELECT id, public_key, sign_count FROM passkeys WHERE host = ? AND credential_id = ? AND user_handle = ?",
                (host, credential_id, user_handle),
            ).fetchone()
            if not row:
                raise Refused
            return row

    def record_use(self, key: sqlite3.Row, new_count: int) -> None:
        # A removal or a concurrent update can happen during signature verification.
        with self.connect() as db:
            result = db.execute(
                """UPDATE passkeys SET sign_count = ?, last_used = ?
                   WHERE id = ? AND public_key = ? AND sign_count = ?""",
                (new_count, int(time.time()), key["id"], key["public_key"], key["sign_count"]),
            )
            if not result.rowcount:
                raise Refused

    def start_session(self, key_id: int, previous: str | None) -> str:
        """Return the token of a new session, which replaces the browser's previous one."""
        token = secrets.token_urlsafe(32)
        now = int(time.time())
        with self.connect() as db:
            db.executescript(SESSION_SCHEMA)
            db.execute(
                "DELETE FROM sessions WHERE created <= ? OR last_used <= ?",
                (now - SESSION_LIFETIME, now - SESSION_IDLE),
            )
            _delete_session(db, previous)
            try:
                db.execute("INSERT INTO sessions VALUES (?, ?, ?, ?)", (token_digest(token), key_id, now, now))
            except sqlite3.IntegrityError as error:
                # The passkey was removed after its answer was verified.
                raise Refused from error
        return token

    def use_session(self, host: str, token: str | None) -> bool:
        """Whether token names a live session of a passkey enrolled for host."""
        try:
            digest = token_digest(token)
        except Refused:
            return False
        now = int(time.time())
        with self.connect() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'sessions'").fetchone():
                return False
            row = db.execute(
                """SELECT sessions.last_used FROM sessions JOIN passkeys ON passkeys.id = passkey_id
                   WHERE digest = ? AND host = ? AND sessions.created > ? AND sessions.last_used > ?""",
                (digest, host, now - SESSION_LIFETIME, now - SESSION_IDLE),
            ).fetchone()
            if row and now - row["last_used"] >= SESSION_USE_INTERVAL:
                db.execute("UPDATE sessions SET last_used = ? WHERE digest = ?", (now, digest))
            return row is not None

    def end_session(self, token: str | None) -> None:
        with self.connect() as db:
            _delete_session(db, token)

    def list_keys(self) -> list[sqlite3.Row]:
        with self.connect() as db:
            return db.execute("SELECT id, label, host, created, last_used FROM passkeys ORDER BY id").fetchall()

    def remove(self, key_id: int) -> None:
        with self.connect() as db:
            if not db.execute("DELETE FROM passkeys WHERE id = ?", (key_id,)).rowcount:
                raise ValueError("No passkey with that ID.")

    def reset(self) -> None:
        with self.connect() as db:
            db.execute("DELETE FROM passkeys")
            db.execute("DELETE FROM enrollments")

    def revoke_clients(self) -> None:
        """End every code, token and registered client."""
        with self.connect() as db:
            db.execute("DELETE FROM clients")

    def confirm(self, code: str) -> None:
        """Let the approval request with this code go on to the passkey step, once."""
        # The code has no 0, 1 or 8, so they can only be misread letters.
        code = code.upper().replace("-", "").translate(str.maketrans("018", "OIB"))
        if not re.fullmatch("[A-Z2-7]{12}", code):
            raise ValueError("Enter the code of 12 letters and digits from the approval page.")
        now = int(time.time())
        with self.connect() as db:
            db.execute(CONFIRMATION_SCHEMA)
            db.execute("DELETE FROM confirmations WHERE expires <= ?", (now,))
            db.execute("INSERT OR REPLACE INTO confirmations VALUES (?, ?)", (code, now + CONFIRMATION_LIFETIME))

    def confirmed(self, code: str) -> bool:
        with self.connect() as db:
            if not has_confirmations(db):
                return False
            row = db.execute(
                "SELECT 1 FROM confirmations WHERE code = ? AND expires > ?", (code, int(time.time()))
            ).fetchone()
            return row is not None

    def list_clients(self) -> list[sqlite3.Row]:
        """Return each client that was ever approved. Its ID is that of its first approval, and is never reused."""
        with self.connect(grant_times=True) as db:
            return db.execute(
                """SELECT min(grants.id) AS id, info, json_group_array(DISTINCT redirect_uri) AS redirect_uris,
                          (SELECT approved FROM grants AS latest WHERE latest.client_id = clients.id
                           ORDER BY id DESC LIMIT 1) AS approved,
                          max(last_used) AS last_used, max(approved IS NULL) AS untimed,
                          max(EXISTS (SELECT 1 FROM tokens
                                      WHERE grant_id = grants.id AND used IS NULL AND expires > ?)) AS connected
                   FROM grants JOIN clients ON clients.id = client_id GROUP BY client_id ORDER BY 1""",
                (int(time.time()),),
            ).fetchall()

    def revoke_client(self, grant_id: int) -> None:
        """End every code and token of the client that has this approval, and forget the client."""
        with self.connect() as db:
            result = db.execute(
                "DELETE FROM clients WHERE id = (SELECT client_id FROM grants WHERE id = ?)", (grant_id,)
            )
            if not result.rowcount:
                raise ValueError("No approved client with that ID.")


def has_confirmations(db: sqlite3.Connection) -> bool:
    """Whether the owner ever confirmed a code, which creates the table."""
    return db.execute("SELECT 1 FROM sqlite_master WHERE name = 'confirmations'").fetchone() is not None


def _add_grant_times(db: sqlite3.Connection) -> None:
    def missing():
        present = {column["name"] for column in db.execute("PRAGMA table_info(grants)")}
        return [name for name in GRANT_TIMES if name not in present]

    if missing():
        # Another process can add them while this one waits for the lock.
        db.execute("BEGIN IMMEDIATE")
        for name in missing():
            db.execute(f"ALTER TABLE grants ADD COLUMN {name} INTEGER")
        db.commit()


def _delete_session(db: sqlite3.Connection, token: str | None) -> None:
    try:
        db.execute("DELETE FROM sessions WHERE digest = ?", (token_digest(token),))
    except Refused:
        pass  # The browser sent no session, or something that never was one.


def _timestamp(value: int | None, missing: str = "never") -> str:
    return datetime.fromtimestamp(value, timezone.utc).isoformat() if value is not None else missing


def _print_clients(clients: list[sqlite3.Row]) -> None:
    print("ID\tRedirect host\tApproved\tLast used\tAccess\tName supplied by the client")
    for client in clients:
        # The client chose both of these. The name comes last, so that it cannot pass for another column.
        hosts = sorted({urlsplit(uri).netloc for uri in json.loads(client["redirect_uris"])})
        name = json.loads(client["info"]).get("client_name") or ""
        print(
            client["id"],
            printable(", ".join(hosts)),
            _timestamp(client["approved"], "unknown"),
            # A release that keeps no times may have served the client.
            _timestamp(client["last_used"], "unknown" if client["untimed"] else "never"),
            "active" if client["connected"] else "ended",
            printable(name[:MAX_NAME_SHOWN]),
            sep="\t",
        )


def run_store_command(args) -> int:
    """Manage passkeys and OAuth access locally without opening the mail index."""
    # A client chooses its name. One that a Windows console or pipe cannot encode must not end the list.
    sys.stdout.reconfigure(errors="backslashreplace")
    try:
        store = PasskeyStore(*read_config(args.config, args.archive_root), COMMAND_LOCK_TIMEOUT)
        if args.command == "mcp" and args.mcp_command == "clients":
            _print_clients(store.list_clients())
        elif args.command == "mcp" and args.mcp_command == "approve":
            store.confirm(args.code)
            print(
                f"Code confirmed for {CONFIRMATION_LIFETIME // 60} minutes. This command cannot see who asks for "
                "access; only the approval page shows it.\n"
                "If you started this connection yourself, go back to the page and approve it with your passkey. "
                "Otherwise, close the page."
            )
        elif args.command == "mcp" and args.mcp_command == "revoke":
            if args.id is None:
                store.revoke_clients()
                print("Revoked every MCP client and token. Clients must connect and be approved again.")
            else:
                if not 0 < args.id < 2**63:
                    raise ValueError("No approved client with that ID.")
                store.revoke_client(args.id)
                print("Revoked the client and its tokens. It must connect and be approved again.")
        elif args.passkey_command == "enroll":
            if not sys.stdout.isatty():
                raise ValueError("Run enroll in a terminal so the link stays out of logs.")
            link = store.issue(args.host, args.label)
            print("Open this private link within 10 minutes. It works once.", file=sys.stderr)
            print(link)
        elif args.passkey_command == "list":
            print("ID\tHost\tLabel\tCreated\tLast used")
            for key in store.list_keys():
                print(
                    key["id"],
                    key["host"],
                    key["label"],
                    _timestamp(key["created"]),
                    _timestamp(key["last_used"]),
                    sep="\t",
                )
        elif args.passkey_command == "remove":
            if not 0 < args.id < 2**63:
                raise ValueError("No passkey with that ID.")
            store.remove(args.id)
            print("Passkey removed.")
            print(CLIENTS_STAY)
        elif args.yes:
            store.reset()
            print("Removed all passkeys and pending enrollment links.")
            print(CLIENTS_STAY)
        else:
            print("Run reset --yes to remove all passkeys and pending enrollment links.", file=sys.stderr)
            return 1
    except StoreUnavailable as error:
        print(str(error) or "Cannot open the passkey store. Run enroll to create it if missing.", file=sys.stderr)
        return 1
    except (ValueError, SearchUnavailable) as error:
        print(error, file=sys.stderr)
        return 1
    return 0
