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
from contextlib import closing
from datetime import timezone
from email.utils import parsedate_to_datetime
from functools import partial
from pathlib import Path

from ownmail import reconcile, roles, sidecar
from ownmail.archive import (
    EmailArchive,
    full_name,
    is_same_file,
    name_key,
    read_file,
    rename_to_free_name,
)
from ownmail.attachment_text import AttachmentReader, reader_or_new
from ownmail.database import (
    ArchiveDatabase,
    get_db_labels,
    insert_search_text,
    interruptible_batch,
    is_database_failure,
    reset_search_index,
    set_db_labels,
)
from ownmail.download_lock import LockHeld
from ownmail.index_connection import connect_index
from ownmail.parser import EmailParser
from ownmail.terminal import printable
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
            with closing(connect_index(db_path)) as conn:
                result = conn.execute(
                    "SELECT email_id FROM emails WHERE filename = ?", (str(file_path.relative_to(root)),)
                ).fetchone()
        if not result:
            print(f"Not in the archive's index: {printable(file_path.name)}")
            print("Run 'ownmail scan' to register untracked files in the archive directory.")
            return

        print(f"Indexing: {printable(file_path.name)}")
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
        with closing(connect_index(db_path)) as conn, conn:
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
    with closing(connect_index(db_path)) as conn, conn:
        if like_pattern:
            if force:
                # If this run stops early, the next plain rebuild finds the rest
                conn.execute("UPDATE emails SET indexed_hash = NULL WHERE filename LIKE ?", (like_pattern,))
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
            forced = " (force)" if force else ""
            print(f" {len(emails)} of {total_matching} matching '{pattern}'{forced} ({time.time() - t0:.1f}s)")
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
    print("(Press Ctrl-C to pause - progress is saved, 'ownmail rebuild' resumes)\n")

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
        reader.interrupt()

    # A shared connection makes batching much faster on slow disks.
    with (
        AttachmentReader(list_all=debug) as reader,
        interruptible_batch(db_path, signal_handler) as batch_conn,
    ):
        for i, (msg_id, filename, _content_hash, _indexed_hash) in enumerate(emails, 1):
            if interrupted:
                break

            filepath = archive.archive_dir / filename
            short_name = printable(Path(filename).name[:40])

            # Show what we're working on
            print(f"\r\033[K  [{i}/{len(emails)}] {short_name}", end="", flush=True)

            if not filepath.exists():
                print(f"\n  Missing file: {printable(filename)}")
                error_count += 1
                continue

            # Index the email (updates emails table, FTS synced via triggers)
            try:
                indexed = _index_email_for_rebuild(archive, msg_id, filepath, batch_conn, reader)
            except KeyboardInterrupt:
                break  # While reading attachments: not indexed, so the next run takes it
            if indexed:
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
        print("\n  Run 'ownmail rebuild' to resume.")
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
    with closing(connect_index(db_path)) as conn, conn:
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
                    print(f"\n  No date for: {printable(filename)}")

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
        if force:
            # Nothing records which dates a forced run wrote
            print("\n  A forced run starts over each time: run the same command again,")
            print("  or add --pattern to repopulate the archive in parts.")
        else:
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
    with closing(connect_index(db_path)) as conn, conn:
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
                print(f"\n  Skipped {printable(filename)}: {e.__class__.__name__}")
            else:
                set_thread_inputs(batch_conn, email_id, parsed["thread_inputs"])
                success_count += 1
                if debug:
                    print(f"\n  Derived: {printable(filename)}")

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


def _without_ephemeral(indexed: list[str], saved: list[str] | None) -> list[str]:
    """Saved labels, or the indexed ones if there is no sidecar, without mail-client state."""
    return [label for label in (indexed if saved is None else saved) if label not in roles.EPHEMERAL_LABELS]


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
    - A sidecar that exists but cannot be read is reported and left alone,
      and so are the DB labels of its email.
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
    with closing(connect_index(db_path)) as conn, conn:
        if like_pattern:
            emails = conn.execute(
                "SELECT email_id, filename FROM emails WHERE filename LIKE ?", (like_pattern,)
            ).fetchall()
        else:
            emails = conn.execute("SELECT email_id, filename FROM emails").fetchall()
    print(f" {len(emails)} emails ({time.time() - t0:.1f}s)")

    if not emails:
        print("\nNo emails to reconcile.")
        return

    backfilled = 0
    reconciled = 0
    purged = 0
    unchanged = 0
    missing_files = 0
    skipped = 0
    start_time = time.time()

    conn = connect_index(db_path)
    try:
        for i, (email_id, filename) in enumerate(emails, 1):
            if i % 200 == 0:
                conn.commit()  # Other writers, such as a label edit, wait for it

            filepath = archive.archive_dir / filename
            if not filepath.exists():
                missing_files += 1
                continue

            db_labels = get_db_labels(conn, email_id)

            without_ephemeral = partial(_without_ephemeral, db_labels)
            try:
                before = sidecar_labels = sidecar.load_labels(filepath)
                if before is None or before != without_ephemeral(before):
                    before, sidecar_labels = sidecar.update_labels(archive.archive_dir, filepath, without_ephemeral)
            except (OSError, sidecar.UnreadableSidecar) as error:
                print(f"\n  Skipped {printable(filename)}: {printable(error)}")
                skipped += 1
                continue
            changed = False

            if before is None:
                # No sidecar yet - it was back-filled from current DB state.
                backfilled += 1
                changed = True
                if debug:
                    print(f"\n  Backfilled sidecar for {printable(filename)}: {sidecar_labels}")
            elif sidecar_labels != before:
                # Read/unread is no longer archived - it was dropped from the sidecar.
                purged += 1
                changed = True
                if debug:
                    print(f"\n  Purged ephemeral labels from {printable(filename)}: {before} -> {sidecar_labels}")

            if sorted(sidecar_labels) != sorted(db_labels):
                # Sidecar wins - rewrite the DB to match it.
                set_db_labels(conn, email_id, sidecar_labels)
                reconciled += 1
                changed = True
                if debug:
                    print(f"\n  Reconciled {printable(filename)}: DB {db_labels} -> sidecar {sidecar_labels}")

            if not changed:
                unchanged += 1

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
    if skipped:
        print(f"  Skipped (sidecar could not be read or written): {skipped}")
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
        with AttachmentReader(list_all=debug) as reader:
            parsed = EmailParser.parse_file(content=content, read_attachment=reader.for_message(filepath.name))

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

        with archive.db.writing() as conn:  # The row number must stay this message's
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
        print(f"\n  Error indexing {printable(filepath.name)}: {printable(e)}")
        return False


def _index_email_for_rebuild(
    archive: EmailArchive,
    email_id: str,
    filepath: Path,
    conn: sqlite3.Connection,
    reader: AttachmentReader | None = None,
) -> bool:
    """Index email during rebuild (uses batch connection)."""
    try:
        # Read file once for both parsing and hashing
        with open(filepath, "rb") as f:
            content = f.read()

        content_hash = hashlib.sha256(content).hexdigest()
        # Attachments can take seconds. Committing first lets other writers work meanwhile.
        with reader_or_new(reader) as attachments:
            read_attachment = attachments.for_message(filepath.relative_to(archive.archive_dir), conn.commit)
            parsed = EmailParser.parse_file(content=content, read_attachment=read_attachment)

        if not conn.in_transaction:
            # A transaction that starts by reading fails once another process writes.
            # Parsing comes first, because other writers wait from here on.
            conn.execute("BEGIN IMMEDIATE")
        # A message that fails partway must not count as indexed, or later rebuilds skip it.
        conn.execute("SAVEPOINT message")
    except Exception as e:
        print(f"\n  Error indexing {printable(filepath.name)}: {printable(e)}")
        return False
    try:
        try:
            labels_list = sidecar.load_labels(filepath)
        except sidecar.UnreadableSidecar as error:
            print(f"\n  Keeping the indexed labels of {printable(filepath.name)}: {printable(error)}")
            labels_list = None
        if labels_list is None:
            labels_list = get_db_labels(conn, email_id)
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

            set_db_labels(conn, email_id, labels_list)
            set_thread_inputs(conn, email_id, parsed["thread_inputs"])
            insert_search_text(
                conn, rowid, parsed["subject"], parsed["sender"], recipients, parsed["body"], attachments
            )

        return True
    except Exception as e:
        conn.execute("ROLLBACK TO message")
        print(f"\n  Error indexing {printable(filepath.name)}: {printable(e)}")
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
             AND filename IS NOT NULL
           ORDER BY trashed_at IS NOT NULL, trashed_at DESC, downloaded_at DESC, rowid DESC"""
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
                folders = {}
                for rowid, name in conn.execute("SELECT rowid, filename FROM emails WHERE filename IS NOT NULL"):
                    similar.setdefault(name_key(full_name(archive_dir, name, folders)), []).append(rowid)
            # An entry that stays can name the same file in another way.
            try:
                naming = {
                    rowid: name
                    for rowid, name in conn.execute(
                        "SELECT rowid, filename FROM emails WHERE rowid IN (SELECT value FROM json_each(?))",
                        (json.dumps(similar.get(name_key(full_name(archive_dir, filename, folders)), [])),),
                    )
                    if name == filename or is_same_file(archive_dir / filename, archive_dir / name)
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


def _file_digest(archive_dir: Path, filename: str) -> bytes:
    """Hash an archived file, but not a link, which can lead elsewhere or to the only copy."""
    path = archive_dir / filename
    if not stat.S_ISREG(path.lstat().st_mode) or not path.resolve(strict=True).is_relative_to(archive_dir):
        raise OSError(None, "is a link, or outside the archive")
    return hashlib.sha256(path.read_bytes()).digest()


def _delete_copy(archive_dir: Path, filename: str, survivor: str, contents: bytes) -> bool:
    """Delete a file if it and its survivor still have the given contents.

    The file is renamed before the comparison, so a file that another command
    puts in its place meanwhile is never the one deleted. It gets its name back
    if it stays, or from the next `verify --fix` if this run is killed.
    """
    path = archive_dir / filename
    if not path.name.lower().endswith(".eml"):  # The next run would not find it to give its name back
        raise OSError(None, "its name does not end in .eml")
    aside = path.with_name(path.name + _ASIDE)
    if not rename_to_free_name(path, aside):
        raise OSError(None, f"{aside.name} is in the way")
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
    return stat.S_ISREG(aside.lstat().st_mode) and rename_to_free_name(aside, path)


def _verify_single_file(args: tuple) -> tuple:
    """Verify a single file's hash. Returns (status, filename).

    Status: 'ok', 'missing', 'set_aside', 'corrupted', 'unreadable', 'no_hash'
    """
    archive_dir, filename, stored_hash = args
    if filename is None:
        return ("missing", filename)

    filepath = archive_dir / filename

    try:
        current_hash = hashlib.sha256(read_file(filepath)).hexdigest()
    except (FileNotFoundError, NotADirectoryError):
        # A folder that cannot be listed can hide the file that a killed run set aside
        set_aside = filepath.name.lower().endswith(".eml") and os.path.lexists(f"{filepath}{_ASIDE}")
        return ("set_aside" if set_aside else "missing", filename)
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
    with closing(connect_index(db_path)) as conn, conn:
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

    # Files that a killed run set aside. The search ignores case on some systems.
    leftovers = sorted(
        path
        for path in archive.archive_dir.rglob(f"*{_ASIDE}")
        if path.name.endswith(_ASIDE) and path.name.lower().endswith(f".eml{_ASIDE}")
    )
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

    with closing(connect_index(db_path)) as conn, conn:
        emails = conn.execute(
            "SELECT email_id, filename, content_hash, trashed_at IS NOT NULL FROM emails ORDER BY trashed_at, rowid"
        ).fetchall()

    total = len(emails)
    ok_count = 0
    corrupted_count = 0
    no_hash_count = 0
    corrupted_files = []
    unreadable_files = []
    missing_entries = {}  # (email_id, filename) -> None
    missing_hashes = {}  # (content_hash, in Trash) -> [(email_id, filename)]
    indexed_files = set()

    if total == 0:
        print("No emails in database.\n")
    else:
        print(f"1. Verifying {total} files...\n")

        work_items = []
        for email_id, filename, stored_hash, _trashed in emails:
            if filename is not None:
                indexed_files.add(filename)
            work_items.append((email_id, (archive.archive_dir, filename, stored_hash)))

        completed = 0
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = {executor.submit(_verify_single_file, item): eid for eid, item in work_items}

            for future in as_completed(futures):
                completed += 1
                print(f"  [{completed}/{total}] Verifying...\033[K", end="\r")

                status, filename = future.result()
                eid = futures[future]
                if status == "ok":
                    ok_count += 1
                elif status == "set_aside":  # Keeps its entry
                    if str(Path(filename)) not in set_aside:
                        unreadable_files.append(filename)
                elif status == "missing":
                    missing_entries[eid, filename] = None
                elif status == "corrupted":
                    corrupted_count += 1
                    corrupted_files.append(filename)
                elif status == "unreadable":
                    unreadable_files.append(filename)
                elif status == "no_hash":
                    no_hash_count += 1

    # Orphaned files
    print("\n  Scanning for orphaned files...\033[K", end="\r")
    orphaned_files = archive.unregistered_files(indexed_files)

    # Detect moved/renamed files by matching hashes. A file in Trash matches only an
    # entry in Trash, and other files only other entries, because Trash empties itself.
    # For the same reason the entry trashed last comes first when files are too few.
    for email_id, filename, stored_hash, trashed in emails:
        if stored_hash and (email_id, filename) in missing_entries:
            missing_hashes.setdefault((stored_hash, bool(trashed)), []).append((email_id, filename))
    moved_files = []  # (old_path, new_path, email_id)
    if missing_hashes and orphaned_files:
        remaining_orphans = []
        for orphan_path in orphaned_files:
            orphan_full = archive.archive_dir / orphan_path
            try:
                orphan_hash = hashlib.sha256(read_file(orphan_full)).hexdigest()
            except OSError:
                remaining_orphans.append(orphan_path)
                continue

            in_trash = is_same_file(archive.archive_dir / Path(orphan_path).parts[0], archive.trash_dir)
            matches = missing_hashes.get((orphan_hash, in_trash))
            if matches:
                eid, old_path = matches.pop()
                moved_files.append((old_path, orphan_path, eid))
                del missing_entries[eid, old_path]
            else:
                remaining_orphans.append(orphan_path)
        orphaned_files = remaining_orphans

    # Report file results
    no_name = "(no file name)"
    print(f"\n  ✓ OK: {ok_count}")
    if no_hash_count > 0:
        issues_found += 1
        print(f"  ? No hash stored: {no_hash_count}")
    if moved_files:
        issues_found += 1
        moved_labels = [f"{old or no_name} → {new}" for old, new, _ in moved_files]
        _print_file_list(moved_labels, "⟳ Moved/renamed", verbose)
        if fix:
            updated = 0
            with archive.db.writing() as conn:
                for old_path, new_path, eid in moved_files:  # The reader can have changed them meanwhile
                    if not os.path.exists(archive.archive_dir / new_path):
                        continue
                    if old_path is not None and os.path.exists(archive.archive_dir / old_path):
                        continue
                    updated += conn.execute(
                        """UPDATE emails SET filename = ?1 WHERE email_id = ?2 AND filename IS ?3
                           AND NOT EXISTS (SELECT 1 FROM emails WHERE filename = ?1)""",
                        (new_path, eid, old_path),
                    ).rowcount
            issues_fixed += 1
            print(f"    → Updated {updated} DB paths")
    if missing_entries:
        issues_found += 1
        _print_file_list([filename or no_name for _, filename in missing_entries], "✗ Missing from disk", verbose)
        if fix:
            # Under the write lock, because the reader renames files under it
            with archive.db.writing() as conn:
                # Collect affected accounts before deleting
                affected_accounts = set()
                removed = 0
                for entry in missing_entries:  # One that got another name or its file back meanwhile stays
                    if entry[1] is not None and os.path.exists(archive.archive_dir / entry[1]):
                        continue
                    for (account,) in conn.execute(
                        "DELETE FROM emails WHERE email_id = ? AND filename IS ? RETURNING account", entry
                    ).fetchall():
                        removed += 1
                        if account:
                            affected_accounts.add(account)
                # Also reset sync state in the same transaction. uid_validity
                # stays: it tells what the remaining IMAP IDs refer to.
                for account in affected_accounts:
                    archive.keep_uid_validity(account, conn)
                    conn.execute(
                        "DELETE FROM sync_state WHERE substr(key, 1, length(?1)) = ?1 AND key <> ?1 || 'uid_validity'",
                        (f"{account}/",),
                    )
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

    with closing(connect_index(db_path)) as conn, conn:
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
                        print(f"      {eid} | {printable(pid)} | {printable(fn)}")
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
            print(f"      {printable(label)} ({printable(account)}): {count}")
        print("\n    Archived before ownmail could tell the folder was trash/spam.")
        print("    Nothing is changed automatically — the match is by folder name,")
        print("    so check them before deleting anything.")
        print("    'ownmail reconcile' reports the same mail against the current")
        print("    download filter. It can move mail without a real label to the")
        print("    bin, where you can restore it for 30 days.")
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
            if missing_entries:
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


def _print_some(items, verbose: bool) -> None:
    """Print the first five items, or all with verbose."""
    items = list(items)
    for item in items if verbose else items[:5]:
        print(f"      {printable(item)}")
    if not verbose and len(items) > 5:
        print(f"      ... and {len(items) - 5} more (use --verbose to show all)")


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
        provider.uid_validity = archive.uid_validity(account)
    else:
        print(f"❌ sync-check is not supported for source type '{source_type}'")
        return

    # Every local message ID for this account, with the hash of its contents and its file
    with closing(connect_index(archive.db.db_path)) as conn:
        local = {
            provider_id: (content_hash, filename)
            for provider_id, content_hash, filename in conn.execute(
                "SELECT provider_id, content_hash, filename FROM emails WHERE account = ?", (account,)
            )
        }
    # A download records the ID of each server copy that it finds archived under another one
    archived_hashes = {content_hash for content_hash, _ in local.values() if content_hash}
    copies = {
        msg_id: content_hash
        for msg_id, content_hash in archive.db.get_archived_copies(account).items()
        if content_hash in archived_hashes
    }

    copy_ids = {}
    for msg_id, content_hash in copies.items():
        copy_ids.setdefault(content_hash, []).append(msg_id)

    def ids_of(msg_id: str) -> list[str]:
        return [msg_id, *copy_ids.get(local[msg_id][0], ())]

    def rebuilt_folders(msg_id: str) -> set[str]:
        """The rebuilt folders where a local message has an old ID and no new one."""
        ids = set(ids_of(msg_id))
        outdated = set(filter(provider.is_outdated, ids))
        return set(map(provider.id_folder, outdated)) - set(map(provider.id_folder, ids - outdated))

    def uncertain_folders(msg_id: str) -> set[str]:
        return set(map(provider.id_folder, ids_of(msg_id))).intersection(provider.uncertain_folders)

    provider.authenticate()

    # Get all message IDs from server
    print("Fetching message IDs from server...")
    try:
        server_ids = set(provider.get_all_message_ids())
        # The scan returns one ID of each message, but any copy can be the archived one
        message_copies = provider.message_copies if source_type == "imap" else {}
        listed_ids = server_ids | message_copies.keys()
        server_ids = {next(i for i in message_copies.get(msg_id, [msg_id]) if i in server_ids) for msg_id in server_ids}
        copied_hashes = {copies[msg_id] for msg_id in listed_ids if msg_id in copies}
        archived_ids = local.keys() | copies.keys()
        on_local_not_server = {msg_id for msg_id in local.keys() - listed_ids if local[msg_id][0] not in copied_hashes}
        if source_type == "imap":
            for msg_id in sorted(on_local_not_server):
                if not (rebuilt_folders(msg_id) or uncertain_folders(msg_id)):
                    continue
                found = provider.find_message(archive.archive_dir / local[msg_id][1])
                if found is not None:
                    on_local_not_server.remove(msg_id)
                    archived_ids.update(found)
    finally:
        # Release an IMAP listing even when Ctrl-C aborts the sweep.
        provider.close()

    print(f"\nServer: {len(server_ids)} emails")
    print(f"Local:  {len(local)} emails\n")

    # Find differences
    on_server_not_local = {
        msg_id for msg_id in server_ids if archived_ids.isdisjoint((msg_id, *message_copies.get(msg_id, ())))
    }
    in_sync = server_ids - on_server_not_local

    # Without a Message-ID, only the next download can tell which old and new IDs of a rebuilt folder match
    old_ids, new_ids, unchecked = set(), set(), []
    if source_type == "imap":
        new_folders = {
            msg_id: set(map(provider.id_folder, message_copies.get(msg_id, [msg_id]))) for msg_id in on_server_not_local
        }
        folders = set().union(*map(rebuilt_folders, on_local_not_server)) & set().union(*new_folders.values())
        old_ids = {msg_id for msg_id in on_local_not_server if rebuilt_folders(msg_id) & folders}
        new_ids = {msg_id for msg_id in on_server_not_local if new_folders[msg_id] & folders}
        on_server_not_local -= new_ids
        on_local_not_server -= old_ids
        uncertain = {msg_id for msg_id in on_local_not_server if uncertain_folders(msg_id)}
        on_local_not_server -= uncertain
        unchecked = sorted(set(provider.unchecked_folders).union(*map(uncertain_folders, uncertain)))

    print("-" * 50)
    print("Sync Check Complete!")
    print(f"  ✓ In sync: {len(in_sync)}")

    # Display differences
    if on_server_not_local:
        print(f"  ↓ On server but not local: {len(on_server_not_local)}")
        _print_some(on_server_not_local, verbose)
        print("\n  Run 'backup' to download these emails.")

    if new_ids:
        print(f"  ? In rebuilt folders: {len(new_ids)} on server, {len(old_ids)} local")
        _print_some(new_ids, verbose)
        print("\n  The server gave this mail new IDs. Run 'download' to match it, then 'sync-check' again.")

    if unchecked:
        print(f"  ? Could not check: {', '.join(map(printable, unchecked))}")

    if on_local_not_server:
        print(f"  ✗ On local but not on server (deleted from server?): {len(on_local_not_server)}")
        _print_some([f"{local[msg_id][1]} ({msg_id})" for msg_id in on_local_not_server], verbose)

    if not (on_server_not_local or on_local_not_server or new_ids or unchecked):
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
    with closing(connect_index(archive.db.db_path)) as conn, conn:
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


def _saved_or(derived: list[str], saved: list[str] | None) -> list[str]:
    """Labels for a message whose sidecar wins over labels derived elsewhere."""
    return derived if saved is None else saved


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
    error_count = 0

    with closing(connect_index(archive.db.db_path)) as conn, conn:
        for i, (email_id, provider_id, filename) in enumerate(emails, 1):
            if i % 200 == 0:
                conn.commit()  # Other writers, such as a label edit, wait for it

            if ":" not in provider_id:
                skip_count += 1
                continue

            folder = provider_id.rsplit(":", 1)[0]
            if not folder:
                skip_count += 1
                continue

            filepath = archive.archive_dir / filename
            # Files are the source of truth — rebuild the DB from disk
            # rather than flattening disk to one folder name.
            try:
                saved, labels = sidecar.update_labels(archive.archive_dir, filepath, partial(_saved_or, [folder]))
            except (OSError, sidecar.UnreadableSidecar) as error:
                print(f"\n  Error processing {printable(filename)}: {printable(error)}")
                error_count += 1
                continue
            if not set_db_labels(conn, email_id, labels):
                skip_count += 1
            elif saved is None:
                success_count += 1
            else:
                restored_count += 1

    print("\n" + "-" * 50)
    print("Update Labels Complete!")
    print(f"  Updated: {success_count} emails")
    if restored_count > 0:
        print(f"  Restored from sidecar: {restored_count}")
    if skip_count > 0:
        print(f"  Skipped: {skip_count}")
    if error_count > 0:
        print(f"  Errors: {error_count}")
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
        with closing(connect_index(archive.db.db_path)) as conn, conn:
            for i, (email_id, provider_id, filename) in enumerate(emails, 1):
                if interrupted:
                    break

                print(f"  [{i}/{len(emails)}] Fetching labels...\033[K", end="\r")

                try:
                    filepath = archive.archive_dir / filename
                    labels = sidecar.load_labels(filepath)
                    if labels is None:
                        labels = provider.get_labels_for_message(provider_id)
                        if labels is None:
                            # The call failed. Leave the email alone so a
                            # later run retries it, rather than recording
                            # "no labels" and clearing it.
                            print(f"\n  Could not fetch labels for {printable(provider_id)}")
                            error_count += 1
                            continue
                    # Labels already owned locally win — the DB is what's stale
                    # here, so it is rebuilt from disk.
                    saved, labels = sidecar.update_labels(archive.archive_dir, filepath, partial(_saved_or, labels))

                    indexed = set_db_labels(conn, email_id, labels)
                    conn.commit()  # Other writers would wait for the next fetch
                    if not indexed:
                        skip_count += 1
                        continue

                    if saved is None:
                        success_count += 1
                    else:
                        restored_count += 1

                except Exception as e:
                    print(f"\n  Error processing {printable(provider_id)}: {printable(e)}")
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


def _current_labels(conn, email_id: str, filepath: Path) -> list[str]:
    """An email's labels as they stand, sidecar first.

    Files are the source of truth (invariant #1), so the sidecar wins wherever
    it exists and the DB is only consulted for emails archived before sidecars.
    """
    labels = sidecar.load_labels(filepath)
    if labels is None:
        labels = get_db_labels(conn, email_id)
    return list(dict.fromkeys(labels))


def _relabeled(
    folders: list[str], strategy: str, unchecked: list[str], indexed: list[str], saved: list[str] | None
) -> list[str]:
    """An email's labels after the repair, from the saved ones or, without a sidecar, the indexed ones."""
    labels = indexed if saved is None else saved
    if strategy == "server":
        # The scan does not tell whether the message left a folder that it could not check
        return list(dict.fromkeys(folders + [label for label in labels if label in unchecked]))
    return labels + [f for f in folders if f not in labels]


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
      whether they have reorganised since capture. It keeps the labels of a
      folder that the scan could not check.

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
    provider.uid_validity = archive.uid_validity(account)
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

    with closing(connect_index(archive.db.db_path)) as conn, conn:
        emails = conn.execute(
            "SELECT email_id, provider_id, filename FROM emails WHERE account = ?",
            (account,),
        ).fetchall()

        if not emails:
            print("No archived emails for this source.")
            return

        print(f"\nComparing {len(emails)} archived emails against {len(membership)} scanned messages...")

        changed: list[tuple[str, list[str], list[str]]] = []
        matched = 0
        unmatched = 0
        skipped = 0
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
            for i, (email_id, provider_id, filename) in enumerate(emails, 1):
                if interrupted:
                    break
                if i % 200 == 0:
                    conn.commit()  # Other writers, such as a label edit, wait for it

                folders = membership.get(provider_id)
                if folders is None:
                    # Not on the server any more, or its UIDs were reissued.
                    unmatched += 1
                    continue

                matched += 1
                folders = list(dict.fromkeys(folders))
                filepath = archive.archive_dir / filename
                try:
                    current = _current_labels(conn, email_id, filepath)
                    new_labels = _relabeled(folders, strategy, provider.uncertain_folders, current, None)
                    if set(new_labels) == set(current):
                        continue
                    if apply:
                        # Sidecar first — it is the source of truth, so an
                        # interrupt between the two writes leaves the repair on
                        # disk and only the rebuildable index behind.
                        saved, new_labels = sidecar.update_labels(
                            archive.archive_dir,
                            filepath,
                            partial(_relabeled, folders, strategy, provider.uncertain_folders, current),
                        )
                        current = current if saved is None else saved
                except (OSError, sidecar.UnreadableSidecar) as error:
                    print(f"\n  Skipped {printable(filename)}: {printable(error)}")
                    skipped += 1
                    continue

                changed.append((filename, current, new_labels))

                if apply:
                    set_db_labels(conn, email_id, new_labels)
                    if len(changed) % 500 == 0:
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
    if provider.uncertain_folders:
        names = ", ".join(map(printable, provider.uncertain_folders))
        print(f"  ? Could not check: {names} (existing labels kept)")
    if skipped:
        print(f"  Sidecar could not be read or written: {skipped} (left untouched)")

    for filename, old, new in changed[:10]:
        print(f"\n    {printable(filename)}")
        print(f"      before: {printable(', '.join(old)) or '(none)'}")
        print(f"      after:  {printable(', '.join(new))}")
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
    trash folder, or before the operator extended ``exclude_folders`` — stays
    put until something goes looking for it. This is that something, and it is
    a standing capability rather than a migration because the filter is
    user-editable and will move again. Mail with only an old Inbox or Drafts
    label is counted and never moved. See ``ownmail/reconcile.py``.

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
            print(f"      {printable(account)}: {count}")

    print(f"\n{'Moving' if apply else 'Would move'} to ownmail's bin: {len(plan.sweep)} emails")
    for label, account, count in reconcile.counts_by_label(plan.sweep):
        print(f"      {printable(label)} ({printable(account)}): {count}")
    if verbose:
        for candidate in plan.sweep:
            print(f"        {candidate.email_id}  {printable(', '.join(candidate.rejected))}")

    if plan.stale:
        print(f"\nStaying (only an old Inbox or Drafts label): {len(plan.stale)} emails")
        for label, account, count in reconcile.counts_by_label(plan.stale):
            print(f"      {printable(label)} ({printable(account)}): {count}")
        if verbose:
            for candidate in plan.stale:
                print(f"        {candidate.email_id}  {printable(', '.join(candidate.rejected))}")

    if plan.reported:
        print(f"\nReported only — filed elsewhere too: {len(plan.reported)} emails")
        for label, account, count in reconcile.counts_by_label(plan.reported):
            print(f"      {printable(label)} ({printable(account)}): {count}")
        print("\n  These carry a real label alongside the rejected one, so the")
        print("  archive holds them for a reason the filter doesn't see. Left alone.")
        if verbose:
            for candidate in plan.reported:
                print(
                    f"        {candidate.email_id}  {printable(', '.join(candidate.rejected))} + {printable(', '.join(candidate.kept))}"
                )

    print("\n" + "-" * 50)
    if not plan.sweep:
        print("Nothing to move.")
        print("-" * 50 + "\n")
        return

    if not apply:
        print("Dry run — nothing moved.")
        print("  Re-run with --apply to move them to ownmail's bin. You can restore")
        print("  them for 30 days, unless you empty the bin sooner. After that,")
        print("  'serve' and 'download' delete them when they start.")
        print("-" * 50 + "\n")
        return

    moved, missing = _move_to_bin(archive, plan.sweep)
    print(f"Moved to the bin: {moved} emails")
    if missing:
        print(f"  Not found: {missing} (already moved or deleted)")
    print("\n  Review them in the web UI's Trash within 30 days, and restore")
    print("  anything that should have stayed. After that, 'serve' and 'download'")
    print("  delete them when they start. Emptying the bin deletes them at once.")
    print("-" * 50 + "\n")


def _move_to_bin(archive: EmailArchive, candidates: list) -> tuple[int, int]:
    """Move swept messages to ownmail's bin, one at a time.

    Each move is independent and self-contained, so an interrupt costs at most
    the message in flight and re-running picks up where it stopped — messages
    already in the bin aren't candidates any more.

    One that cannot be moved, for example because its file is not inside the
    archive, is printed, and the run goes on. An error of the whole database
    ends it, because the next message would fail too.

    Returns:
        (moved, missing) counts
    """
    moved = 0
    missing = 0
    untried = len(candidates)
    failed = []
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
            untried -= 1
            try:
                if archive.trash_email(candidate.email_id):
                    moved += 1
                else:
                    missing += 1
            except (OSError, LockHeld, sqlite3.Error) as error:
                failed.append(f"{candidate.email_id}: {error}")
                if is_database_failure(error):
                    break
            if moved % 500 == 0:
                print(f"  Moved {moved}...\033[K", end="\r", flush=True)
    finally:
        signal.signal(signal.SIGINT, original_handler)
        _print_file_list(failed, "Could not move", verbose=False)
        if untried:
            print(f"Stopped early. Moved: {moved}. Not tried: {untried} emails")

    return moved, missing


def _print_file_list(files: list, label: str, verbose: bool, max_show: int = 5) -> None:
    """Helper to print a list of files with truncation unless verbose."""
    if not files:
        return
    print(f"  {label}: {len(files)}")
    show_count = len(files) if verbose else min(len(files), max_show)
    for f in files[:show_count]:
        print(f"      {printable(f)}")
    if not verbose and len(files) > max_show:
        print(f"      ... and {len(files) - max_show} more (use --verbose to show all)")


def cmd_list_unknown(
    archive: EmailArchive,
    verbose: bool = False,
) -> None:
    """List emails without a parsed date, for manual inspection or reprocessing.

    Args:
        archive: EmailArchive instance
        verbose: Show full file paths and additional details
    """
    print("\n" + "=" * 50)
    print("ownmail - Unknown Emails")
    print("=" * 50 + "\n")

    db_path = archive.db.db_path

    with closing(connect_index(db_path)) as conn, conn:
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
        print(f"  {printable(account)}: {len(emails)} emails")
        if verbose:
            for _email_id, filename in emails:
                print(f"    - {printable(filename)}")
                # Try to extract date from email file
                filepath = archive.archive_dir / filename
                if filepath.exists():
                    try:
                        import email

                        with open(filepath, "rb") as f:
                            msg = email.message_from_binary_file(f)
                        date_header = msg.get("Date", "")
                        subject = msg.get("Subject", "")[:50]
                        print(f"      Date header: {printable(date_header)}")
                        print(f"      Subject: {printable(subject)}...")
                    except Exception as e:
                        print(f"      Error reading: {printable(e)}")
        print()

    print("-" * 50)
    print("These emails have unparseable Date headers.")
    print("Search includes them, after dated emails when sorted by date.")
    print("A search with before: or after: leaves them out.")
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
