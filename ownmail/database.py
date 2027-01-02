"""SQLite database for tracking emails and full-text search."""

import hashlib
import json
import re
import signal
import sqlite3
import stat
from collections import Counter
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path

from ownmail import roles
from ownmail.attachment_text import CommitFailed
from ownmail.file_access import make_private_folder
from ownmail.index_connection import connect_index
from ownmail.query import parse_query
from ownmail.search_limit import watch_connection
from ownmail.search_text import EXACT_FORMATS, INDEX_FORMAT, index_text
from ownmail.terminal import printable
from ownmail.threads import set_thread_inputs, thread_member_ids

# How long a download waits for another command's write. Ctrl-C has no effect meanwhile.
DOWNLOAD_LOCK_SECONDS = 30


def is_locked(error: BaseException) -> bool:
    """Whether another connection held the database for longer than this one waits."""
    return isinstance(error, sqlite3.OperationalError) and str(error) == "database is locked"


def is_database_failure(error: BaseException) -> bool:
    """Whether an error concerns the whole database, so that the next message would fail too.

    A constraint, a trigger or text that is not UTF-8 concerns one row.
    """
    return (
        isinstance(error, sqlite3.Error)
        and not isinstance(error, sqlite3.IntegrityError)
        and not str(error).startswith("Could not decode to UTF-8")
    )


# Takes the number of days as text, with a minus sign
EXPIRED = "trashed_at < datetime('now', ? || ' days')"

# The search index keeps the words of a row after its message is deleted or indexed again,
# so no other message gets that row number.
_UNUSED_ROWID = """(1 + max(ifnull((SELECT max(rowid) FROM emails), 0),
                            ifnull((SELECT rowid FROM emails_fts ORDER BY rowid DESC LIMIT 1), 0)))"""


def get_db_labels(conn: sqlite3.Connection, email_id: str) -> list[str]:
    """Return an email's labels in the database, sorted."""
    return [
        row[0]
        for row in conn.execute(
            """SELECT el.label FROM email_labels el JOIN emails e ON e.rowid = el.email_rowid
               WHERE e.email_id = ? ORDER BY el.label""",
            (email_id,),
        )
    ]


def set_db_labels(conn: sqlite3.Connection, email_id: str, labels: list[str]) -> bool:
    """Replace an email's derived label rows. Returns False if the email is not in the database."""
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")  # Indexing the email again would change its row number
    row = conn.execute("SELECT rowid, email_date FROM emails WHERE email_id = ?", (email_id,)).fetchone()
    if row is None:
        return False
    conn.execute("DELETE FROM email_labels WHERE email_rowid = ?", (row[0],))
    for label in labels:
        conn.execute(
            "INSERT OR IGNORE INTO email_labels (email_rowid, label, email_date) VALUES (?, ?, ?)",
            (row[0], label, row[1]),
        )
    return True


def record_index_format(conn: sqlite3.Connection) -> None:
    """Record that this version wrote all text in the full-text index."""
    conn.execute("INSERT OR REPLACE INTO sync_state (key, value) VALUES ('search_index', ?)", (INDEX_FORMAT,))


def _index_format(conn: sqlite3.Connection) -> str | None:
    row = conn.execute("SELECT value FROM sync_state WHERE key = 'search_index'").fetchone()
    return row[0] if row else None


def _has_current_index(conn: sqlite3.Connection) -> bool:
    return _index_format(conn) == INDEX_FORMAT


def _needs_new_search_index(conn: sqlite3.Connection) -> bool:
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'emails_fts'").fetchone():
        return True
    # An older version can leave text of deleted mail behind, for rows that new mail reuses.
    return not (_has_current_index(conn) or conn.execute("SELECT EXISTS (SELECT 1 FROM emails)").fetchone()[0])


def _create_search_index(conn: sqlite3.Connection) -> None:
    """Create the full-text index if it is missing, or renew an older one that holds no mail."""
    if _needs_new_search_index(conn):
        conn.execute("BEGIN IMMEDIATE")
        if _needs_new_search_index(conn):  # Another process may have created it meanwhile
            reset_search_index(conn)


def reset_search_index(conn: sqlite3.Connection) -> None:
    """Empty the full-text index, so that a rebuild indexes every message again.

    The table is contentless, because message bodies are too large to store twice.
    It cannot delete rows without their original text, so it is replaced.
    """
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    conn.execute("UPDATE emails SET indexed_hash = NULL")
    conn.execute("DROP TABLE IF EXISTS emails_fts")
    conn.execute("""
        CREATE VIRTUAL TABLE emails_fts USING fts5(
            subject,
            sender,
            recipients,
            body,
            attachments,
            content='',
            tokenize='porter unicode61'
        )
    """)
    record_index_format(conn)


def insert_search_text(conn: sqlite3.Connection, rowid: int, *columns: str | None) -> None:
    """Index one message's subject, sender, recipients, body and attachment names.

    A message that the index already has moves to a new row, so that its old words do not find it.
    """
    if conn.execute("SELECT 1 FROM emails_fts WHERE rowid = ?", (rowid,)).fetchone():
        old, rowid = rowid, conn.execute(f"SELECT {_UNUSED_ROWID}").fetchone()[0]
        conn.execute("UPDATE emails SET rowid = ? WHERE rowid = ?", (rowid, old))
        conn.execute("UPDATE email_labels SET email_rowid = ? WHERE email_rowid = ?", (rowid, old))
        conn.execute("UPDATE email_recipients SET email_rowid = ? WHERE email_rowid = ?", (rowid, old))
    conn.execute(
        "INSERT INTO emails_fts (rowid, subject, sender, recipients, body, attachments) VALUES (?, ?, ?, ?, ?, ?)",
        (rowid, *map(index_text, columns)),
    )


@contextmanager
def interruptible_batch(db_path: Path, on_interrupt):
    """Yield a WAL connection for a batch loop while on_interrupt handles Ctrl-C.

    Exit always commits, even after an error, so finished work is not repeated.
    The connection closes and the previous handler returns even if that commit fails.
    """
    original_handler = signal.signal(signal.SIGINT, on_interrupt)
    try:
        with closing(connect_index(db_path)) as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
            try:
                yield conn
            except CommitFailed as failure:
                raise failure.__cause__ from None
            finally:
                conn.commit()
    finally:
        signal.signal(signal.SIGINT, original_handler)


class ArchiveDatabase:
    """SQLite database for tracking emails and full-text search.

    Schema:
    - emails: Track downloaded emails with email_id, provider_id, filename, hash, account
    - sync_state: Key-value store for per-account sync state
    - emails_fts: FTS5 virtual table for full-text search
    """

    def __init__(self, archive_dir: Path, db_dir: Path = None, gmail_accounts: frozenset[str] = frozenset()):
        """Initialize the archive database.

        Args:
            archive_dir: Directory containing the email archive
            db_dir: Optional separate directory for the database.
                    If not provided, the database is stored in archive_dir.
            gmail_accounts: Accounts whose stored labels use Gmail's exact
                    vocabulary; see roles.role_for_label. Every other account,
                    including one no longer configured, keeps the folder-name
                    fallback.
        """
        self.archive_dir = archive_dir
        self.gmail_accounts = gmail_accounts
        effective_db_dir = db_dir or archive_dir
        self.db_path = effective_db_dir / "ownmail.db"
        archive_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        if db_dir:
            make_private_folder(db_dir)

        is_new_db = not self.db_path.exists()
        if is_new_db:
            print(f"Creating new database: {self.db_path}")

        self._make_private()
        self._init_db()

    def _make_private(self) -> None:
        """Let only the owner open the database, which holds subjects, addresses and message text.

        SQLite gives the -wal and -shm files it creates the mode of the main file.
        """
        try:
            self.db_path.touch(mode=0o600, exist_ok=False)
        except OSError:
            pass  # It exists, or opening it reports why it cannot be created.
        path = self.db_path.resolve()  # SQLite puts the other files beside a symlink's target
        for name in (path.name, f"{path.name}-wal", f"{path.name}-shm"):
            file = path.with_name(name)
            try:
                mode = stat.S_IMODE(file.stat().st_mode)
                if mode & 0o077:
                    file.chmod(mode & 0o700)
            except OSError:
                continue  # Missing, owned by another user, or on a file system without modes

    @contextmanager
    def _connect(self):
        """Open a query connection; existing-data views supply a pinned read handle."""
        with closing(connect_index(self.db_path)) as conn, conn:
            watch_connection(conn)
            yield conn

    @contextmanager
    def writing(self, conn: sqlite3.Connection | None = None):
        """Hold the write lock, so that what is read here cannot change before it is updated.

        A given connection must hold the lock already. Its owner commits.
        """
        if conn is not None:
            yield conn
            return
        with closing(connect_index(self.db_path)) as own, own:
            own.execute("BEGIN IMMEDIATE")
            yield own

    @staticmethod
    def make_email_id(account: str, provider_id: str) -> str:
        """Generate a stable email_id from account and provider_id.

        Uses 24 hex chars (96 bits) of SHA-256, giving collision resistance
        up to ~79 billion emails (birthday bound at 2^48).

        Args:
            account: Email address (e.g., "user@gmail.com")
            provider_id: Provider-specific message ID (e.g., Gmail API hex ID)

        Returns:
            24-character hex string
        """
        return hashlib.sha256(f"{account}/{provider_id}".encode()).hexdigest()[:24]

    def _init_db(self) -> None:
        """Initialize the database schema."""
        with closing(connect_index(self.db_path)) as conn, conn:
            # Migrate from old message_id schema if needed
            self._migrate_message_id_to_email_id(conn)

            # Main emails table - stores all metadata for fast indexed queries
            conn.execute("""
                CREATE TABLE IF NOT EXISTS emails (
                    email_id TEXT PRIMARY KEY,
                    provider_id TEXT,
                    filename TEXT,
                    downloaded_at TEXT,
                    content_hash TEXT,
                    indexed_hash TEXT,
                    account TEXT,
                    labels TEXT,
                    email_date TEXT,
                    subject TEXT,
                    sender TEXT,
                    recipients TEXT,
                    date_str TEXT,
                    snippet TEXT
                )
            """)

            # Add new metadata columns if missing (migration)
            for col in ["subject", "sender", "recipients", "date_str", "snippet"]:
                try:
                    conn.execute(f"ALTER TABLE emails ADD COLUMN {col} TEXT")
                except sqlite3.OperationalError:
                    pass  # Column already exists

            # Legacy migrations
            for col in ["account", "labels", "email_date"]:
                try:
                    conn.execute(f"ALTER TABLE emails ADD COLUMN {col} TEXT")
                except sqlite3.OperationalError:
                    pass  # Column already exists

            # Add sender_email and recipient_emails for fast indexed lookups
            for col in ["sender_email", "recipient_emails"]:
                try:
                    conn.execute(f"ALTER TABLE emails ADD COLUMN {col} TEXT")
                except sqlite3.OperationalError:
                    pass  # Column already exists

            # Add has_attachments flag for fast attachment filtering
            # (FTS is contentless so we can't query attachment column directly)
            try:
                conn.execute("ALTER TABLE emails ADD COLUMN has_attachments INTEGER DEFAULT 0")
            except sqlite3.OperationalError:
                pass  # Column already exists

            # Trash support columns
            for col in ["trashed_at", "original_filename"]:
                try:
                    conn.execute(f"ALTER TABLE emails ADD COLUMN {col} TEXT")
                except sqlite3.OperationalError:
                    pass  # Column already exists

            # Sync state for incremental backup (per-account)
            # Key format: "<account>/<key>" e.g., "alice@gmail.com/history_id"
            conn.execute("""
                CREATE TABLE IF NOT EXISTS sync_state (
                    key TEXT PRIMARY KEY,
                    value TEXT
                )
            """)

            _create_search_index(conn)

            # Triggers cannot fill the index, because the emails table does not hold
            # bodies and attachments (too large). insert_search_text() does.

            # Normalized recipients table for fast recipient lookups
            # LIKE '%,email,%' on recipient_emails column requires full table scan
            # This table allows indexed exact-match lookups
            conn.execute("""
                CREATE TABLE IF NOT EXISTS email_recipients (
                    email_rowid INTEGER,
                    recipient_email TEXT,
                    PRIMARY KEY (email_rowid, recipient_email)
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_email_recipients_email ON email_recipients(recipient_email)")

            # Normalized labels table for fast label lookups
            # LIKE '%INBOX%' on labels column requires full table scan
            # This table allows indexed exact-match lookups
            # Includes email_date for sorting without touching emails table
            conn.execute("""
                CREATE TABLE IF NOT EXISTS email_labels (
                    email_rowid INTEGER,
                    label TEXT,
                    email_date TEXT,
                    PRIMARY KEY (email_rowid, label)
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_email_labels_label ON email_labels(label)")
            # Covering index for (label, email_date DESC) to speed up sorted label queries
            # This allows ORDER BY email_date DESC without touching emails table
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_email_labels_label_date
                ON email_labels(label, email_date DESC, email_rowid)
            """)

            # Indexes for fast queries
            conn.execute("CREATE INDEX IF NOT EXISTS idx_emails_account ON emails(account)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_emails_indexed_hash ON emails(indexed_hash)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_emails_filename ON emails(filename)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_emails_date ON emails(email_date)")
            # Composite index for from:user@example.com sorted by date (very common query)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_emails_sender_date ON emails(sender_email, email_date DESC)")
            # Composite index for has:attachment sorted by date
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_emails_attachments_date ON emails(has_attachments, email_date DESC)"
            )
            # Unique index for fast provider_id lookups and duplicate prevention
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_emails_provider ON emails(account, provider_id)")

            # Drop legacy single-column indexes replaced by composites or normalized tables
            conn.execute("DROP INDEX IF EXISTS idx_emails_labels")  # replaced by email_labels table
            conn.execute("DROP INDEX IF EXISTS idx_emails_recipient_emails")  # replaced by email_recipients table
            conn.execute("DROP INDEX IF EXISTS idx_emails_sender_email")  # replaced by idx_emails_sender_date

            # Cascade delete triggers - clean up junction tables when emails are deleted
            # Note: FTS cleanup is NOT handled here because contentless FTS5 requires
            # the exact original content (including body) for delete operations.
            # After deleting emails, run `rebuild --force` to rebuild the FTS index.
            conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_emails_delete
                AFTER DELETE ON emails
                BEGIN
                    DELETE FROM email_recipients WHERE email_rowid = OLD.rowid;
                    DELETE FROM email_labels WHERE email_rowid = OLD.rowid;
                END
            """)

            # Thread grouping inputs and membership (doc-11), derived from headers
            # An index holding the earlier subject inputs loses both tables: its
            # membership was grouped by subject. Both are rebuildable caches, and
            # `rebuild --threads-only` refills them. Each drop commits alone, so
            # the inputs go last and an interrupted open finishes on the next one.
            if any(row[1] == "subject_key" for row in conn.execute("PRAGMA table_info(thread_inputs)")):
                conn.execute("DROP TABLE IF EXISTS thread_members")
                conn.execute("DROP TABLE thread_inputs")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS thread_inputs (
                    email_id TEXT PRIMARY KEY,
                    message_id TEXT,
                    references_json TEXT NOT NULL,
                    in_reply_to_json TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS thread_members (
                    email_id TEXT PRIMARY KEY,
                    thread_id TEXT NOT NULL
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_thread_members_thread ON thread_members(thread_id, email_id)")
            # Separate from trg_emails_delete, which IF NOT EXISTS cannot update in place
            conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_emails_delete_threads
                AFTER DELETE ON emails
                BEGIN
                    DELETE FROM thread_inputs WHERE email_id = OLD.email_id;
                    DELETE FROM thread_members WHERE email_id = OLD.email_id;
                END
            """)

            conn.commit()

    def _migrate_message_id_to_email_id(self, conn: sqlite3.Connection) -> None:
        """Migrate from old message_id PK schema to email_id PK schema.

        Preserves rowids so that FTS5 and junction tables remain valid.
        """
        # Check if migration is needed
        cols = {row[1] for row in conn.execute("PRAGMA table_info(emails)")}
        if not cols:
            return  # Table doesn't exist yet (fresh install)
        if "provider_id" in cols:
            return  # Already migrated
        if "message_id" not in cols:
            return  # Unexpected schema

        print("Migrating database schema (message_id → email_id)...", end="", flush=True)

        # Read all existing data with rowids
        rows = conn.execute(
            """SELECT rowid, message_id, filename, downloaded_at, content_hash,
               indexed_hash, account, labels, email_date, subject, sender,
               recipients, date_str, snippet,
               sender_email, recipient_emails,
               COALESCE(has_attachments, 0)
               FROM emails"""
        ).fetchall()

        # Compute email_id for each row
        migrated = []
        for row in rows:
            rowid, message_id = row[0], row[1]
            account = row[6] or ""
            email_id = self.make_email_id(account, message_id)
            # (rowid, email_id, provider_id=message_id, filename, ...)
            migrated.append((rowid, email_id, message_id) + row[2:])

        # Drop trigger before dropping table
        conn.execute("DROP TRIGGER IF EXISTS trg_emails_delete")
        conn.execute("DROP TABLE emails")

        # Create new table with email_id PK
        conn.execute("""
            CREATE TABLE emails (
                email_id TEXT PRIMARY KEY,
                provider_id TEXT,
                filename TEXT,
                downloaded_at TEXT,
                content_hash TEXT,
                indexed_hash TEXT,
                account TEXT,
                labels TEXT,
                email_date TEXT,
                subject TEXT,
                sender TEXT,
                recipients TEXT,
                date_str TEXT,
                snippet TEXT,
                sender_email TEXT,
                recipient_emails TEXT,
                has_attachments INTEGER DEFAULT 0
            )
        """)

        # Insert with preserved rowids (keeps FTS5 and junction tables valid)
        if migrated:
            conn.executemany(
                """INSERT INTO emails
                   (rowid, email_id, provider_id, filename, downloaded_at,
                    content_hash, indexed_hash, account, labels, email_date,
                    subject, sender, recipients, date_str, snippet,
                    sender_email, recipient_emails, has_attachments)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                migrated,
            )

        conn.commit()
        print(f" migrated {len(migrated)} rows", flush=True)

    # -------------------------------------------------------------------------
    # Email address parsing helpers
    # -------------------------------------------------------------------------

    @staticmethod
    def _extract_email(sender_str: str) -> str | None:
        """Extract email from 'Name <email>' or just 'email'."""
        if not sender_str:
            return None
        # Try to extract from angle brackets
        match = re.search(r"<([^>]+)>", sender_str)
        if match:
            return match.group(1).lower().strip()
        # If no brackets, check if it's just an email
        if "@" in sender_str:
            return sender_str.lower().strip()
        return None

    @staticmethod
    def _normalize_recipients(recipients_str: str) -> str | None:
        """Convert 'a@b.com, Name <c@d.com>' to ',a@b.com,c@d.com,' for exact matching."""
        if not recipients_str:
            return None
        emails = []
        # A long header keeps its comments, as in "a@b.com (Name)"
        for part in re.sub(r"\([^()]*\)", "", recipients_str).split(","):
            part = part.strip()
            if not part:
                continue
            # Try to extract from angle brackets first
            match = re.search(r"<([^>]+)>", part)
            if match:
                email = match.group(1).lower().strip()
            elif "@" in part:
                email = part.lower().strip()
            else:
                continue
            if email:
                emails.append(email)
        if emails:
            return "," + ",".join(emails) + ","
        return None

    # -------------------------------------------------------------------------
    # Sync State (per-account)
    # -------------------------------------------------------------------------

    def get_sync_state(self, account: str, key: str) -> str | None:
        """Get sync state value for an account.

        Args:
            account: Email address
            key: State key (e.g., 'history_id')

        Returns:
            State value, or None if not set
        """
        state_key = f"{account}/{key}"
        with closing(connect_index(self.db_path)) as conn, conn:
            result = conn.execute("SELECT value FROM sync_state WHERE key = ?", (state_key,)).fetchone()
            return result[0] if result else None

    def set_sync_state(self, account: str, key: str, value: str) -> None:
        """Set sync state value for an account.

        Args:
            account: Email address
            key: State key
            value: State value
        """
        state_key = f"{account}/{key}"
        with closing(connect_index(self.db_path)) as conn, conn:
            conn.execute("INSERT OR REPLACE INTO sync_state (key, value) VALUES (?, ?)", (state_key, value))
            conn.commit()

    def delete_sync_state(self, account: str, key: str) -> None:
        """Delete sync state value for an account.

        Args:
            account: Email address
            key: State key
        """
        state_key = f"{account}/{key}"
        with closing(connect_index(self.db_path)) as conn, conn:
            conn.execute("DELETE FROM sync_state WHERE key = ?", (state_key,))
            conn.commit()

    # Legacy methods for backward compatibility
    def get_history_id(self, account: str = None) -> str | None:
        """Get Gmail history ID for an account."""
        if account:
            return self.get_sync_state(account, "history_id")
        # Legacy: check for non-account-scoped key
        with closing(connect_index(self.db_path)) as conn, conn:
            result = conn.execute("SELECT value FROM sync_state WHERE key = 'history_id'").fetchone()
            return result[0] if result else None

    def set_history_id(self, history_id: str, account: str = None) -> None:
        """Set Gmail history ID for an account."""
        if account:
            self.set_sync_state(account, "history_id", history_id)
        else:
            # Legacy: non-account-scoped
            with closing(connect_index(self.db_path)) as conn, conn:
                conn.execute("INSERT OR REPLACE INTO sync_state (key, value) VALUES ('history_id', ?)", (history_id,))
                conn.commit()

    # -------------------------------------------------------------------------
    # Email Tracking
    # -------------------------------------------------------------------------

    def is_downloaded(self, provider_id: str, account: str = None) -> bool:
        """Check if a message has already been downloaded.

        Args:
            provider_id: Provider-specific message ID (e.g., Gmail API hex ID)
            account: Email address for scoped lookup
        """
        with closing(connect_index(self.db_path)) as conn, conn:
            if account:
                result = conn.execute(
                    "SELECT 1 FROM emails WHERE provider_id = ? AND account = ?", (provider_id, account)
                ).fetchone()
            else:
                result = conn.execute("SELECT 1 FROM emails WHERE provider_id = ?", (provider_id,)).fetchone()
            return result is not None

    def get_downloaded_ids(self, account: str = None) -> set:
        """Get all downloaded provider IDs.

        Returns:
            Set of provider_id values (for comparison with provider's ID list)
        """
        with closing(connect_index(self.db_path)) as conn, conn:
            if account:
                results = conn.execute("SELECT provider_id FROM emails WHERE account = ?", (account,)).fetchall()
            else:
                results = conn.execute("SELECT provider_id FROM emails").fetchall()
            return {row[0] for row in results}

    def get_tracked_filenames(self, account: str | None = None) -> set:
        """Get all filenames currently tracked in the database.

        Used by `scan` to find .eml files present in the archive dir but
        not yet registered in the database.

        Args:
            account: Filter to specific account (optional)

        Returns:
            Set of filename values (relative paths, as stored in the emails table)
        """
        with closing(connect_index(self.db_path)) as conn, conn:
            if account:
                results = conn.execute("SELECT filename FROM emails WHERE account = ?", (account,)).fetchall()
            else:
                results = conn.execute("SELECT filename FROM emails").fetchall()
            return {row[0] for row in results}

    def get_downloaded_content_hashes(self, account: str) -> set:
        """Get all content hashes for an account.

        Used for content-based dedup when provider IDs may change format
        (e.g., switching from INBOX:uid to [Gmail]/All Mail:uid).

        Returns:
            Set of content_hash values
        """
        with closing(connect_index(self.db_path)) as conn, conn:
            results = conn.execute(
                "SELECT content_hash FROM emails WHERE account = ? AND content_hash IS NOT NULL", (account,)
            ).fetchall()
            return {row[0] for row in results}

    def get_archived_copies(self, account: str) -> dict[str, str]:
        """Get the server copies that were downloaded and found archived under another ID.

        Returns:
            Dict mapping provider_id -> content_hash
        """
        prefix = f"{account}/copy/"
        with closing(connect_index(self.db_path)) as conn, conn:
            results = conn.execute(
                "SELECT substr(key, length(?1) + 1), value FROM sync_state WHERE substr(key, 1, length(?1)) = ?1",
                (prefix,),
            ).fetchall()
            return dict(results)

    def add_archived_copy(self, account: str, provider_id: str, content_hash: str, conn: sqlite3.Connection) -> None:
        """Record that a server copy is archived under another ID."""
        conn.execute(
            "INSERT OR REPLACE INTO sync_state (key, value) VALUES (?, ?)",
            (f"{account}/copy/{provider_id}", content_hash),
        )

    def delete_archived_copies(self, account: str, provider_ids: list[str]) -> None:
        """Forget server copies that no longer exist under these IDs."""
        if not provider_ids:
            return
        with closing(connect_index(self.db_path)) as conn, conn:
            conn.executemany(
                "DELETE FROM sync_state WHERE key = ?", [(f"{account}/copy/{mid}",) for mid in provider_ids]
            )

    def get_email_by_id(self, email_id: str) -> tuple | None:
        """Get email info by email_id.

        Args:
            email_id: 24-char hex hash

        Returns:
            Tuple of (email_id, filename, downloaded_at, content_hash, account, trashed_at)
            or None if not found
        """
        with self._connect() as conn:
            result = conn.execute(
                "SELECT email_id, filename, downloaded_at, content_hash, account, trashed_at FROM emails WHERE email_id = ?",
                (email_id,),
            ).fetchone()
            return result

    def get_labels_for_email(self, email_id: str) -> list:
        """Get labels for an email from the email_labels table.

        Args:
            email_id: 24-char hex hash

        Returns:
            List of label strings, or empty list if none found
        """
        with closing(connect_index(self.db_path)) as conn, conn:
            return get_db_labels(conn, email_id)

    def set_labels_for_email(self, email_id: str, labels: list[str]) -> None:
        """Update the label index after the authoritative sidecar is saved."""
        with closing(connect_index(self.db_path)) as conn, conn:
            if not set_db_labels(conn, email_id, labels):
                raise sqlite3.IntegrityError("Archived message is no longer indexed.")

    def get_label_counts(self) -> dict[str, int]:
        """Count searchable emails per label, for the sidebar.

        A count promises exactly one thing: how many results clicking that
        label produces. So it leaves out trashed emails, as search() does.

        Done in two statements rather than the obvious join, because this runs
        on every page render. The first is a covering-index scan; the second
        corrects for local trash, driven by the small set of trashed rowids
        probing the email_labels primary key. Same answer, ~14x faster on a
        100k-email archive — see doc-9 for the measurements. A third statement
        runs only for labels that differ in case alone.

        Returns:
            Mapping of label to count, excluding labels with no searchable email
        """
        with closing(connect_index(self.db_path)) as conn, conn:
            counts = dict(
                conn.execute(
                    """SELECT label, COUNT(*) FROM email_labels
                       GROUP BY label"""
                ).fetchall()
            )
            trashed = conn.execute(
                """SELECT label, COUNT(*) FROM email_labels
                   WHERE email_rowid IN (SELECT rowid FROM emails WHERE trashed_at IS NOT NULL)
                   GROUP BY label"""
            ).fetchall()

            for label, count in trashed:
                counts[label] -= count

            counts = {label: count for label, count in counts.items() if count > 0}

            # label: ignores ASCII case, so each spelling finds the emails of all of them.
            spellings = Counter(label.encode().lower() for label in counts)
            variants = [label for label in counts if spellings[label.encode().lower()] > 1]
            if variants:
                rows = conn.execute(
                    f"""SELECT label, COUNT(DISTINCT email_rowid) FROM email_labels
                        WHERE label IN ({",".join("?" for _ in variants)})
                          AND email_rowid NOT IN (SELECT rowid FROM emails WHERE trashed_at IS NOT NULL)
                        GROUP BY label COLLATE NOCASE""",
                    variants,
                )
                totals = {label.encode().lower(): count for label, count in rows}
                counts.update((label, totals[label.encode().lower()]) for label in variants)
        return counts

    def _label_role_map(self, conn: sqlite3.Connection) -> dict[str, tuple[str, bool]]:
        """Map this archive's labels to canonical roles, dropping the roleless.

        Roles are derived, not stored (doc-7), so the distinct labels get run
        through the name table on demand. Which means improving that table
        retroactively fixes every archive with no re-sync.

        The flag marks a label that holds its role only on non-Gmail accounts.
        A bare 'Junk' is the spam folder on a plain IMAP server and a user
        label on Gmail (TASK-26), so callers must not apply that role to Gmail
        messages.

        Returns:
            Mapping of label to (role, non-Gmail accounts only)
        """
        rows = conn.execute("SELECT DISTINCT label FROM email_labels").fetchall()
        resolved = {}
        for (label,) in rows:
            role = roles.role_for_label(label, gmail=False)
            if role:
                non_gmail_only = bool(self.gmail_accounts) and roles.role_for_label(label, gmail=True) is None
                resolved[label] = (role, non_gmail_only)
        return resolved

    def _non_gmail(self, account_sql: str) -> tuple[str, list[str]]:
        """SQL true when the account is not a Gmail one, unknown accounts included."""
        placeholders = ",".join("?" for _ in self.gmail_accounts)
        return f"COALESCE({account_sql}, '') NOT IN ({placeholders})", sorted(self.gmail_accounts)

    def _role_match(self, role: str) -> tuple[str, list[str]] | None:
        """SQL true when email ``e`` carries a label with this role.

        Uses EXISTS rather than a JOIN: an email carrying both 'SENT' and
        '[Gmail]/Sent Mail' would join twice and appear twice. Matching is
        exact, not NOCASE, because the labels came straight out of email_labels.

        Args:
            role: Canonical role slug, e.g. 'sent'

        Returns:
            (sql, params), or None when no label in this archive has the role
        """
        with self._connect() as conn:
            role_map = self._label_role_map(conn)
        everywhere = sorted(
            label for label, (r, non_gmail_only) in role_map.items() if r == role and not non_gmail_only
        )
        non_gmail = sorted(label for label, (r, non_gmail_only) in role_map.items() if r == role and non_gmail_only)

        clauses, params = [], []
        for labels, on_gmail in ((everywhere, True), (non_gmail, False)):
            if not labels:
                continue
            placeholders = ",".join("?" for _ in labels)
            clause = f"""EXISTS (
                SELECT 1 FROM email_labels el_role
                WHERE el_role.email_rowid = e.rowid
                  AND el_role.label IN ({placeholders})
            )"""
            if not on_gmail:
                account_sql, account_params = self._non_gmail("e.account")
                clause = f"({account_sql} AND {clause})"
                params.extend(account_params)
            clauses.append(clause)
            params.extend(labels)
        if not clauses:
            return None
        return f"({' OR '.join(clauses)})", params

    def get_system_labels(self) -> set[str]:
        """Labels that name a role on every account holding them, for the sidebar.

        The rest are user labels. A label like 'Junk' is both when a plain
        IMAP server and a Gmail account each hold it: its IMAP messages count
        under the role, and the Gmail owner still finds their label.

        Returns:
            Raw label strings that belong only in the system section
        """
        with closing(connect_index(self.db_path)) as conn, conn:
            role_map = self._label_role_map(conn)
            shared = sorted(label for label, (_, non_gmail_only) in role_map.items() if non_gmail_only)
            held_by_gmail = set()
            if shared:
                labels = ",".join("?" for _ in shared)
                accounts = ",".join("?" for _ in self.gmail_accounts)
                held_by_gmail = {
                    label
                    for (label,) in conn.execute(
                        f"""SELECT DISTINCT el.label FROM email_labels el
                            JOIN emails e ON e.rowid = el.email_rowid
                            WHERE el.label IN ({labels})
                              AND e.trashed_at IS NULL
                              AND e.account IN ({accounts})""",
                        [*shared, *sorted(self.gmail_accounts)],
                    )
                }
        return set(role_map) - held_by_gmail

    def get_role_counts(self) -> dict[str, int]:
        """Count searchable emails per canonical role, for the sidebar.

        Not derivable from get_label_counts by summing: an email carrying both
        'SENT' and '[Gmail]/Sent Mail' is one sent email, not two. Hence
        COUNT(DISTINCT email_rowid) over the labels that share a role.

        The label-to-role map can't be computed in SQL, so it is resolved in
        Python and joined back in as an inline VALUES table. That keeps it to
        one query — about 10ms on a 100k-email archive.

        Stale state labels are left out, because a count is a claim about the
        archive as it is now and theirs would answer "was in the inbox when
        downloaded" — see roles.STALE_STATE_LABELS. Only the count is dropped:
        the label is still stored, still searchable as ``label:INBOX``, and
        ``role:inbox`` still finds it for anyone who asks on purpose.

        Returns:
            Mapping of role slug to count, omitting roles with no searchable email
        """
        with closing(connect_index(self.db_path)) as conn, conn:
            role_map = {
                label: resolved
                for label, resolved in self._label_role_map(conn).items()
                if label not in roles.STALE_STATE_LABELS
            }
            if not role_map:
                return {}
            values = ",".join("(?,?,?)" for _ in role_map)
            params = [
                value for label, (role, non_gmail_only) in role_map.items() for value in (label, role, non_gmail_only)
            ]
            account_filter = ""
            if any(non_gmail_only for _, non_gmail_only in role_map.values()):
                account_sql, account_params = self._non_gmail(
                    "(SELECT account FROM emails WHERE rowid = el.email_rowid)"
                )
                account_filter = f"AND (NOT rm.non_gmail_only OR {account_sql})"
                params.extend(account_params)
            rows = conn.execute(
                f"""
                WITH role_map(label, role, non_gmail_only) AS (VALUES {values})
                SELECT rm.role, COUNT(DISTINCT el.email_rowid)
                FROM email_labels el
                JOIN role_map rm ON rm.label = el.label
                WHERE el.email_rowid NOT IN (SELECT rowid FROM emails WHERE trashed_at IS NOT NULL)
                  {account_filter}
                GROUP BY rm.role
                """,
                params,
            ).fetchall()
        return {role: count for role, count in rows if count > 0}

    # -------------------------------------------------------------------------
    # Trash operations
    # -------------------------------------------------------------------------

    def trash_email(self, email_id: str, trash_filename: str, conn: sqlite3.Connection | None = None) -> str | None:
        """Move an email to trash.

        Args:
            email_id: Email ID to trash
            trash_filename: New relative path in trash directory
            conn: Connection that holds the write lock, to move the file under the same lock

        Returns:
            Original filename (for file move), or None if not found or without a file
        """
        with self.writing(conn) as conn:
            row = conn.execute(
                "SELECT filename FROM emails WHERE email_id = ? AND trashed_at IS NULL", (email_id,)
            ).fetchone()
            if not row or row[0] is None:
                return None

            original_filename = row[0]
            conn.execute(
                """UPDATE emails
                   SET trashed_at = datetime('now'),
                       original_filename = filename,
                       filename = ?
                   WHERE email_id = ?""",
                (trash_filename, email_id),
            )
            return original_filename

    def restore_email(self, email_id: str, conn: sqlite3.Connection | None = None) -> tuple | None:
        """Restore an email from trash.

        Args:
            email_id: Email ID to restore
            conn: Connection that holds the write lock, to move the file under the same lock

        Returns:
            Tuple of (current_filename, original_filename) for file move,
            or None if not found/not trashed
        """
        with self.writing(conn) as conn:
            row = conn.execute(
                "SELECT filename, original_filename FROM emails WHERE email_id = ? AND trashed_at IS NOT NULL",
                (email_id,),
            ).fetchone()
            if not row:
                return None

            conn.execute(
                """UPDATE emails
                   SET trashed_at = NULL,
                       filename = original_filename,
                       original_filename = NULL
                   WHERE email_id = ?""",
                (email_id,),
            )
            return row  # (current_filename, original_filename)

    def permanently_delete_emails(self, email_ids: list[str], conn: sqlite3.Connection | None = None) -> int:
        """Permanently delete trashed emails from the database. Any other email stays.

        Deletes from emails table (triggers handle labels/recipients).
        FTS is contentless so it can't be cleaned here — run rebuild after.

        Args:
            email_ids: Email IDs to delete
            conn: Connection that holds the write lock, to remove the files under the same lock

        Returns:
            Number of emails deleted
        """
        if not email_ids:
            return 0
        with self.writing(conn) as conn:
            placeholders = ",".join("?" for _ in email_ids)
            cursor = conn.execute(
                f"DELETE FROM emails WHERE email_id IN ({placeholders}) AND trashed_at IS NOT NULL",
                email_ids,
            )
            return cursor.rowcount

    def get_trashed_emails(self, limit: int = 50, offset: int = 0) -> list[tuple]:
        """List trashed emails, newest first.

        Returns:
            List of (email_id, filename, subject, sender, date_str, snippet,
            trashed_at, original_filename, has_attachments)
        """
        with closing(connect_index(self.db_path)) as conn, conn:
            return conn.execute(
                """SELECT email_id, filename, subject, sender, date_str, snippet,
                          trashed_at, original_filename, has_attachments
                   FROM emails
                   WHERE trashed_at IS NOT NULL
                   ORDER BY trashed_at DESC
                   LIMIT ? OFFSET ?""",
                (limit, offset),
            ).fetchall()

    def get_trash_count(self) -> int:
        """Get number of trashed emails."""
        with closing(connect_index(self.db_path)) as conn, conn:
            return conn.execute("SELECT COUNT(*) FROM emails WHERE trashed_at IS NOT NULL").fetchone()[0]

    def get_trashed_ids(self, expired_days: int | None = None) -> list[str]:
        """List the IDs of trashed emails, or only of those trashed more than N days ago.

        It reads no other column, so a damaged file name cannot hide the other emails.
        """
        query, cutoff = "SELECT email_id FROM emails WHERE trashed_at IS NOT NULL", ()
        if expired_days is not None:
            query, cutoff = f"{query} AND {EXPIRED}", (f"-{expired_days}",)
        with closing(connect_index(self.db_path)) as conn, conn:
            return [email_id for (email_id,) in conn.execute(query, cutoff)]

    def mark_downloaded(
        self,
        email_id: str,
        provider_id: str,
        filename: str,
        content_hash: str = None,
        account: str = None,
        conn: sqlite3.Connection = None,
        email_date: str = None,
    ) -> None:
        """Mark a message as downloaded.

        Args:
            email_id: 24-char hex hash (PK)
            provider_id: Provider-specific message ID
            filename: Relative path to .eml file
            content_hash: SHA256 hash of file content
            account: Email address
            conn: Optional existing connection (for batching)
            email_date: Parsed email date in ISO format (YYYY-MM-DDTHH:MM:SS)
        """
        should_close = conn is None
        if conn is None:
            conn = connect_index(self.db_path)

        try:
            conn.execute(
                f"""
                INSERT OR REPLACE INTO emails
                (rowid, email_id, provider_id, filename, downloaded_at, content_hash, account, email_date)
                VALUES ({_UNUSED_ROWID}, ?, ?, ?, ?, ?, ?, ?)
                """,
                (email_id, provider_id, filename, datetime.now().isoformat(), content_hash, account, email_date),
            )
            if should_close:
                conn.commit()
        finally:
            if should_close:
                conn.close()

    # -------------------------------------------------------------------------
    # Full-Text Search
    # -------------------------------------------------------------------------

    def index_email(
        self,
        email_id: str,
        subject: str,
        sender: str,
        recipients: str,
        date_str: str,
        body: str,
        attachments: str,
        conn: sqlite3.Connection = None,
        labels: list[str] | None = None,
        skip_delete: bool = False,
        email_date: str = None,
        thread_inputs: dict | None = None,
        snippet: str | None = None,
    ) -> None:
        """Add email to search index by updating emails table metadata and FTS.

        Args:
            email_id: 24-char hex hash
            subject, sender, recipients, date_str, body, attachments: Parsed email fields
            labels: Exact label strings; None preserves existing labels, [] clears them
            conn: Optional existing connection (for batching)
            skip_delete: Ignored (kept for API compatibility)
            email_date: ISO-formatted UTC date string (populates email_date if NULL)
            thread_inputs: Grouping inputs from the same parse; None drops stale inputs
            snippet: Preview text for lists; None takes the first 200 characters of body
        """
        if isinstance(labels, str):
            raise TypeError("labels must be a list of strings, not a comma-separated string")

        if snippet is None:
            snippet = body[:200] + "..." if len(body) > 200 else body

        with self.writing(conn) as conn:
            row = conn.execute("SELECT rowid FROM emails WHERE email_id = ?", (email_id,)).fetchone()
            if not row:
                # Message not in database yet - can't index
                return
            rowid = row[0]

            # Extract email addresses for indexed lookups
            sender_email = self._extract_email(sender)

            # Check if email has attachments (non-empty attachments string)
            has_attachments = 1 if attachments and attachments.strip() else 0

            # Update metadata in emails table
            conn.execute(
                """
                UPDATE emails SET
                    subject = ?,
                    sender = ?,
                    recipients = ?,
                    date_str = ?,
                    snippet = ?,
                    sender_email = ?,
                    has_attachments = ?,
                    email_date = COALESCE(email_date, ?)
                WHERE email_id = ?
                """,
                (subject, sender, recipients, date_str, snippet, sender_email, has_attachments, email_date, email_id),
            )

            # Update normalized recipients table for fast lookups
            # First delete any existing entries for this email
            conn.execute("DELETE FROM email_recipients WHERE email_rowid = ?", (rowid,))
            # Then insert individual recipient emails from the recipients string
            normalized = self._normalize_recipients(recipients) if recipients else None
            if normalized:
                for email_addr in normalized.strip(",").split(","):
                    email_addr = email_addr.strip()
                    if email_addr:
                        conn.execute(
                            "INSERT OR IGNORE INTO email_recipients (email_rowid, recipient_email) VALUES (?, ?)",
                            (rowid, email_addr),
                        )

            # Missing sidecars must not erase labels from older archives.
            if labels is None:
                labels = get_db_labels(conn, email_id)
            set_db_labels(conn, email_id, labels)

            if thread_inputs is None:
                conn.execute("DELETE FROM thread_inputs WHERE email_id = ?", (email_id,))
            else:
                set_thread_inputs(conn, email_id, thread_inputs)

            insert_search_text(conn, rowid, subject, sender, recipients, body, attachments)

    def is_indexed(self, email_id: str) -> bool:
        """Check if a message is in the search index (has metadata populated)."""
        with closing(connect_index(self.db_path)) as conn, conn:
            result = conn.execute(
                "SELECT 1 FROM emails WHERE email_id = ? AND subject IS NOT NULL", (email_id,)
            ).fetchone()
            return result is not None

    @staticmethod
    def _search_rows(conn: sqlite3.Connection, sql: str, params: list, raise_fts_errors: bool) -> list[tuple]:
        """Run a search. An error in its FTS query means no matches, or ValueError on request."""
        try:
            return conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError as e:
            error_str = str(e).lower()
            if "fts5" in error_str or "match" in error_str or "syntax" in error_str:
                if raise_fts_errors:
                    raise ValueError(f"Invalid search: {e}") from e
                print(f"[db.search] FTS5 error: {printable(e)}", flush=True)
                # Return empty results - caller should check for FTS errors
                return []
            raise

    def search(
        self,
        query: str,
        account: str = None,
        limit: int = 50,
        offset: int = 0,
        sort: str = "relevance",
        tz=None,
        _active_ids: set[str] | None = frozenset(),
        _archived_ids: set[str] | None = None,
        _active: bool | None = None,
        _with_order: bool = False,
        _raise_fts_errors: bool = False,
        _matches_only: bool = False,
        _only_ids: set[str] | None = None,
        _exact_quotes: bool = True,
    ) -> list[tuple]:
        """Search emails.

        Emails without a parsed date follow the dated ones in both date orders,
        and before:/after: never match them, negated or not.

        Args:
            query: Search query (supports from:, subject:, before:, after:, label:, etc.)
            account: Filter to specific account (optional)
            limit: Maximum results
            offset: Number of results to skip (for pagination)
            sort: Sort order - 'relevance', 'date_desc', or 'date_asc'
            tz: Time zone of before:/after: dates (None = the computer's local zone)
            _active: Keep only the emails in _active_ids (True) or only the others (False)
            _with_order: Append each row's sort value and break ties by email_id
            _raise_fts_errors: Raise ValueError instead of returning no matches for invalid FTS
            _matches_only: Return (email_id, email_date, rank) for up to limit matches, unordered;
                rank is None unless sorting a text search by relevance
            _only_ids: Consider only these emails
            _exact_quotes: Match quoted words only as typed, if the index is new enough to tell

        Returns:
            List of (email_id, filename, subject, sender, date_str, snippet, has_attachments)
        """
        with self._connect() as conn:
            # Parse query using the new query parser
            parsed = parse_query(query, tz=tz, exact_quotes=_exact_quotes and _index_format(conn) in EXACT_FORMATS)

            # If there's a parse error, return empty results
            # The caller (web.py or cli) should display parsed.error to the user
            if parsed.has_error():
                return []

            if _active is not None:
                parsed.where_clauses.append("__STATE__" if _active else "__NOT_STATE__")
                parsed.params.append("active")

            # Build WHERE clause for emails table
            where_clauses = []
            params = []

            # Exclude trashed emails from search
            where_clauses.append("e.trashed_at IS NULL")

            if account:
                where_clauses.append("e.account = ?")
                params.append(account)

            if _only_ids is not None:
                where_clauses.append("e.email_id IN (SELECT value FROM json_each(?))")
                params.append(json.dumps(sorted(_only_ids)))

            # Add WHERE clauses from parsed query
            # Handle special markers that need custom handling
            # The first label and recipient terms JOIN below. Repeated and
            # negated terms each become an EXISTS, so none is dropped.
            recipient_email_filter = None
            label_filter = None
            has_recipient = """EXISTS (
                SELECT 1 FROM email_recipients er2
                WHERE er2.email_rowid = e.rowid
                  AND er2.recipient_email = ?
            )"""
            has_label = """EXISTS (
                SELECT 1 FROM email_labels el2
                WHERE el2.email_rowid = e.rowid
                  AND el2.label = ? COLLATE NOCASE
            )"""
            # Lists, not single values: two role terms in one query mean "carries
            # both", and a single variable would silently drop all but the last.
            role_filters = []
            not_role_filters = []
            param_idx = 0

            for clause in parsed.where_clauses:
                if clause in {"__STATE__", "__NOT_STATE__"}:
                    state = parsed.params[param_idx]
                    param_idx += 1
                    identities = _active_ids if state == "active" else _archived_ids
                    if identities is None:
                        predicate = "1"
                    else:
                        table = "search_active_ids" if state == "active" else "search_archived_ids"
                        conn.execute(f"CREATE TEMP TABLE IF NOT EXISTS {table} (id TEXT PRIMARY KEY)")
                        conn.executemany(f"INSERT OR IGNORE INTO {table} VALUES (?)", ((i,) for i in identities))
                        predicate = f"e.email_id IN (SELECT id FROM {table})"
                    where_clauses.append(f"NOT ({predicate})" if clause == "__NOT_STATE__" else predicate)
                elif clause in {"__RECIPIENT_EMAIL__", "__NOT_RECIPIENT_EMAIL__"}:
                    address = parsed.params[param_idx]
                    param_idx += 1
                    if clause == "__RECIPIENT_EMAIL__" and not recipient_email_filter:
                        recipient_email_filter = address
                    else:
                        where_clauses.append(
                            has_recipient if clause == "__RECIPIENT_EMAIL__" else f"NOT {has_recipient}"
                        )
                        params.append(address)
                elif clause in {"__LABEL__", "__NOT_LABEL__"}:
                    label = parsed.params[param_idx]
                    param_idx += 1
                    if clause == "__LABEL__" and (_with_order or _matches_only):
                        # A subquery lists each email once, whatever the case of its labels.
                        where_clauses.append(
                            "e.rowid IN (SELECT email_rowid FROM email_labels WHERE label = ? COLLATE NOCASE)"
                        )
                        params.append(label)
                    elif clause == "__LABEL__" and not label_filter:
                        label_filter = label
                    else:
                        where_clauses.append(has_label if clause == "__LABEL__" else f"NOT {has_label}")
                        params.append(label)
                elif clause == "__ROLE__":
                    role_filters.append(parsed.params[param_idx])
                    param_idx += 1
                elif clause == "__NOT_ROLE__":
                    not_role_filters.append(parsed.params[param_idx])
                    param_idx += 1
                else:
                    where_clauses.append(clause)
                    # Only consume a param if the clause uses one (has ?)
                    if "?" in clause:
                        params.append(parsed.params[param_idx])
                        param_idx += 1

            # Role filters match every provider spelling of the role.
            for role in role_filters:
                match = self._role_match(role)
                if not match:
                    # No label in this archive resolves to the role, so nothing
                    # can match. Skip the query rather than build an empty IN.
                    return []
                where_clauses.append(match[0])
                params.extend(match[1])

            for role in not_role_filters:
                match = self._role_match(role)
                if not match:
                    continue  # Nothing to exclude when the role resolves to nothing
                where_clauses.append(f"NOT {match[0]}")
                params.extend(match[1])

            # Label and recipient filters JOIN their tables. Their clauses and
            # params go on the shared lists so bound values follow SQL order.
            joins = []
            if label_filter:
                joins.append("JOIN email_labels el ON el.email_rowid = e.rowid")
                # An email can hold labels that differ only in case. Keep one of them,
                # so the JOIN returns the email once and the planner can still start from either table.
                where_clauses.append(
                    """el.label = ? COLLATE NOCASE AND NOT EXISTS (
                        SELECT 1 FROM email_labels el3
                        WHERE el3.email_rowid = el.email_rowid
                          AND el3.label < el.label
                          AND el3.label = el.label COLLATE NOCASE
                    )"""
                )
                params.append(label_filter)
            if recipient_email_filter:
                joins.append("JOIN email_recipients er ON er.email_rowid = e.rowid")
                where_clauses.append("er.recipient_email = ?")
                params.append(recipient_email_filter)
            join_sql = " ".join(joins)

            where_sql = " AND ".join(where_clauses) if where_clauses else "1=1"

            # Get FTS query
            fts_query = parsed.fts_query

            # Pages need a fixed order among equal dates, and undated emails are all equal.
            # The date index supplies rowid order; the consolidated search merges by email_id.
            tie = "e.email_id" if _with_order else "e.rowid"
            if sort == "date_asc":
                order_by = f"e.email_date ASC NULLS LAST, {tie} ASC"
            else:  # date_desc, and relevance without FTS
                order_by = f"e.email_date DESC, {tie} DESC"

            if _matches_only:
                rank = "f.rank" if parsed.has_fts() and sort == "relevance" else "NULL"
                fts_join = "JOIN emails_fts f ON f.rowid = e.rowid" if parsed.has_fts() else ""
                fts_match = "f.emails_fts MATCH ? AND " if parsed.has_fts() else ""
                return self._search_rows(
                    conn,
                    f"""
                    SELECT e.email_id, e.email_date, {rank}
                    FROM emails e
                    {fts_join}
                    {join_sql}
                    WHERE {fts_match}{where_sql}
                    LIMIT ?
                    """,
                    ([fts_query] if fts_match else []) + params + [limit],
                    _raise_fts_errors,
                )

            # If there's a text search query, use FTS
            if fts_query.strip():
                if sort == "relevance":
                    order_by = "rank, e.email_id" if _with_order else "rank"
                order_column = ", rank" if sort == "relevance" else ", e.email_date"

                # JOIN with FTS using rowid
                fts_params = [fts_query] + params + [limit, offset]
                results = self._search_rows(
                    conn,
                    f"""
                    SELECT
                        e.email_id,
                        e.filename,
                        e.subject,
                        e.sender,
                        e.date_str,
                        e.snippet,
                        e.has_attachments{order_column if _with_order else ""}
                    FROM emails e
                    JOIN emails_fts f ON f.rowid = e.rowid
                    {join_sql}
                    WHERE f.emails_fts MATCH ?
                      AND {where_sql}
                    ORDER BY {order_by}
                    LIMIT ? OFFSET ?
                    """,
                    fts_params,
                    _raise_fts_errors,
                )
            else:
                # No text search - query emails table only (fast with indexes)
                sql = f"""
                    SELECT
                        e.email_id,
                        e.filename,
                        e.subject,
                        e.sender,
                        e.date_str,
                        e.snippet,
                        e.has_attachments{", e.email_date" if _with_order else ""}
                    FROM emails e
                    {join_sql}
                    WHERE {where_sql}
                    ORDER BY {order_by}
                    LIMIT ? OFFSET ?
                    """
                query_params = params + [limit, offset]

                results = self._search_rows(conn, sql, query_params, _raise_fts_errors)

            return results

    def count_terms(self, terms: list[str]) -> dict[str, int]:
        """Count the messages that hold each FTS5 term, up to 10,000.

        Leaves out terms that occur in no message, or only in trashed or deleted ones.
        """
        counts = {}
        with self._connect() as conn:
            for term in terms:
                count = conn.execute(
                    "SELECT count(*) FROM (SELECT 1 FROM emails_fts WHERE emails_fts MATCH ? LIMIT 10000)", (term,)
                ).fetchone()[0]
                if (
                    count
                    and conn.execute(
                        """SELECT 1 FROM emails_fts f JOIN emails e ON e.rowid = f.rowid
                           WHERE f.emails_fts MATCH ? AND e.trashed_at IS NULL LIMIT 1""",
                        (term,),
                    ).fetchone()
                ):
                    counts[term] = count
        return counts

    # -------------------------------------------------------------------------
    # Statistics
    # -------------------------------------------------------------------------

    def get_thread_member_ids(self, email_id: str) -> list[str]:
        """Return the sorted IDs in a message's thread, always including email_id."""
        with self._connect() as conn:
            return thread_member_ids(conn, email_id)

    def get_email_count(self, account: str = None) -> int:
        """Get quick email count for an account.

        This is faster than get_stats() for just displaying counts.

        Args:
            account: Filter to specific account (optional)

        Returns:
            Number of emails
        """
        with closing(connect_index(self.db_path, timeout=5.0)) as conn, conn:
            if account:
                return conn.execute("SELECT COUNT(*) FROM emails WHERE account = ?", (account,)).fetchone()[0]
            else:
                return conn.execute("SELECT COUNT(*) FROM emails").fetchone()[0]

    def get_stats(self, account: str = None) -> dict:
        """Get archive statistics.

        Args:
            account: Filter to specific account (optional)

        Returns:
            Dictionary with total_emails, indexed_emails, oldest_backup,
            newest_backup, trash_count
        """
        with closing(connect_index(self.db_path, timeout=5.0)) as conn, conn:
            if account:
                row = conn.execute(
                    """SELECT COUNT(*), MIN(downloaded_at), MAX(downloaded_at)
                       FROM emails WHERE account = ? AND trashed_at IS NULL""",
                    (account,),
                ).fetchone()
                email_count, oldest, newest = row
            else:
                row = conn.execute(
                    """SELECT COUNT(*), MIN(downloaded_at), MAX(downloaded_at)
                       FROM emails WHERE trashed_at IS NULL"""
                ).fetchone()
                email_count, oldest, newest = row

            indexed_count = conn.execute(
                "SELECT COUNT(*) FROM emails WHERE indexed_hash IS NOT NULL AND trashed_at IS NULL"
            ).fetchone()[0]

            trash_count = conn.execute("SELECT COUNT(*) FROM emails WHERE trashed_at IS NOT NULL").fetchone()[0]

            return {
                "total_emails": email_count,
                "indexed_emails": indexed_count,
                "oldest_backup": oldest,
                "newest_backup": newest,
                "trash_count": trash_count,
            }

    def has_outdated_index(self) -> bool:
        """Return whether mail was indexed before a change in the form of the index's text."""
        with self._connect() as conn:
            return not _has_current_index(conn) and bool(
                conn.execute("SELECT EXISTS (SELECT 1 FROM emails)").fetchone()[0]
            )

    def has_exact_words(self) -> bool:
        """Return whether the index can match quoted words only as typed."""
        with self._connect() as conn:
            return _index_format(conn) in EXACT_FORMATS

    def clear_index(self) -> None:
        """Clear the full-text search index.

        For contentless FTS5, we drop and recreate the table.
        We also clear the indexed metadata in the emails table.
        """
        with closing(connect_index(self.db_path)) as conn, conn:
            # Clear indexed metadata in emails table
            conn.execute(
                "UPDATE emails SET subject = NULL, sender = NULL, recipients = NULL, date_str = NULL, snippet = NULL"
            )
            reset_search_index(conn)
            conn.commit()

    # -------------------------------------------------------------------------
    # Account Management
    # -------------------------------------------------------------------------

    def get_accounts(self) -> list[str]:
        """Get list of unique accounts in the database."""
        with closing(connect_index(self.db_path)) as conn, conn:
            results = conn.execute("SELECT DISTINCT account FROM emails WHERE account IS NOT NULL").fetchall()
            return [row[0] for row in results]

    def get_email_count_by_account(self) -> dict:
        """Get email count per account.

        Returns:
            Dictionary mapping account to email count
        """
        with closing(connect_index(self.db_path)) as conn, conn:
            results = conn.execute(
                """
                SELECT COALESCE(account, '(legacy)') as acct, COUNT(*)
                FROM emails
                GROUP BY account
                """
            ).fetchall()
            return {row[0]: row[1] for row in results}
