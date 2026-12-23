"""Maintenance commands for ownmail.

This module contains commands for archive maintenance:
- rebuild: Rebuild the search index and populate metadata
- verify: Verify archive integrity (files, hashes, database)
- sync_check: Compare local archive with server
- update_labels: Update labels from server or derive from IMAP folders
- relabel: Re-derive IMAP folder membership for already-archived messages
- reconcile: Move archived mail the current download filter would now reject
"""

import hashlib
import json
import os
import signal
import sqlite3
import stat
import sys
import time
import unicodedata
from collections.abc import Iterable
from contextlib import closing
from datetime import timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

from ownmail import reconcile, roles, sidecar
from ownmail.archive import EmailArchive
from ownmail.database import (
    ArchiveDatabase,
    insert_search_text,
    interruptible_batch,
    reset_search_index,
    set_db_labels,
)
from ownmail.parser import EmailParser
from ownmail.threads import set_thread_inputs


def cmd_rebuild(
    archive: EmailArchive,
    file_path: Path | None = None,
    pattern: str | None = None,
    force: bool = False,
    debug: bool = False,
    only: str | None = None,
) -> None:
    """Rebuild the search index and populate metadata.

    By default, only indexes emails that have changed (content_hash != indexed_hash).
    This makes rebuild resumable - if cancelled, just run again to continue.

    Args:
        archive: EmailArchive instance
        file_path: Index only this specific file
        pattern: Index only files matching this glob pattern (e.g., "2024/09/*")
        force: If True, rebuild all emails regardless of indexed_hash
        debug: If True, show timing info for each email
        only: If 'dates', only populate email_date; if 'index', only rebuild index;
            if 'sidecars', reconcile label sidecar files with the DB (sidecar wins);
            if 'threads', backfill missing thread inputs (all with force) for
            the emails file_path or pattern selects, then regroup every email
    """
    # Dates-only mode: fast path that skips full reindexing
    if only == "dates":
        _populate_dates_only(archive, pattern, force, debug)
        return

    # Sidecars-only mode: reconcile label sidecar files with the DB, without
    # touching FTS/body content
    if only == "sidecars":
        _reconcile_label_sidecars(archive, pattern, debug)
        return

    if only == "threads":
        _backfill_thread_inputs(archive, file_path, pattern, force, debug)
    else:
        _rebuild_index(archive, file_path, pattern, force, debug)
    # Once per run, including after a paused run: membership reflects what was committed.
    archive.refresh_threads()


def _rebuild_index(
    archive: EmailArchive,
    file_path: Path | None,
    pattern: str | None,
    force: bool,
    debug: bool,
) -> None:
    """Index changed emails (or all with force); see cmd_rebuild."""
    print("\n" + "=" * 50)
    print("ownmail - Rebuild")
    print("=" * 50 + "\n")

    db_path = archive.db.db_path

    # Single file mode
    if file_path:
        if not file_path.exists():
            print(f"File not found: {file_path}")
            return

        result = None
        file_path, root = file_path.resolve(), archive.archive_dir.resolve()
        if file_path.is_relative_to(root):
            with closing(sqlite3.connect(db_path)) as conn:
                result = conn.execute(
                    "SELECT email_id FROM emails WHERE filename = ?", (str(file_path.relative_to(root)),)
                ).fetchone()
        if not result:
            print(f"Not in the archive's index: {file_path.name}")
            print("Run 'ownmail scan' to register untracked files in the archive directory.")
            return

        print(f"Indexing: {file_path.name}")
        if _index_single_email(archive, result[0], file_path, debug):
            print("✓ Indexed successfully")
        else:
            print("✗ Failed to index")
        return

    if not pattern and not force and archive.db.has_outdated_index():
        print("An older version of ownmail wrote the search index, so all mail is indexed again.")
        force = True

    # A full rebuild starts from an empty index. Mail that another process adds
    # after this point is indexed there, so the search below leaves it out.
    if force and not pattern:
        print("Rebuilding FTS index...", end="", flush=True)
        with closing(sqlite3.connect(db_path)) as conn, conn:
            reset_search_index(conn)
            conn.execute("UPDATE emails SET subject = NULL")
        print(" done")

    # Build the pattern for matching
    like_pattern = None
    if pattern:
        like_pattern = "%" + pattern.replace("*", "%").replace("?", "_") + "%"

    # Get emails to index
    t0 = time.time()
    print("Finding emails to index...", end="", flush=True)
    with closing(sqlite3.connect(db_path)) as conn, conn:
        if like_pattern:
            if force:
                # Force mode: select ALL matching emails regardless of indexed state
                emails = conn.execute(
                    """SELECT email_id, filename, content_hash, indexed_hash
                       FROM emails
                       WHERE filename LIKE ?""",
                    (like_pattern,),
                ).fetchall()
                print(f" {len(emails)} matching '{pattern}' (force) ({time.time() - t0:.1f}s)")
            else:
                emails = conn.execute(
                    """SELECT email_id, filename, content_hash, indexed_hash
                       FROM emails
                       WHERE filename LIKE ?
                       AND (indexed_hash IS NULL OR content_hash IS NULL OR indexed_hash != content_hash)""",
                    (like_pattern,),
                ).fetchall()
                total_matching = conn.execute(
                    "SELECT COUNT(*) FROM emails WHERE filename LIKE ?", (like_pattern,)
                ).fetchone()[0]
                print(f" {len(emails)} of {total_matching} matching '{pattern}' ({time.time() - t0:.1f}s)")
        else:
            emails = conn.execute(
                """SELECT email_id, filename, content_hash, indexed_hash
                   FROM emails
                   WHERE indexed_hash IS NULL OR content_hash IS NULL OR indexed_hash != content_hash"""
            ).fetchall()
            total_emails = conn.execute("SELECT COUNT(*) FROM emails").fetchone()[0]
            already_indexed = total_emails - len(emails)
            print(f" {len(emails)} emails{' (force)' if force else ''} ({time.time() - t0:.1f}s)")
            if already_indexed > 0:
                print(f"  (skipping {already_indexed} already-indexed)")

    if not emails:
        print("\nAll emails are already indexed. Use --force to rebuild everything.")
        return

    print(f"\nIndexing {len(emails)} emails...")
    print("(Press Ctrl-C to pause - progress is saved, run again to resume)\n")

    success_count = 0
    error_count = 0
    interrupted = False
    start_time = time.time()
    last_commit_count = 0
    COMMIT_INTERVAL = 50  # Commit every N emails

    def signal_handler(signum, frame):
        nonlocal interrupted
        interrupted = True
        print("\n\n⏸ Stopping after current email...")

    # A shared connection makes batching much faster on slow disks.
    with interruptible_batch(db_path, signal_handler) as batch_conn:
        for i, (msg_id, filename, _content_hash, _indexed_hash) in enumerate(emails, 1):
            if interrupted:
                break

            filepath = archive.archive_dir / filename
            short_name = Path(filename).name[:40]

            # Show what we're working on
            print(f"\r\033[K  [{i}/{len(emails)}] {short_name}", end="", flush=True)

            if not filepath.exists():
                print(f"\n  Missing file: {filename}")
                error_count += 1
                continue

            # Index the email (updates emails table, FTS synced via triggers)
            if _index_email_for_rebuild(archive, msg_id, filepath, batch_conn, debug):
                success_count += 1
            else:
                error_count += 1

            # Commit periodically to save progress
            if success_count - last_commit_count >= COMMIT_INTERVAL:
                batch_conn.commit()
                last_commit_count = success_count

            # Calculate and show progress stats after processing
            elapsed = time.time() - start_time
            rate = success_count / elapsed if elapsed > 0 else 0
            remaining = len(emails) - i
            eta = remaining / rate if rate > 0 else 0

            # Format ETA (show "..." for first few to get stable estimate)
            if i < 5:
                eta_str = "..."
            elif eta > 3600:
                eta_str = f"{eta / 3600:.1f}h"
            elif eta > 60:
                eta_str = f"{eta / 60:.0f}m"
            else:
                eta_str = f"{eta:.0f}s"

            # Update progress line
            print(f"\r\033[K  [{i}/{len(emails)}] {rate:.1f}/s | ETA {eta_str:>5} | {short_name}", end="", flush=True)

    elapsed_total = time.time() - start_time
    print("\n" + "-" * 50)
    if interrupted:
        remaining = len(emails) - success_count - error_count
        print("Rebuild Paused!")
        print(f"  Indexed: {success_count} emails in {elapsed_total:.1f}s")
        print(f"  Remaining: {remaining} emails")
        print("\n  Run 'ownmail rebuild' again to resume.")
    else:
        print("Rebuild Complete!")
        print(f"  Indexed: {success_count} emails in {elapsed_total:.1f}s")
    if error_count > 0:
        print(f"  Errors: {error_count}")
    print("-" * 50 + "\n")


def _populate_dates_only(
    archive: EmailArchive,
    pattern: str | None = None,
    force: bool = False,
    debug: bool = False,
) -> None:
    """Populate email_date for emails that are missing it.

    This is a fast path that avoids full reindexing. It reads the date_str
    from the database (or parses the .eml file if date_str is NULL) and
    converts it to a UTC ISO timestamp.

    Args:
        archive: EmailArchive instance
        pattern: Only process files matching this glob pattern
        force: If True, repopulate all dates (not just NULL ones)
        debug: If True, show per-email details
    """
    print("\n" + "=" * 50)
    print("ownmail - Populate Dates")
    print("=" * 50 + "\n")

    db_path = archive.db.db_path

    # Build query
    like_pattern = None
    if pattern:
        like_pattern = "%" + pattern.replace("*", "%").replace("?", "_") + "%"

    t0 = time.time()
    print("Finding emails...", end="", flush=True)
    with closing(sqlite3.connect(db_path)) as conn, conn:
        if like_pattern:
            if force:
                emails = conn.execute(
                    "SELECT email_id, filename, date_str FROM emails WHERE filename LIKE ?", (like_pattern,)
                ).fetchall()
            else:
                emails = conn.execute(
                    "SELECT email_id, filename, date_str FROM emails WHERE email_date IS NULL AND filename LIKE ?",
                    (like_pattern,),
                ).fetchall()
        else:
            if force:
                emails = conn.execute("SELECT email_id, filename, date_str FROM emails").fetchall()
            else:
                emails = conn.execute(
                    "SELECT email_id, filename, date_str FROM emails WHERE email_date IS NULL"
                ).fetchall()
        print(f" {len(emails)} emails ({time.time() - t0:.1f}s)")

    if not emails:
        print("\nAll emails already have dates." + (" Use --force to repopulate." if not force else ""))
        return

    print(f"\nPopulating dates for {len(emails)} emails...")

    success_count = 0
    skipped = 0
    interrupted = False
    start_time = time.time()

    def signal_handler(signum, frame):
        nonlocal interrupted
        interrupted = True
        print("\n\n⏸ Stopping after current email...")

    with interruptible_batch(db_path, signal_handler) as batch_conn:
        for i, (email_id, filename, date_str) in enumerate(emails, 1):
            if interrupted:
                break

            # Try to get date from existing date_str first (fast)
            email_date_iso = None
            if date_str:
                try:
                    msg_date = parsedate_to_datetime(date_str)
                    msg_date_utc = msg_date.astimezone(timezone.utc)
                    email_date_iso = msg_date_utc.strftime("%Y-%m-%dT%H:%M:%S+00:00")
                except Exception:
                    pass

            # If no date_str or parsing failed, try parsing the .eml file
            if not email_date_iso:
                filepath = archive.archive_dir / filename
                if filepath.exists():
                    try:
                        parsed = EmailParser.parse_file(filepath=filepath)
                        if parsed["date_str"]:
                            msg_date = parsedate_to_datetime(parsed["date_str"])
                            msg_date_utc = msg_date.astimezone(timezone.utc)
                            email_date_iso = msg_date_utc.strftime("%Y-%m-%dT%H:%M:%S+00:00")
                    except Exception:
                        pass

            if email_date_iso:
                if force:
                    batch_conn.execute(
                        "UPDATE emails SET email_date = ? WHERE email_id = ?", (email_date_iso, email_id)
                    )
                else:
                    batch_conn.execute(
                        "UPDATE emails SET email_date = COALESCE(email_date, ?) WHERE email_id = ?",
                        (email_date_iso, email_id),
                    )
                success_count += 1
            else:
                skipped += 1
                if debug:
                    print(f"\n  No date for: {filename}")

            # Commit every 200 emails
            if (success_count + skipped) % 200 == 0:
                batch_conn.commit()

            if i % 100 == 0 or i == len(emails):
                elapsed = time.time() - start_time
                rate = i / elapsed if elapsed > 0 else 0
                print(f"\r\033[K  [{i}/{len(emails)}] {rate:.0f}/s", end="", flush=True)

    elapsed_total = time.time() - start_time
    print("\n" + "-" * 50)
    if interrupted:
        print("Populate Dates Paused!")
        print("\n  Run 'ownmail rebuild --date-only' again to resume.")
    else:
        print("Populate Dates Complete!")
    print(f"  Updated: {success_count} emails in {elapsed_total:.1f}s")
    if skipped:
        print(f"  Skipped (no parseable date): {skipped}")
    print("-" * 50 + "\n")


def _backfill_thread_inputs(
    archive: EmailArchive,
    file_path: Path | None,
    pattern: str | None,
    force: bool,
    debug: bool,
) -> None:
    """Store thread inputs for owned emails that lack them.

    Parses each .eml the way rebuild indexing does, so the inputs match what
    indexing writes. Trashed emails are included, as rebuild indexes them too.

    Args:
        archive: EmailArchive instance
        file_path: Consider only this indexed file; pattern is then ignored
        pattern: Consider only files matching this glob pattern (e.g., "2024/09/*")
        force: If True, re-derive inputs for every email considered
        debug: If True, show per-email details
    """
    print("\n" + "=" * 50)
    print("ownmail - Backfill Thread Inputs")
    print("=" * 50 + "\n")

    db_path = archive.db.db_path

    t0 = time.time()
    print("Finding emails...", end="", flush=True)
    conditions = []
    params = []
    if file_path:
        if not file_path.exists():
            print(f"\nFile not found: {file_path}")
            return
        try:
            # Resolve the directory only: the index stores a symlinked file under its own name.
            rel_path = (file_path.parent.resolve() / file_path.name).relative_to(archive.archive_dir.resolve())
        except ValueError:
            print(f"\nFile is outside the archive: {file_path}")
            return
        conditions.append("filename = ?")
        params.append(str(rel_path))
    elif pattern:
        conditions.append("filename LIKE ?")
        params.append("%" + pattern.replace("*", "%").replace("?", "_") + "%")
    selected = " AND ".join(conditions) or "1"
    with closing(sqlite3.connect(db_path)) as conn, conn:
        if file_path and not conn.execute(f"SELECT 1 FROM emails WHERE {selected}", params).fetchone():
            print(f"\nFile is not in the index: {file_path}")
            return
        if not force:
            selected += " AND email_id NOT IN (SELECT email_id FROM thread_inputs)"
        emails = conn.execute(f"SELECT email_id, filename FROM emails WHERE {selected}", params).fetchall()
        print(f" {len(emails)} emails ({time.time() - t0:.1f}s)")

    if not emails:
        print("\nNo emails to update." + (" Use --force to re-derive stored inputs." if not force else ""))
        return

    print(f"\nDeriving thread inputs for {len(emails)} emails...")

    success_count = 0
    skipped = 0
    interrupted = False
    start_time = time.time()

    def signal_handler(signum, frame):
        nonlocal interrupted
        interrupted = True
        print("\n\n⏸ Stopping after current email...")

    with interruptible_batch(db_path, signal_handler) as batch_conn:
        for i, (email_id, filename) in enumerate(emails, 1):
            if interrupted:
                break

            try:
                parsed = EmailParser.parse_file(content=(archive.archive_dir / filename).read_bytes())
            except Exception as e:
                # One unreadable or unparseable message must not stop the backfill.
                skipped += 1
                print(f"\n  Skipped {filename}: {e.__class__.__name__}")
            else:
                set_thread_inputs(batch_conn, email_id, parsed["thread_inputs"])
                success_count += 1
                if debug:
                    print(f"\n  Derived: {filename}")

            # Commit every 200 emails
            if (success_count + skipped) % 200 == 0:
                batch_conn.commit()

            if i % 100 == 0 or i == len(emails):
                elapsed = time.time() - start_time
                rate = i / elapsed if elapsed > 0 else 0
                print(f"\r\033[K  [{i}/{len(emails)}] {rate:.0f}/s", end="", flush=True)

    elapsed_total = time.time() - start_time
    print("\n" + "-" * 50)
    if interrupted:
        print("Backfill Thread Inputs Paused!")
        if force:
            # Nothing records which rows a forced run re-derived, so the next one selects them all again.
            print("\n  A forced run starts over each time: run the same command again,")
            print("  or add --pattern to re-derive the archive in parts.")
        else:
            print("\n  Run the same command again to resume.")
    else:
        print("Backfill Thread Inputs Complete!")
    print(f"  Updated: {success_count} emails in {elapsed_total:.1f}s")
    if skipped:
        print(f"  Skipped (unreadable or unparseable file): {skipped}")
    print("-" * 50 + "\n")


def _reconcile_label_sidecars(
    archive: EmailArchive,
    pattern: str | None = None,
    debug: bool = False,
) -> None:
    """Reconcile per-email label sidecar files with the email_labels table.

    Sidecar files are the source of truth for labels/tags. For each email:
    - If a sidecar already exists, its labels overwrite whatever is in the
      DB (sidecar wins on divergence).
    - If no sidecar exists yet (e.g. an archive downloaded before sidecars
      existed), one is created from the email's current DB labels
      (one-time migration/backfill).
    - Labels recording ephemeral client state (``UNREAD``, left by Gmail
      syncs from before ownmail stopped capturing read/unread) are dropped
      from both, so old archives converge on what a fresh sync produces.

    This makes the DB a fully rebuildable cache of the sidecar files: if
    the DB were lost, `rebuild --sidecars-only` on a fresh DB (after a
    plain `rebuild`) would restore all label state from disk.
    """
    print("\n" + "=" * 50)
    print("ownmail - Reconcile Label Sidecars")
    print("=" * 50 + "\n")

    db_path = archive.db.db_path

    like_pattern = None
    if pattern:
        like_pattern = "%" + pattern.replace("*", "%").replace("?", "_") + "%"

    t0 = time.time()
    print("Finding emails...", end="", flush=True)
    with closing(sqlite3.connect(db_path)) as conn, conn:
        if like_pattern:
            emails = conn.execute(
                "SELECT rowid, email_id, filename, email_date FROM emails WHERE filename LIKE ?", (like_pattern,)
            ).fetchall()
        else:
            emails = conn.execute("SELECT rowid, email_id, filename, email_date FROM emails").fetchall()
    print(f" {len(emails)} emails ({time.time() - t0:.1f}s)")

    if not emails:
        print("\nNo emails to reconcile.")
        return

    backfilled = 0
    reconciled = 0
    purged = 0
    unchanged = 0
    missing_files = 0
    start_time = time.time()

    conn = sqlite3.connect(db_path)
    try:
        for i, (rowid, _email_id, filename, email_date) in enumerate(emails, 1):
            filepath = archive.archive_dir / filename
            if not filepath.exists():
                missing_files += 1
                continue

            db_labels = [
                row[0]
                for row in conn.execute(
                    "SELECT label FROM email_labels WHERE email_rowid = ? ORDER BY label", (rowid,)
                ).fetchall()
            ]

            sidecar_labels = sidecar.read_labels(filepath)
            changed = False

            if sidecar_labels is None:
                # No sidecar yet - back-fill it from current DB state.
                sidecar_labels = [lbl for lbl in db_labels if lbl not in roles.EPHEMERAL_LABELS]
                sidecar.write_labels(filepath, sidecar_labels)
                backfilled += 1
                changed = True
                if debug:
                    print(f"\n  Backfilled sidecar for {filename}: {sidecar_labels}")
            else:
                kept = [lbl for lbl in sidecar_labels if lbl not in roles.EPHEMERAL_LABELS]
                if kept != sidecar_labels:
                    # Read/unread is no longer archived - drop it from the sidecar.
                    sidecar.write_labels(filepath, kept)
                    if debug:
                        print(f"\n  Purged ephemeral labels from {filename}: {sidecar_labels} -> {kept}")
                    sidecar_labels = kept
                    purged += 1
                    changed = True

            if sorted(sidecar_labels) != sorted(db_labels):
                # Sidecar wins - rewrite the DB to match it.
                set_db_labels(conn, rowid, sidecar_labels, email_date)
                reconciled += 1
                changed = True
                if debug:
                    print(f"\n  Reconciled {filename}: DB {db_labels} -> sidecar {sidecar_labels}")

            if not changed:
                unchanged += 1

            if i % 200 == 0:
                conn.commit()

            if i % 100 == 0 or i == len(emails):
                elapsed = time.time() - start_time
                rate = i / elapsed if elapsed > 0 else 0
                print(f"\r\033[K  [{i}/{len(emails)}] {rate:.0f}/s", end="", flush=True)
    finally:
        with closing(conn):
            conn.commit()

    elapsed_total = time.time() - start_time
    print("\n" + "-" * 50)
    print("Reconcile Complete!")
    print(f"  Backfilled (new sidecar written): {backfilled}")
    print(f"  Purged (ephemeral labels dropped): {purged}")
    print(f"  Reconciled (DB updated from sidecar): {reconciled}")
    print(f"  Unchanged: {unchanged}")
    if missing_files:
        print(f"  Skipped (file missing on disk): {missing_files}")
    print(f"  Done in {elapsed_total:.1f}s")
    print("-" * 50 + "\n")


def _index_single_email(
    archive: EmailArchive,
    email_id: str,
    filepath: Path,
    debug: bool = False,
) -> bool:
    """Index a single email file."""
    try:
        content = filepath.read_bytes()
        content_hash = hashlib.sha256(content).hexdigest()
        parsed = EmailParser.parse_file(content=content)

        # Compute email_date from parsed date_str
        email_date_iso = None
        date_str = parsed["date_str"]
        if date_str:
            try:
                msg_date = parsedate_to_datetime(date_str)
                msg_date_utc = msg_date.astimezone(timezone.utc)
                email_date_iso = msg_date_utc.strftime("%Y-%m-%dT%H:%M:%S+00:00")
            except Exception:
                pass

        with closing(sqlite3.connect(archive.db.db_path)) as conn, conn:
            archive.db.index_email(
                email_id=email_id,
                subject=parsed["subject"],
                sender=parsed["sender"],
                recipients=parsed["recipients"],
                date_str=parsed["date_str"],
                body=parsed["body"],
                snippet=parsed["snippet"],
                attachments=parsed["attachments"],
                labels=sidecar.read_labels(filepath),
                conn=conn,
                email_date=email_date_iso,
                thread_inputs=parsed["thread_inputs"],
            )
            conn.execute(
                "UPDATE emails SET indexed_hash = ?, content_hash = COALESCE(content_hash, ?) WHERE email_id = ?",
                (content_hash, content_hash, email_id),
            )
        return True
    except Exception as e:
        print(f"\n  Error indexing {filepath.name}: {e}")
        return False


def _index_email_for_rebuild(
    archive: EmailArchive,
    email_id: str,
    filepath: Path,
    conn: sqlite3.Connection,
    debug: bool = False,
) -> bool:
    """Index email during rebuild (uses batch connection)."""
    try:
        # Read file once for both parsing and hashing
        with open(filepath, "rb") as f:
            content = f.read()

        content_hash = hashlib.sha256(content).hexdigest()
        parsed = EmailParser.parse_file(content=content)

        if not conn.in_transaction:
            # A transaction that starts by reading fails once another process writes.
            # Parsing comes first, because other writers wait from here on.
            conn.execute("BEGIN IMMEDIATE")
        # A message that fails partway must not count as indexed, or later rebuilds skip it.
        conn.execute("SAVEPOINT message")
    except Exception as e:
        print(f"\n  Error indexing {filepath.name}: {e}")
        return False
    try:
        labels_list = sidecar.read_labels(filepath)
        if labels_list is None:
            existing_labels_rows = conn.execute(
                "SELECT el.label FROM email_labels el JOIN emails e ON e.rowid = el.email_rowid WHERE e.email_id = ?",
                (email_id,),
            ).fetchall()
            labels_list = [row[0] for row in existing_labels_rows]
        recipients = parsed["recipients"]

        # recipient_emails normalized table is populated below

        # Check if has attachments
        attachments = parsed["attachments"]
        has_attachments = 1 if attachments else 0

        # Compute email_date from parsed date_str
        email_date_iso = None
        date_str = parsed["date_str"]
        if date_str:
            try:
                msg_date = parsedate_to_datetime(date_str)
                msg_date_utc = msg_date.astimezone(timezone.utc)
                email_date_iso = msg_date_utc.strftime("%Y-%m-%dT%H:%M:%S+00:00")
            except Exception:
                pass

        # Update metadata in emails table and get rowid in one query
        row = conn.execute(
            """
            UPDATE emails SET
                subject = ?,
                sender = ?,
                recipients = ?,
                date_str = ?,
                snippet = ?,
                indexed_hash = ?,
                content_hash = COALESCE(content_hash, ?),
                has_attachments = ?,
                email_date = COALESCE(email_date, ?)
            WHERE email_id = ?
            RETURNING rowid
            """,
            (
                parsed["subject"],
                parsed["sender"],
                recipients,
                parsed["date_str"],
                parsed["snippet"],
                content_hash,
                content_hash,
                has_attachments,
                email_date_iso,
                email_id,
            ),
        ).fetchone()

        # Insert into FTS and normalized tables
        if row:
            rowid = row[0]

            insert_search_text(
                conn, rowid, parsed["subject"], parsed["sender"], recipients, parsed["body"], attachments
            )

            # Populate email_recipients normalized table
            conn.execute("DELETE FROM email_recipients WHERE email_rowid = ?", (rowid,))
            if recipients:
                normalized = ArchiveDatabase._normalize_recipients(recipients)
                if normalized:
                    for email_addr in normalized.strip(",").split(","):
                        email_addr = email_addr.strip()
                        if email_addr:
                            conn.execute(
                                "INSERT OR IGNORE INTO email_recipients (email_rowid, recipient_email) VALUES (?, ?)",
                                (rowid, email_addr),
                            )

            # Populate email_labels normalized table
            # Get email_date from emails table for the covering index
            email_date_row = conn.execute("SELECT email_date FROM emails WHERE rowid = ?", (rowid,)).fetchone()
            email_date = email_date_row[0] if email_date_row else None

            set_db_labels(conn, rowid, labels_list, email_date)
            set_thread_inputs(conn, email_id, parsed["thread_inputs"])

        return True
    except Exception as e:
        conn.execute("ROLLBACK TO message")
        print(f"\n  Error indexing {filepath.name}: {e}")
        return False
    finally:
        conn.execute("RELEASE message")


# Ends the name of a file that verify is about to delete. It is not .eml, so no
# other command takes the file for mail.
_ASIDE = ".duplicate"


def _remove_duplicates(conn: sqlite3.Connection, archive_dir: Path) -> tuple[int, int, list[str]]:
    """Delete extra copies of archived files, comparing bytes because recorded hashes can be wrong.

    Of files with the same bytes, one outside Trash stays before one in Trash,
    which empties itself, then the one trashed last, and then the newest. All
    survivors are chosen before anything is deleted. An entry goes only after
    its file, so a file that is kept also keeps its entry, and the next run
    finishes an interrupted one.

    Returns the numbers of removed entries and files, and descriptions of files
    that share a recorded hash but were kept.
    """
    archive_dir = archive_dir.resolve()
    survivors = {}  # Contents -> (rowid, filename)
    extra = {}  # (filename, contents) -> rowids
    sharing = {}  # Recorded hash -> the different contents of its files
    kept = []
    for rowid, filename, recorded in conn.execute(
        """SELECT rowid, filename, content_hash FROM emails
           WHERE content_hash IN (SELECT content_hash FROM emails GROUP BY content_hash HAVING COUNT(*) > 1)
           ORDER BY trashed_at IS NOT NULL, trashed_at DESC, rowid DESC"""
    ).fetchall():
        try:
            contents = _file_digest(archive_dir, filename)
        except OSError as e:
            kept.append(f"{filename} ({e.strerror})")
            continue
        except ValueError:  # The name holds a null character
            kept.append(f"{filename!r} (not a file name)")
            continue
        sharing.setdefault(recorded, {})[contents] = None
        if survivors.setdefault(contents, (rowid, filename))[0] != rowid:
            extra.setdefault((filename, contents), []).append(rowid)
    for different in sharing.values():
        if len(different) > 1:
            kept.append(f"{', '.join(survivors[contents][1] for contents in different)} (different messages)")

    similar = {}  # Name key -> rowids
    version = None  # Changes when another connection writes
    removed_entries = removed_files = 0
    for (filename, contents), rowids in extra.items():
        with conn:
            # Lock first, so that the entries cannot change before their file is gone
            try:
                conn.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as e:
                kept.append(f"{filename} and any later copies ({e})")
                break
            if version != (version := conn.execute("PRAGMA data_version").fetchone()[0]):
                similar = {}
                for rowid, name in conn.execute("SELECT rowid, filename FROM emails WHERE filename IS NOT NULL"):
                    similar.setdefault(_name_key(name), []).append(rowid)
            # An entry that stays can name the same file in another way.
            try:
                naming = {
                    rowid: name
                    for rowid, name in conn.execute(
                        "SELECT rowid, filename FROM emails WHERE rowid IN (SELECT value FROM json_each(?))",
                        (json.dumps(similar.get(_name_key(filename), [])),),
                    )
                    if name == filename or _is_same_file(archive_dir / filename, archive_dir / name)
                }
            except OSError as e:
                kept.append(f"{filename} ({e.strerror})")
                continue
            rowids = [rowid for rowid in rowids if naming.get(rowid) == filename]
            if not rowids:
                kept.append(f"{filename} (changed during this check)")
                continue
            if naming.keys() <= set(rowids):
                try:
                    if not _delete_copy(archive_dir, filename, survivors[contents][1], contents):
                        kept.append(f"{filename} (changed during this check)")
                        continue
                except OSError as e:
                    kept.append(f"{filename} ({e.strerror})")
                    continue
                removed_files += 1
            if not removed_entries:
                reset_search_index(conn)
            for rowid in rowids:
                conn.execute("DELETE FROM email_labels WHERE email_rowid = ?", (rowid,))
                conn.execute("DELETE FROM email_recipients WHERE email_rowid = ?", (rowid,))
                conn.execute("DELETE FROM emails WHERE rowid = ?", (rowid,))
        removed_entries += len(rowids)
    return removed_entries, removed_files, kept


def _name_key(filename: str) -> str:
    """Return a value that is equal for names that some disk takes for one file, such as `./A.eml` and `a.eml`."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFD", os.path.normpath(filename)).casefold())


def _is_same_file(path: Path, other: Path) -> bool:
    """Tell whether two names lead to one file. Raises OSError when it cannot look."""
    try:
        return os.path.samestat(path.lstat(), other.lstat())
    except (FileNotFoundError, NotADirectoryError, ValueError):  # ValueError for a null character in the name
        return False


def _is_any_of(path: Path, others: Iterable[Path], unsure: bool) -> bool:
    """Tell whether a file is one of the others, or return `unsure` when that cannot be found out."""
    try:
        return any(_is_same_file(path, other) for other in others)
    except OSError:
        return unsure


def _read_file(path: Path) -> bytes:
    """Read a file, but nothing that could block, such as a named pipe."""
    if not stat.S_ISREG(path.stat().st_mode):
        raise OSError(None, "is not a file")
    return path.read_bytes()


def _file_digest(archive_dir: Path, filename: str) -> bytes:
    """Hash an archived file, but not a link, which can lead elsewhere or to the only copy."""
    path = archive_dir / filename
    if not stat.S_ISREG(path.lstat().st_mode) or not path.resolve(strict=True).is_relative_to(archive_dir):
        raise OSError(None, "is a link, or outside the archive")
    return hashlib.sha256(path.read_bytes()).digest()


def _name_is_free(path: Path) -> bool:
    """Tell whether nothing has this name. Path.exists would also say so when it cannot look."""
    try:
        path.lstat()
    except FileNotFoundError:
        return True
    return False


def _delete_copy(archive_dir: Path, filename: str, survivor: str, contents: bytes) -> bool:
    """Delete a file if it and its survivor still have the given contents.

    The file is renamed before the comparison, so a file that another command
    puts in its place meanwhile is never the one deleted. It gets its name back
    if it stays, or from the next `verify --fix` if this run is killed.
    """
    path = archive_dir / filename
    aside = path.with_name(path.name + _ASIDE)
    if not _name_is_free(aside):
        raise OSError(None, f"{aside.name} is in the way")
    path.rename(aside)
    deleted = False
    try:
        if _file_digest(archive_dir, filename + _ASIDE) != contents:
            return False
        try:
            if _file_digest(archive_dir, survivor) != contents:
                return False
        except OSError as e:
            raise OSError(e.errno, f"its copy {survivor}: {e.strerror}") from e
        aside.unlink()
        deleted = True
        return True
    finally:
        if not deleted:
            _restore_name(aside)


def _restore_name(aside: Path) -> bool:
    """Give a file that was set aside its name back, unless something newer has it."""
    path = aside.with_name(aside.name.removesuffix(_ASIDE))
    file = aside.lstat()
    if not stat.S_ISREG(file.st_mode):
        return False
    try:
        path.hardlink_to(aside)  # Unlike a rename, never replaces a file
    except FileExistsError:
        # The same file has both names if a run was killed before the last step.
        # A link to it is not the same file, and must not outlive it.
        if not os.path.samestat(path.lstat(), file):
            return False
    except OSError:  # The disk has no hard links
        if not _name_is_free(path):
            return False
        aside.rename(path)
        return True
    aside.unlink()
    return True


def _verify_single_file(args: tuple) -> tuple:
    """Verify a single file's hash. Returns (status, filename).

    Status: 'ok', 'missing', 'set_aside', 'corrupted', 'unreadable', 'no_hash'
    """
    archive_dir, filename, stored_hash = args

    filepath = archive_dir / filename

    try:
        current_hash = hashlib.sha256(_read_file(filepath)).hexdigest()
    except (FileNotFoundError, NotADirectoryError):
        # A folder that cannot be listed can hide the file that a killed run set aside
        return ("set_aside" if os.path.lexists(archive_dir / f"{filename}{_ASIDE}") else "missing", filename)
    except (OSError, ValueError):  # ValueError for a null character in the name
        return ("unreadable", filename)

    if not stored_hash:
        return ("no_hash", filename)

    if current_hash == stored_hash:
        return ("ok", filename)
    else:
        return ("corrupted", filename)


def _find_trash_labelled(db_path: Path, gmail_accounts: frozenset[str]) -> list[tuple[str, str, int]]:
    """Find archived emails carrying a label that means trash or spam.

    These are emails downloaded before ownmail could recognize the source
    folder as trash/spam — a server naming its trash anything other than
    '[Gmail]/Trash' used to sync straight into the archive.

    Resolution is by name only: the SPECIAL-USE flags that identified the
    folder at sync time aren't kept in the archive. That makes this a report
    and not a fix — on a plain IMAP server, a user folder genuinely named
    'Junk' looks identical here. Gmail names its system labels exactly, so
    its user labels are never reported.

    Emails already in ownmail's local trash are skipped; they've been dealt
    with.

    Args:
        db_path: Archive database
        gmail_accounts: Accounts whose labels use Gmail's exact vocabulary

    Returns:
        List of (label, account, count), largest first
    """
    with closing(sqlite3.connect(db_path)) as conn, conn:
        rows = conn.execute(
            """
            SELECT el.label, e.account, COUNT(*)
            FROM email_labels el
            JOIN emails e ON e.rowid = el.email_rowid
            WHERE e.trashed_at IS NULL
            GROUP BY el.label, e.account
            """
        ).fetchall()

    hits = [
        (label, account or "(unknown)", count)
        for label, account, count in rows
        if roles.role_for_label(label, gmail=account in gmail_accounts) in (roles.TRASH, roles.SPAM)
    ]
    return sorted(hits, key=lambda row: row[2], reverse=True)


def cmd_verify(archive: EmailArchive, fix: bool = False, verbose: bool = False) -> None:
    """Verify archive integrity: files, hashes, and database health.

    Checks:
    - File integrity (missing files, hash mismatches)
    - Moved/renamed files (missing + orphaned with matching hash)
    - Orphaned files (on disk but not indexed)
    - Database health (missing metadata, FTS sync, stale hashes)
    - System labels (emails wrongly archived from a trash/spam folder)

    With --fix:
    - Updates DB paths for moved/renamed files
    - Removes DB rows for files that no longer exist on disk
    - Deletes duplicate files, which is the only step that deletes mail: a file
      goes only when another archived file holds the same bytes. A copy outside
      Trash stays before one in Trash, then the one trashed last, then the newest.
    """
    import time
    from concurrent.futures import ThreadPoolExecutor, as_completed

    print("\n" + "=" * 50)
    print("ownmail - Verify")
    print("=" * 50 + "\n")

    total_start = time.time()
    issues_found = 0
    issues_fixed = 0

    db_path = archive.db.db_path

    # ── Phase 1: File integrity ──────────────────────────────────────────

    # Files that a killed run set aside. One without .eml counts only if the index has
    # its original name, and none that the index has as mail of its own.
    with closing(sqlite3.connect(db_path)) as conn, conn:
        names = [row[0] for row in conn.execute("SELECT filename FROM emails")]
    root = archive.archive_dir.resolve()
    own_mail = [archive.archive_dir / name for name in names if name.lower().endswith(_ASIDE)]
    leftovers = {
        path
        for path in (archive.archive_dir / f"{name}{_ASIDE}" for name in names)
        if path.name.removesuffix(_ASIDE).strip(".")  # Not a folder, such as emails/
        and path.is_relative_to(archive.archive_dir)
        and not path.name.lower().endswith(f".eml{_ASIDE}")
        and os.path.lexists(path)
        and path.parent.resolve().is_relative_to(root)
    }
    leftovers.update(
        path for path in archive.archive_dir.rglob(f"*{_ASIDE}") if path.name.lower().endswith(f".eml{_ASIDE}")
    )
    leftovers = sorted(path for path in leftovers if not _is_any_of(path, own_mail, unsure=True))
    if fix:
        still_aside = []
        for path in leftovers:
            try:
                restored = _restore_name(path)
            except OSError:
                restored = False
            if not restored:
                still_aside.append(path)
        leftovers = still_aside
    set_aside = {str(path.relative_to(archive.archive_dir)).removesuffix(_ASIDE) for path in leftovers}

    with closing(sqlite3.connect(db_path)) as conn, conn:
        emails = conn.execute("SELECT email_id, filename, content_hash FROM emails").fetchall()

    total = len(emails)
    ok_count = 0
    missing_count = 0
    corrupted_count = 0
    no_hash_count = 0
    corrupted_files = []
    unreadable_files = []
    missing_files = []
    missing_entries = []  # (email_id, filename)
    missing_hashes = {}  # content_hash -> (filename, email_id)
    indexed_files = set()

    if total == 0:
        print("No emails in database.\n")
    else:
        print(f"1. Verifying {total} files...\n")

        work_items = []
        for email_id, filename, stored_hash in emails:
            indexed_files.add(filename)
            work_items.append((email_id, (archive.archive_dir, filename, stored_hash)))

        completed = 0
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = {executor.submit(_verify_single_file, item): (eid, item[2]) for eid, item in work_items}

            for future in as_completed(futures):
                completed += 1
                print(f"  [{completed}/{total}] Verifying...\033[K", end="\r")

                status, filename = future.result()
                eid, stored_hash = futures[future]
                if status == "set_aside" and _is_any_of(
                    archive.archive_dir / f"{filename}{_ASIDE}", own_mail, unsure=False
                ):
                    status = "missing"
                if status == "ok":
                    ok_count += 1
                elif status == "set_aside":  # Keeps its entry
                    if str(Path(filename)) not in set_aside:
                        unreadable_files.append(filename)
                elif status == "missing":
                    missing_count += 1
                    missing_files.append(filename)
                    missing_entries.append((eid, filename))
                    if stored_hash:
                        missing_hashes[stored_hash] = (filename, eid)
                elif status == "corrupted":
                    corrupted_count += 1
                    corrupted_files.append(filename)
                elif status == "unreadable":
                    unreadable_files.append(filename)
                elif status == "no_hash":
                    no_hash_count += 1

    # Orphaned files
    print("\n  Scanning for orphaned files...\033[K", end="\r")
    orphaned_files = []
    registered = {}
    for filename in indexed_files:
        registered.setdefault(_name_key(filename), []).append(archive.archive_dir / filename)
    for subdir in ["emails", "sources"]:
        check_dir = archive.archive_dir / subdir
        if check_dir.exists():
            for eml_file in check_dir.rglob("*.eml"):
                rel_path = str(eml_file.relative_to(archive.archive_dir))
                if rel_path not in indexed_files and not _is_any_of(
                    eml_file, registered.get(_name_key(rel_path), ()), unsure=False
                ):
                    orphaned_files.append(rel_path)

    # Detect moved/renamed files by matching hashes
    moved_files = []  # (old_path, new_path, email_id)
    if missing_hashes and orphaned_files:
        remaining_orphans = []
        for orphan_path in orphaned_files:
            orphan_full = archive.archive_dir / orphan_path
            try:
                orphan_hash = hashlib.sha256(_read_file(orphan_full)).hexdigest()
            except OSError:
                remaining_orphans.append(orphan_path)
                continue

            if orphan_hash in missing_hashes:
                old_path, eid = missing_hashes.pop(orphan_hash)
                moved_files.append((old_path, orphan_path, eid))
                missing_files.remove(old_path)
                missing_entries.remove((eid, old_path))
                missing_count -= 1
            else:
                remaining_orphans.append(orphan_path)
        orphaned_files = remaining_orphans

    # Report file results
    print(f"\n  ✓ OK: {ok_count}")
    if no_hash_count > 0:
        issues_found += 1
        print(f"  ? No hash stored: {no_hash_count}")
    if moved_files:
        issues_found += 1
        moved_labels = [f"{old} → {new}" for old, new, _ in moved_files]
        _print_file_list(moved_labels, "⟳ Moved/renamed", verbose)
        if fix:
            with closing(sqlite3.connect(db_path)) as conn, conn:
                for _old_path, new_path, eid in moved_files:
                    conn.execute(
                        "UPDATE emails SET filename = ? WHERE email_id = ?",
                        (new_path, eid),
                    )
                conn.commit()
            issues_fixed += 1
            print(f"    → Updated {len(moved_files)} DB paths")
    if missing_count > 0:
        issues_found += 1
        _print_file_list(missing_files, "✗ Missing from disk", verbose)
        if fix:
            with closing(sqlite3.connect(db_path)) as conn, conn:
                # Collect affected accounts before deleting
                affected_accounts = set()
                removed = 0
                for entry in missing_entries:  # One that got another name meanwhile stays
                    for (account,) in conn.execute(
                        "DELETE FROM emails WHERE email_id = ? AND filename = ? RETURNING account", entry
                    ).fetchall():
                        removed += 1
                        if account:
                            affected_accounts.add(account)
                # Also reset sync state in the same transaction
                for account in affected_accounts:
                    conn.execute(
                        "DELETE FROM sync_state WHERE substr(key, 1, length(?1)) = ?1",
                        (f"{account}/",),
                    )
                conn.commit()
            issues_fixed += 1
            print(f"    → Removed {removed} stale DB entries")
            if affected_accounts:
                print(
                    f"    → Reset sync state for {len(affected_accounts)} account(s) (next backup will do a full sync)"
                )
    if leftovers:
        issues_found += 1
        names = [str(path.relative_to(archive.archive_dir)) for path in leftovers]
        _print_file_list(names, "? Set aside by an interrupted --fix", verbose)
    if len(orphaned_files) > 0:
        issues_found += 1
        _print_file_list(orphaned_files, "? On disk but not indexed", verbose)
    if corrupted_count > 0:
        issues_found += 1
        _print_file_list(corrupted_files, "✗ CORRUPTED (hash mismatch)", verbose)
    if unreadable_files:
        issues_found += 1
        _print_file_list(unreadable_files, "✗ Cannot be read", verbose)

    # ── Phase 2: Database health ─────────────────────────────────────────

    print("\n2. Checking database...\n")

    outdated_index = archive.db.has_outdated_index()

    with closing(sqlite3.connect(db_path)) as conn, conn:
        # Missing metadata
        missing_metadata = conn.execute(
            "SELECT COUNT(*) FROM emails WHERE subject IS NULL OR indexed_hash IS NULL"
        ).fetchone()[0]

        if missing_metadata > 0:
            issues_found += 1
            print(f"  ✗ {missing_metadata} emails missing metadata (not indexed)")
        else:
            print("  ✓ All emails have metadata")

        # Hash mismatches (indexed_hash vs content_hash)
        hash_mismatches = conn.execute("""
            SELECT COUNT(*) FROM emails
            WHERE content_hash IS NOT NULL
              AND indexed_hash IS NOT NULL
              AND content_hash != indexed_hash
        """).fetchone()[0]

        if hash_mismatches > 0:
            issues_found += 1
            print(f"  ✗ {hash_mismatches} emails with stale index")
        else:
            print("  ✓ All indexed emails up to date")

        if outdated_index:
            issues_found += 1
            print("  ✗ Search index written by an older version of ownmail; some searches miss mail")
        else:
            print("  ✓ Search index has the current form")

        # Missing hashes
        null_content_hash = conn.execute("SELECT COUNT(*) FROM emails WHERE content_hash IS NULL").fetchone()[0]

        if null_content_hash > 0:
            issues_found += 1
            print(f"  ? {null_content_hash} emails without content hash")
        else:
            print("  ✓ All emails have hashes")

        # Duplicate content (same content_hash, different email_id)
        dup_rows = conn.execute("""
            SELECT content_hash, COUNT(*) as cnt
            FROM emails
            WHERE content_hash IS NOT NULL
            GROUP BY content_hash
            HAVING cnt > 1
        """).fetchall()
        dup_count = sum(cnt - 1 for _, cnt in dup_rows)
        not_duplicates = []

        if dup_count > 0:
            issues_found += 1
            print(f"  ✗ {dup_count} duplicate emails ({len(dup_rows)} unique messages duplicated)")
            if verbose:
                for content_hash, _cnt in dup_rows[:10]:
                    rows = conn.execute(
                        "SELECT email_id, provider_id, filename FROM emails WHERE content_hash = ?", (content_hash,)
                    ).fetchall()
                    for eid, pid, fn in rows:
                        print(f"      {eid} | {pid} | {fn}")
                if len(dup_rows) > 10:
                    print(f"      ... and {len(dup_rows) - 10} more groups")
            if fix:
                removed_count, removed_files, not_duplicates = _remove_duplicates(conn, archive.archive_dir)
                if removed_count:
                    print(f"    → Removed {removed_count} duplicate DB entries and {removed_files} files")
                    print("    → Run 'ownmail rebuild' to restore search index")
                if not_duplicates:
                    _print_file_list(not_duplicates, "? Kept, not a removable copy", verbose)
                else:
                    issues_fixed += 1
        else:
            print("  ✓ No duplicate emails")

    # ── Phase 3: System labels ───────────────────────────────────────────

    print("\n3. Checking system labels...\n")

    polluted = _find_trash_labelled(db_path, archive.db.gmail_accounts)
    polluted_total = sum(count for _, _, count in polluted)

    if polluted:
        issues_found += 1
        print(f"  ✗ {polluted_total} emails carry a trash/spam label")
        for label, account, count in polluted:
            print(f"      {label} ({account}): {count}")
        print("\n    Archived before ownmail could tell the folder was trash/spam.")
        print("    Nothing is changed automatically — the match is by folder name,")
        print("    so check them before deleting anything.")
        print("    'ownmail reconcile' reports the same mail against the current")
        print("    download filter and can move it to the bin, reversibly.")
    else:
        print("  ✓ No emails labelled trash/spam")

    # ── Summary ──────────────────────────────────────────────────────────

    total_time = time.time() - total_start

    print("\n" + "-" * 50)
    if issues_found == 0:
        print("All checks passed!")
        print(f"  ✓ {ok_count} files verified, database healthy")
    else:
        print(f"Verify complete — {issues_found} issue(s) found")
        if fix:
            fixed_remaining = issues_found - issues_fixed
            if issues_fixed > 0:
                print(f"  Fixed: {issues_fixed}")
            if fixed_remaining > 0:
                print(f"  Remaining: {fixed_remaining}")
                # Actionable suggestions for unfixed issues
                suggestions = []
                if leftovers:
                    suggestions.append(
                        f"  • Compare each {_ASIDE} file with the file that has its name, and delete one. "
                        "If one is a link to the other, delete the link. If no file has the name, rename it back"
                    )
                if missing_metadata > 0 or hash_mismatches > 0 or outdated_index:
                    suggestions.append("  • 'ownmail rebuild' to populate metadata / update stale index")
                if len(orphaned_files) > 0:
                    suggestions.append("  • 'ownmail scan' to index orphaned files")
                if corrupted_count > 0:
                    suggestions.append(
                        "  • Open the corrupted files. Move a damaged one out of the archive, then run "
                        "'ownmail verify --fix' and 'ownmail download' to fetch it again"
                    )
                if not_duplicates:
                    suggestions.append("  • Compare the kept files that share a recorded hash")
                if polluted:
                    suggestions.append("  • 'ownmail reconcile' to review and bin trash/spam-labelled emails")
                for s in suggestions:
                    print(s)
        else:
            # Suggestions for all issues
            suggestions = []
            if moved_files:
                suggestions.append("  • 'ownmail verify --fix' to update paths for moved files")
            if leftovers:
                suggestions.append("  • 'ownmail verify --fix' to finish the interrupted run")
            if missing_count > 0:
                suggestions.append("  • 'ownmail verify --fix' to remove stale DB entries for missing files")
            if len(orphaned_files) > 0:
                suggestions.append("  • 'ownmail scan' to index orphaned files")
            if corrupted_count > 0:
                suggestions.append(
                    "  • Open the corrupted files. Move a damaged one out of the archive, then run "
                    "'ownmail verify --fix' and 'ownmail download' to fetch it again"
                )
            if missing_metadata > 0 or hash_mismatches > 0 or outdated_index:
                suggestions.append("  • 'ownmail rebuild' to populate metadata / update stale index")
            if dup_count > 0:
                suggestions.append("  • 'ownmail verify --fix' to remove duplicate emails")
            if polluted:
                suggestions.append("  • 'ownmail reconcile' to review and bin trash/spam-labelled emails")
            if suggestions:
                print("\n  To fix:")
                for s in suggestions:
                    print(s)

    print(f"\n  Time: {total_time:.1f}s")
    print("-" * 50 + "\n")


def cmd_sync_check(
    archive: EmailArchive,
    source_name: str = None,
    verbose: bool = False,
) -> None:
    """Compare local archive with server.

    Supports both Gmail API and IMAP sources. When no --source is specified,
    checks each configured source in order.
    """
    print("\n" + "=" * 50)
    print("ownmail - Sync Check")
    print("=" * 50 + "\n")

    from ownmail.config import get_source_by_name, get_sources

    config = archive.config
    sources = get_sources(config)

    if not sources:
        print("No sources configured. Run 'ownmail setup' first.")
        return

    # A named source restricts the sweep to that source.
    if source_name:
        source = get_source_by_name(config, source_name)
        if not source:
            print(f"❌ Source '{source_name}' not found")
            return
        sources = [source]

    for source in sources:
        _sync_check_source(archive, source, verbose)


def _sync_check_source(archive: EmailArchive, source: dict, verbose: bool) -> None:
    """Compare one source; unsupported sources do not stop the outer sweep."""
    source_type = source.get("type")
    account = source["account"]
    print(f"Source: {source['name']} ({account})")

    # Create and authenticate provider
    if source_type == "gmail_api":
        from ownmail.providers.gmail import GmailProvider

        provider = GmailProvider(
            account=account,
            keychain=archive.keychain,
            source_name=source["name"],
            exclude_roles=source.get("exclude_roles"),
        )
    elif source_type == "imap":
        from ownmail.providers.imap import ImapProvider

        provider = ImapProvider(
            account=account,
            keychain=archive.keychain,
            host=source.get("host", "imap.gmail.com"),
            port=source.get("port", 993),
            exclude_folders=source.get("exclude_folders"),
            source_name=source["name"],
            exclude_roles=source.get("exclude_roles"),
        )
    else:
        print(f"❌ sync-check is not supported for source type '{source_type}'")
        return

    provider.authenticate()

    # Get all message IDs from server
    print("Fetching message IDs from server...")
    try:
        server_ids = set(provider.get_all_message_ids())
    finally:
        # Release an IMAP listing even when Ctrl-C aborts the sweep.
        if hasattr(provider, "close"):
            provider.close()

    # Get all local message IDs for this account
    local_ids = archive.db.get_downloaded_ids(account)

    print(f"\nServer: {len(server_ids)} emails")
    print(f"Local:  {len(local_ids)} emails\n")

    # Find differences
    on_server_not_local = server_ids - local_ids
    on_local_not_server = local_ids - server_ids
    in_sync = server_ids & local_ids

    print("-" * 50)
    print("Sync Check Complete!")
    print(f"  ✓ In sync: {len(in_sync)}")

    # Display differences
    if on_server_not_local:
        print(f"  ↓ On server but not local: {len(on_server_not_local)}")
        show_count = len(on_server_not_local) if verbose else min(len(on_server_not_local), 5)
        for msg_id in list(on_server_not_local)[:show_count]:
            print(f"      {msg_id}")
        if not verbose and len(on_server_not_local) > 5:
            print(f"      ... and {len(on_server_not_local) - 5} more (use --verbose to show all)")
        print("\n  Run 'backup' to download these emails.")

    if on_local_not_server:
        # Get filenames for these
        with closing(sqlite3.connect(archive.db.db_path)) as conn, conn:
            local_only_files = []
            for msg_id in on_local_not_server:
                result = conn.execute(
                    "SELECT filename FROM emails WHERE provider_id = ? AND account = ?", (msg_id, account)
                ).fetchone()
                if result:
                    local_only_files.append(f"{result[0]} ({msg_id})")
                else:
                    local_only_files.append(msg_id)

        print(f"  ✗ On local but not on server (deleted from server?): {len(on_local_not_server)}")
        show_count = len(local_only_files) if verbose else min(len(local_only_files), 5)
        for f in local_only_files[:show_count]:
            print(f"      {f}")
        if not verbose and len(local_only_files) > 5:
            print(f"      ... and {len(local_only_files) - 5} more (use --verbose to show all)")

    if not on_server_not_local and not on_local_not_server:
        print("\n  ✓ Local archive is fully in sync with server!")
    print("-" * 50 + "\n")


def cmd_update_labels(archive: EmailArchive, source_name: str = None) -> None:
    """Backfill labels for emails that have none.

    This is a backfill, not a re-snapshot: the query below selects only
    emails with no rows in ``email_labels``, so a message that already
    carries labels is never revisited. That is deliberate under doc-8 —
    capture transfers ownership, and re-reading label state from the server
    afterwards would let a non-authoritative source overwrite ownmail's own.

    Where a sidecar already exists it wins, and the DB is rebuilt from it
    rather than the file being overwritten. Only an email with labels
    nowhere — no DB rows, no sidecar — gets a derived value: the IMAP folder
    it was downloaded from, or a fresh fetch for Gmail.

    Labels are stored in the DB and in a per-email JSON sidecar file
    (source of truth) - never injected into the .eml itself, which stays
    pure RFC 5322 email exactly as received from the server.
    """
    print("\n" + "=" * 50)
    print("ownmail - Update Labels")
    print("=" * 50 + "\n")

    from ownmail.config import get_source_by_name, get_sources

    config = archive.config
    sources = get_sources(config)

    if not sources:
        print("No sources configured. Run 'ownmail setup' first.")
        return

    # A named source keeps its existing legacy-row behavior.
    if source_name:
        source = get_source_by_name(config, source_name)
        if not source:
            print(f"❌ Source '{source_name}' not found")
            return
        sources = [source]

    for index, source in enumerate(sources):
        # Accountless rows were considered only by the first source before
        # this sweep. Do not offer an ambiguous row to additional accounts.
        if not _update_labels_source(archive, source, include_legacy=index == 0):
            return


def _update_labels_source(archive: EmailArchive, source: dict, *, include_legacy: bool) -> bool:
    """Backfill one source; return False if its run was paused."""
    source_type = source.get("type")
    account = source["account"]
    print(f"Source: {source['name']} ({account})")

    # Get all downloaded emails for this account that don't have labels yet
    with closing(sqlite3.connect(archive.db.db_path)) as conn, conn:
        emails = conn.execute(
            """SELECT e.email_id, e.provider_id, e.filename FROM emails e
               WHERE (e.account = ? OR (? AND e.account IS NULL))
               AND NOT EXISTS (
                   SELECT 1 FROM email_labels el WHERE el.email_rowid = e.rowid
               )""",
            (account, include_legacy),
        ).fetchall()

    if not emails:
        print("No emails need labels.")
        return True

    if source_type == "gmail_api":
        return _update_labels_gmail(archive, account, emails)
    elif source_type == "imap":
        _update_labels_imap(archive, account, emails)
    else:
        print(f"update-labels is not supported for source type '{source_type}'")
    return True


def _update_labels_imap(archive: EmailArchive, account: str, emails: list) -> None:
    """Backfill labels for IMAP emails from the folder in their provider_id.

    IMAP provider_id format is "folder:uid", so the folder name is the only
    label derivable offline — no IMAP connection needed. That makes this a
    lossy source: a message the dedup scan found in several folders has one
    folder in its provider_id and the rest only in its sidecar. So an
    existing sidecar is restored, never overwritten; the folder name is used
    only when there is no sidecar at all and the label would otherwise be
    nothing.
    """
    print(f"Deriving labels from IMAP folder names for {len(emails)} emails...")

    success_count = 0
    restored_count = 0
    skip_count = 0

    with closing(sqlite3.connect(archive.db.db_path)) as conn, conn:
        for email_id, provider_id, filename in emails:
            if ":" not in provider_id:
                skip_count += 1
                continue

            folder = provider_id.rsplit(":", 1)[0]
            if not folder:
                skip_count += 1
                continue

            row = conn.execute(
                "SELECT rowid, email_date FROM emails WHERE email_id = ?",
                (email_id,),
            ).fetchone()
            if not row:
                skip_count += 1
                continue
            rowid, email_date = row

            filepath = archive.archive_dir / filename
            sidecar_labels = sidecar.read_labels(filepath)
            if sidecar_labels is not None:
                # Files are the source of truth — rebuild the DB from disk
                # rather than flattening disk to one folder name.
                set_db_labels(conn, rowid, sidecar_labels, email_date)
                restored_count += 1
                continue

            set_db_labels(conn, rowid, [folder], email_date)
            sidecar.write_labels(filepath, [folder])
            success_count += 1

    print("\n" + "-" * 50)
    print("Update Labels Complete!")
    print(f"  Updated: {success_count} emails")
    if restored_count > 0:
        print(f"  Restored from sidecar: {restored_count}")
    if skip_count > 0:
        print(f"  Skipped: {skip_count}")
    print("-" * 50 + "\n")


def _update_labels_gmail(archive: EmailArchive, account: str, emails: list) -> bool:
    """Backfill labels for Gmail API emails by fetching from the server.

    An existing sidecar wins and is restored to the DB without a fetch —
    the server is not authoritative for a message ownmail already captured.
    A failed fetch is counted as an error, not as "no labels": clearing
    label state on a rate-limited request would be silent data loss.
    Return False when paused so the caller cannot start another source.
    """
    from ownmail.providers.gmail import GmailProvider

    print(f"Fetching labels for {len(emails)} emails...")
    print("(Press Ctrl-C to stop - progress is saved)\n")

    # Create and authenticate provider
    provider = GmailProvider(account=account, keychain=archive.keychain)
    provider.authenticate()

    success_count = 0
    restored_count = 0
    skip_count = 0
    error_count = 0
    interrupted = False

    def signal_handler(signum, frame):
        nonlocal interrupted
        if interrupted:
            print("\n\nForce quit.")
            sys.exit(1)
        interrupted = True
        print("\n\n⏸ Stopping after current email... (Ctrl-C again to force quit)")

    original_handler = signal.signal(signal.SIGINT, signal_handler)

    try:
        with closing(sqlite3.connect(archive.db.db_path)) as conn, conn:
            for i, (email_id, provider_id, filename) in enumerate(emails, 1):
                if interrupted:
                    break

                print(f"  [{i}/{len(emails)}] Fetching labels...\033[K", end="\r")

                try:
                    filepath = archive.archive_dir / filename
                    sidecar_labels = sidecar.read_labels(filepath)

                    if sidecar_labels is None:
                        labels = provider.get_labels_for_message(provider_id)
                        if labels is None:
                            # The call failed. Leave the email alone so a
                            # later run retries it, rather than recording
                            # "no labels" and clearing it.
                            print(f"\n  Could not fetch labels for {provider_id}")
                            error_count += 1
                            continue
                    else:
                        # Already owned locally — the DB is what's stale here,
                        # so rebuild it from disk without asking the server.
                        labels = sidecar_labels

                    row = conn.execute(
                        "SELECT rowid, email_date FROM emails WHERE email_id = ?",
                        (email_id,),
                    ).fetchone()
                    if not row:
                        skip_count += 1
                        continue
                    rowid, email_date = row

                    set_db_labels(conn, rowid, labels, email_date)

                    if sidecar_labels is None:
                        sidecar.write_labels(filepath, labels)
                        success_count += 1
                    else:
                        restored_count += 1

                    # Commit periodically
                    if (success_count + restored_count) % 50 == 0:
                        conn.commit()

                except Exception as e:
                    print(f"\n  Error processing {provider_id}: {e}")
                    error_count += 1

    finally:
        signal.signal(signal.SIGINT, original_handler)

    print("\n" + "-" * 50)
    if interrupted:
        print("Update Labels Paused!")
    else:
        print("Update Labels Complete!")
    print(f"  Updated: {success_count} emails")
    if restored_count > 0:
        print(f"  Restored from sidecar: {restored_count}")
    print(f"  Skipped (not in index): {skip_count}")
    if error_count > 0:
        print(f"  Errors: {error_count}")
    print("-" * 50 + "\n")
    return not interrupted


def _current_labels(conn, rowid: int, filepath: Path) -> list[str]:
    """An email's labels as they stand, sidecar first.

    Files are the source of truth (invariant #1), so the sidecar wins wherever
    it exists and the DB is only consulted for emails archived before sidecars.
    """
    labels = sidecar.read_labels(filepath)
    if labels is None:
        labels = [row[0] for row in conn.execute("SELECT label FROM email_labels WHERE email_rowid = ?", (rowid,))]
    return list(dict.fromkeys(labels))


def cmd_relabel(
    archive: EmailArchive,
    source_name: str | None = None,
    strategy: str = "union",
    apply: bool = False,
) -> None:
    """Re-derive IMAP folder membership for messages already in the archive.

    A message living in several folders should carry all of them as labels, and
    for archives captured before TASK-34 it does not — the scan flattened
    membership to the one folder the message was downloaded from. Nothing else
    repairs that: ``update-labels`` visits only emails with no labels at all,
    and ``download`` short-circuits on content hash before ever reconsidering
    them. The information is still on the server, and only until purge.

    This re-reads label state from the server after capture, which doc-8
    otherwise forbids. It is admissible because of *how* it writes, not because
    the archive is any less authoritative:

    - ``union`` (the default) only ever adds. It cannot overwrite what the
      archive holds, so the invariant that matters — server state never
      replaces local state — is intact. The cost is that a folder the user
      moved the message into *after* capture is indistinguishable from one the
      buggy scan missed, and gets adopted as an extra label.
    - ``server`` is a true re-snapshot and will drop labels the server no
      longer reports. That follows post-capture changes, which doc-8 calls a
      bug — it is offered because it is the only way to correct a wrong label
      rather than merely a missing one, and the operator is the one who knows
      whether they have reorganised since capture.

    Nothing is written without ``apply``; the default run reports the diff.

    With no ``source_name`` every IMAP source is repaired in turn. A named
    source that isn't IMAP is an error, since the user asked for it by name;
    the same source encountered while sweeping all of them is just skipped.
    """
    print("\n" + "=" * 50)
    print("ownmail - Relabel")
    print("=" * 50 + "\n")

    from ownmail.config import get_source_by_name, get_sources

    if source_name:
        source = get_source_by_name(archive.config, source_name)
        if not source:
            print(f"❌ Source '{source_name}' not found")
            return
        if source.get("type") != "imap":
            print(f"relabel is not supported for source type '{source.get('type')}' — IMAP folders only")
            return
        sources = [source]
    else:
        sources = [s for s in get_sources(archive.config) if s.get("type") == "imap"]
        if not sources:
            print("No IMAP sources configured — relabel repairs IMAP folder labels only.")
            return

    print(f"Strategy: {strategy}" + ("" if apply else "   (dry run — pass --apply to write)"))

    for source in sources:
        _relabel_source(archive, source, strategy, apply)


def _relabel_source(
    archive: EmailArchive,
    source: dict,
    strategy: str,
    apply: bool,
) -> None:
    """Rescan one IMAP source's folders and repair its archived labels."""
    account = source["account"]
    print(f"\nSource: {source['name']} ({account})")

    from ownmail.providers.imap import ImapProvider

    provider = ImapProvider(
        account=account,
        keychain=archive.keychain,
        host=source.get("host", "imap.gmail.com"),
        port=source.get("port", 993),
        exclude_folders=source.get("exclude_folders"),
        source_name=source["name"],
        exclude_roles=source.get("exclude_roles"),
    )
    provider.authenticate()

    try:
        membership = provider.scan_folder_membership()
    finally:
        provider.close()

    if membership is None:
        print(
            "\nThis source scans through Gmail's All Mail folder, which keys "
            "membership by Message-ID rather than by the folder:uid archived "
            "rows carry. relabel supports standard IMAP sources only."
        )
        return

    with closing(sqlite3.connect(archive.db.db_path)) as conn, conn:
        emails = conn.execute(
            "SELECT rowid, provider_id, filename, email_date FROM emails WHERE account = ?",
            (account,),
        ).fetchall()

        if not emails:
            print("No archived emails for this source.")
            return

        print(f"\nComparing {len(emails)} archived emails against {len(membership)} scanned messages...")

        changed: list[tuple[str, list[str], list[str]]] = []
        matched = 0
        unmatched = 0
        interrupted = False

        def signal_handler(signum, frame):
            nonlocal interrupted
            if interrupted:
                print("\n\nForce quit.")
                sys.exit(1)
            interrupted = True
            print("\n\n⏸ Stopping after current email... (Ctrl-C again to force quit)")

        original_handler = signal.signal(signal.SIGINT, signal_handler)
        try:
            for rowid, provider_id, filename, email_date in emails:
                if interrupted:
                    break

                folders = membership.get(provider_id)
                if folders is None:
                    # Not on the server any more, or its UIDs were reissued.
                    unmatched += 1
                    continue

                matched += 1
                folders = list(dict.fromkeys(folders))
                filepath = archive.archive_dir / filename
                current = _current_labels(conn, rowid, filepath)

                if strategy == "server":
                    new_labels = folders
                else:
                    new_labels = current + [f for f in folders if f not in current]

                if set(new_labels) == set(current):
                    continue

                changed.append((filename, current, new_labels))

                if apply:
                    # Sidecar first — it is the source of truth, so an
                    # interrupt between the two writes leaves the repair on
                    # disk and only the rebuildable index behind.
                    sidecar.write_labels(filepath, new_labels)
                    set_db_labels(conn, rowid, new_labels, email_date)
                    if len(changed) % 500 == 0:
                        conn.commit()
                        print(f"  Rewritten {len(changed)}...\033[K", end="\r", flush=True)
        finally:
            signal.signal(signal.SIGINT, original_handler)

    added = sum(len(set(new) - set(old)) for _f, old, new in changed)
    removed = sum(len(set(old) - set(new)) for _f, old, new in changed)

    print("\n" + "-" * 50)
    if interrupted:
        print("Relabel Paused!")
    elif apply:
        print("Relabel Complete!")
    else:
        print("Relabel (dry run) — nothing written")
    print(f"  Matched on the server: {matched}")
    print(f"  {'Changed' if apply else 'Would change'}: {len(changed)} emails")
    if added:
        print(f"    Labels added: {added}")
    if removed:
        print(f"    Labels removed: {removed}")
    if unmatched:
        print(f"  Not found on the server: {unmatched} (left untouched)")

    for filename, old, new in changed[:10]:
        print(f"\n    {filename}")
        print(f"      before: {', '.join(old) or '(none)'}")
        print(f"      after:  {', '.join(new)}")
    if len(changed) > 10:
        print(f"\n    ... and {len(changed) - 10} more")

    if changed and not apply:
        print("\n  Re-run with --apply to write these changes.")
    print("-" * 50 + "\n")


def cmd_reconcile(
    archive: EmailArchive,
    apply: bool = False,
    verbose: bool = False,
) -> None:
    """Sweep the archive for mail the current download filter would reject.

    The filter only ever governed what came *in*. Anything already archived
    under an older filter — before role-based exclusion could recognize a
    trash folder, or before the operator narrowed ``exclude_roles`` — stays
    put until something goes looking for it. This is that something, and it is
    a standing capability rather than a migration because the filter is
    user-editable and will move again. See ``ownmail/reconcile.py``.

    Opt-in and separate from ``verify`` by design: verify reports the same
    mail (phase 3) and stops there, so no health check can move a message as a
    side effect. Nothing moves here either without ``apply``.

    Args:
        archive: EmailArchive instance
        apply: Move the swept messages to ownmail's bin (default: report only)
        verbose: List the affected message ids rather than just counts
    """
    print("\n" + "=" * 50)
    print("ownmail - Reconcile")
    print("=" * 50 + "\n")

    plan = reconcile.build_plan(archive.db.db_path, archive.config)

    if not plan.filters:
        print("No sources configured — reconcile compares the archive against")
        print("each source's download filter, so there is nothing to compare to.")
        return

    print("Download filter, per source:\n")
    for source_filter in plan.filters:
        print(f"  {source_filter.name} ({source_filter.account}): {source_filter.describe()}")

    if plan.unconfigured:
        total = sum(count for _, count in plan.unconfigured)
        print(f"\n  Skipped {total} archived emails belonging to no configured source:")
        for account, count in plan.unconfigured:
            print(f"      {account}: {count}")

    print(f"\n{'Moving' if apply else 'Would move'} to ownmail's bin: {len(plan.sweep)} emails")
    for label, account, count in reconcile.counts_by_label(plan.sweep):
        print(f"      {label} ({account}): {count}")
    if verbose:
        for candidate in plan.sweep:
            print(f"        {candidate.email_id}  {', '.join(candidate.rejected)}")

    if plan.reported:
        print(f"\nReported only — filed elsewhere too: {len(plan.reported)} emails")
        for label, account, count in reconcile.counts_by_label(plan.reported):
            print(f"      {label} ({account}): {count}")
        print("\n  These carry a real label alongside the rejected one, so the")
        print("  archive holds them for a reason the filter doesn't see. Left alone.")
        if verbose:
            for candidate in plan.reported:
                print(f"        {candidate.email_id}  {', '.join(candidate.rejected)} + {', '.join(candidate.kept)}")

    print("\n" + "-" * 50)
    if not plan.sweep:
        print("Nothing to move — the archive matches the current filter.")
        print("-" * 50 + "\n")
        return

    if not apply:
        print("Dry run — nothing moved.")
        print("  Re-run with --apply to move them to ownmail's bin, where they")
        print("  stay on disk and restorable until you empty it.")
        print("-" * 50 + "\n")
        return

    moved, missing = _move_to_bin(archive, plan.sweep)
    print(f"Moved to the bin: {moved} emails")
    if missing:
        print(f"  Not found: {missing} (already moved or deleted)")
    print("\n  Review them in the web UI's Trash, and restore anything that")
    print("  should have stayed. Emptying the bin is what makes it permanent.")
    print("-" * 50 + "\n")


def _move_to_bin(archive: EmailArchive, candidates: list) -> tuple[int, int]:
    """Move swept messages to ownmail's bin, one at a time.

    Each move is independent and self-contained, so an interrupt costs at most
    the message in flight and re-running picks up where it stopped — messages
    already in the bin aren't candidates any more.

    Returns:
        (moved, missing) counts
    """
    moved = 0
    missing = 0
    interrupted = False

    def signal_handler(signum, frame):
        nonlocal interrupted
        if interrupted:
            print("\n\nForce quit.")
            sys.exit(1)
        interrupted = True
        print("\n\n⏸ Stopping after current email... (Ctrl-C again to force quit)")

    original_handler = signal.signal(signal.SIGINT, signal_handler)
    try:
        for candidate in candidates:
            if interrupted:
                break
            if archive.trash_email(candidate.email_id):
                moved += 1
            else:
                missing += 1
            if moved % 500 == 0:
                print(f"  Moved {moved}...\033[K", end="\r", flush=True)
    finally:
        signal.signal(signal.SIGINT, original_handler)

    return moved, missing


def _print_file_list(files: list, label: str, verbose: bool, max_show: int = 5) -> None:
    """Helper to print a list of files with truncation unless verbose."""
    if not files:
        return
    print(f"  {label}: {len(files)}")
    show_count = len(files) if verbose else min(len(files), max_show)
    for f in files[:show_count]:
        print(f"      {f}")
    if not verbose and len(files) > max_show:
        print(f"      ... and {len(files) - max_show} more (use --verbose to show all)")


def cmd_list_unknown(
    archive: EmailArchive,
    verbose: bool = False,
) -> None:
    """List emails in the unknown/ folder (emails with unparseable dates).

    These emails couldn't have their date extracted during backup, so they
    were placed in the unknown/ folder. Use this command to identify them
    for manual inspection or reprocessing.

    Args:
        archive: EmailArchive instance
        verbose: Show full file paths and additional details
    """
    print("\n" + "=" * 50)
    print("ownmail - Unknown Emails")
    print("=" * 50 + "\n")

    db_path = archive.db.db_path

    with closing(sqlite3.connect(db_path)) as conn, conn:
        results = conn.execute(
            """
            SELECT email_id, filename, account
            FROM emails
            WHERE email_date IS NULL
            ORDER BY account, filename
            """
        ).fetchall()

    if not results:
        print("✓ No emails with unparseable dates")
        return

    print(f"Found {len(results)} emails with unparseable dates:\n")

    # Group by account
    by_account = {}
    for email_id, filename, account in results:
        account = account or "(legacy)"
        if account not in by_account:
            by_account[account] = []
        by_account[account].append((email_id, filename))

    for account, emails in sorted(by_account.items()):
        print(f"  {account}: {len(emails)} emails")
        if verbose:
            for _email_id, filename in emails:
                print(f"    - {filename}")
                # Try to extract date from email file
                filepath = archive.archive_dir / filename
                if filepath.exists():
                    try:
                        import email

                        with open(filepath, "rb") as f:
                            msg = email.message_from_binary_file(f)
                        date_header = msg.get("Date", "")
                        subject = msg.get("Subject", "")[:50]
                        print(f"      Date header: {date_header}")
                        print(f"      Subject: {subject}...")
                    except Exception as e:
                        print(f"      Error reading: {e}")
        print()

    print("-" * 50)
    print("These emails have unparseable Date headers.")
    print("They are excluded from search results by default.")
    print("To include them, use: search --include-unknown")
    print("-" * 50 + "\n")


def cmd_import(
    archive: EmailArchive,
    path: Path,
    account: str | None = None,
    move: bool = False,
    dry_run: bool = False,
) -> None:
    """Import external .eml file(s) into the archive.

    Args:
        archive: EmailArchive instance
        path: File or directory of .eml files to import
        account: Associate all imported emails with this account
            (default: From header of each email)
        move: Delete source files after a successful import (default: copy)
        dry_run: Show what would be imported without doing it
    """
    print("\n" + "=" * 50)
    print("ownmail - Import")
    print("=" * 50 + "\n")

    if not path.exists():
        print(f"❌ Error: Path not found: {path}")
        sys.exit(1)

    archive.import_path(path, account=account, move=move, dry_run=dry_run)
    if not dry_run:
        archive.refresh_threads()


def cmd_scan(
    archive: EmailArchive,
    account: str | None = None,
    dry_run: bool = False,
) -> None:
    """Register .eml files present in the archive dir but untracked in the DB.

    Args:
        archive: EmailArchive instance
        account: Associate registered emails with this account
            (default: From header of each email)
        dry_run: Show what would be registered without doing it
    """
    print("\n" + "=" * 50)
    print("ownmail - Scan")
    print("=" * 50 + "\n")

    archive.scan_archive(account=account, dry_run=dry_run)
    if not dry_run:
        archive.refresh_threads()
