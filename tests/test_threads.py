"""Thread grouping inputs and components (doc-11)."""

import email
import itertools
import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import pytest

from ownmail import GmailArchive, commands
from ownmail.active_cache import ActiveCache
from ownmail.archive import EmailArchive
from ownmail.database import ArchiveDatabase
from ownmail.parser import EmailParser
from ownmail.threads import _read_inputs, group_threads, refresh_threads, thread_member_ids

ACCOUNT = "reader@example.test"
RAW = (
    b"From: sender@example.test\r\n"
    b"To: reader@example.test\r\n"
    b"Subject: Re: RE:fwd:  Quarterly   Plan\r\n"
    b"Date: Mon, 15 Jan 2024 10:00:00 +0000\r\n"
    b"Message-ID: <Child@Example.test>\r\n"
    b"References: <root@example.test> <bad token@x> junk\r\n"
    b" <Parent@Example.test>\r\n"
    b"In-Reply-To: <Parent@Example.test>\r\n"
    b"\r\n"
    b"Body\r\n"
)
EXPECTED = {
    "message_id": "<Child@Example.test>",
    "references": ["<root@example.test>", "<Parent@Example.test>"],
    "in_reply_to": ["<Parent@Example.test>"],
}


def rec(email_id, message_id=None, references=(), in_reply_to=()):
    """Build a grouping record."""
    return (email_id, message_id, list(references), list(in_reply_to))


# -- Input extraction ---------------------------------------------------------


def test_parse_file_derives_inputs_from_headers():
    assert EmailParser.parse_file(content=RAW)["thread_inputs"] == EXPECTED


def test_eight_bit_identifiers_are_ignored_and_indexing_succeeds(tmp_path):
    raw = b"From: a@x\r\nSubject: Hi\r\nMessage-ID: <caf\xe9@x>\r\nReferences: <r\xff@x> <ok@x>\r\n\r\nBody\r\n"
    inputs = EmailParser.parse_file(content=raw)["thread_inputs"]
    assert (inputs["message_id"], inputs["references"]) == (None, ["<ok@x>"])
    root = tmp_path / "archive"
    root.mkdir()
    archive = EmailArchive(root, {})
    owned(archive, "a", raw)
    assert archive.db.is_indexed("a")
    entry = ActiveCache(root).put(
        source_name="mail", account=ACCOUNT, provider_id="1", identity="epoch:1", roles=[], labels=[], raw=raw
    )
    assert stored(ActiveCache(root).db.db_path, entry["id"])[1] == json.dumps(["<ok@x>"])


@pytest.mark.parametrize(
    ("value", "identifiers"),
    [
        ("(ticket <tag@x>) <parent@x>", ["<parent@x>"]),
        ("<a@x> (see (nested <n@x>) too) <b@x>", ["<a@x>", "<b@x>"]),
        (r"(escaped \) <e@x>) <a@x>", ["<a@x>"]),
        ('"quoted (paren" <a@x> "<q@x>"', ["<a@x>"]),
        (r'"escaped \" quote <q@x>" <a@x>', ["<a@x>"]),
        ('<"x(y)"@x> <a@x>(c)<b@x>', ['<"x(y)"@x>', "<a@x>", "<b@x>"]),
        ("<broken (comment <c@x>) <a@x>", ["<a@x>"]),
        ("<a@x> (unterminated <u@x>", ["<a@x>"]),
        ("<unknown> <a@x>", ["<a@x>"]),
        ("<alice@> <a@x>", ["<a@x>"]),
        ("<@example.test> <a@x>", ["<a@x>"]),
    ],
)
def test_only_well_formed_identifiers_outside_comments_and_quoted_strings(value, identifiers):
    raw = f"Message-ID: {value}\r\nReferences: {value}\r\nIn-Reply-To: {value}\r\n\r\nx".encode()
    inputs = EmailParser.parse_file(content=raw)["thread_inputs"]
    assert (inputs["message_id"], inputs["references"], inputs["in_reply_to"]) == (
        identifiers[0],
        identifiers,
        identifiers,
    )


def test_unparseable_message_still_yields_empty_inputs(monkeypatch):
    monkeypatch.setattr(email, "message_from_bytes", lambda *a, **k: 1 / 0)
    inputs = EmailParser.parse_file(content=b"x")["thread_inputs"]
    assert inputs == {"message_id": None, "references": [], "in_reply_to": []}


# -- Grouping -----------------------------------------------------------------


def test_reference_chain_groups_under_smallest_email_id():
    records = [
        rec("c", "<c@x>", ["<a@x>", "<b@x>"], ["<b@x>"]),
        rec("b", "<b@x>", ["<a@x>"], ["<a@x>"]),
        rec("a", "<a@x>"),
        rec("z", "<z@x>"),
    ]
    assert group_threads(records) == {"a": "a", "b": "a", "c": "a"}


def test_siblings_group_through_a_missing_ancestor():
    records = [rec("2", "<s2@x>", in_reply_to=["<gone@x>"]), rec("1", "<s1@x>", ["<gone@x>"])]
    assert group_threads(records) == {"1": "1", "2": "1"}


def test_message_without_message_id_links_through_its_references():
    assert group_threads([rec("b", None, ["<a@x>"]), rec("a", "<a@x>")]) == {"a": "a", "b": "a"}


def test_identifiers_compare_case_sensitively():
    assert group_threads([rec("a", "<A@x>"), rec("b", None, ["<a@x>"])]) == {}


def test_duplicate_and_cyclic_references_terminate():
    records = [
        rec("a", "<a@x>", ["<b@x>", "<b@x>", "<a@x>"], ["<b@x>"]),
        rec("b", "<b@x>", ["<a@x>"], ["<a@x>"]),
    ]
    assert group_threads(records) == {"a": "a", "b": "a"}


def test_copies_sharing_a_message_id_join():
    assert group_threads([rec("owned", "<m@x>"), rec("active", "<m@x>")]) == {"active": "active", "owned": "active"}


def test_result_does_not_depend_on_input_order():
    records = [
        rec("o", "<o@x>"),
        rec("f", "<f@x>"),
        rec("g", "<g@x>", ["<f@x>"]),
        rec("h"),
        rec("s1", "<s1@x>", ["<gone@x>"]),
        rec("s2", "<s2@x>", in_reply_to=["<gone@x>"]),
    ]
    expected = {"f": "f", "g": "f", "s1": "s1", "s2": "s1"}
    for order in itertools.permutations(records):
        assert group_threads(order) == expected


# -- Storage ------------------------------------------------------------------


def stored(db_path, email_id):
    with closing(sqlite3.connect(db_path)) as conn:
        return conn.execute(
            "SELECT message_id, references_json, in_reply_to_json FROM thread_inputs WHERE email_id = ?",
            (email_id,),
        ).fetchone()


STORED = (EXPECTED["message_id"], json.dumps(EXPECTED["references"]), json.dumps(EXPECTED["in_reply_to"]))


def _rebuild(archive, eid, path):
    with closing(sqlite3.connect(archive.db.db_path)) as conn:
        assert commands._index_email_for_rebuild(archive, eid, path, conn)
        conn.commit()


@pytest.mark.parametrize(
    "index",
    [
        lambda archive, eid, path: commands._index_single_email(archive, eid, path),
        _rebuild,
        lambda archive, eid, path: archive._index_email(eid, path),
        lambda archive, eid, path: GmailArchive(archive.archive_dir).index_email(eid, path),
    ],
    ids=["single", "rebuild", "archive", "compat"],
)
def test_index_paths_write_inputs(temp_dir, index):
    archive = EmailArchive(temp_dir, {})
    path = temp_dir / "m.eml"
    path.write_bytes(RAW)
    eid = ArchiveDatabase.make_email_id(ACCOUNT, "p1")
    archive.db.mark_downloaded(eid, "p1", "m.eml", account=ACCOUNT)
    index(archive, eid, path)
    assert stored(archive.db.db_path, eid) == STORED


def test_import_registration_writes_inputs(temp_dir):
    archive = EmailArchive(temp_dir, {})
    path = temp_dir / "m.eml"
    path.write_bytes(RAW)
    with closing(sqlite3.connect(archive.db.db_path)) as conn:
        assert archive._register_and_index(path, RAW, "p1", ACCOUNT, conn) == "imported"
        conn.commit()
    assert stored(archive.db.db_path, ArchiveDatabase.make_email_id(ACCOUNT, "p1")) == STORED


def test_active_cache_indexing_and_rebuild_write_inputs(tmp_path):
    cache = ActiveCache(tmp_path / "archive")
    entry = cache.put(
        source_name="mail",
        account=ACCOUNT,
        provider_id="42",
        identity="epoch:42",
        roles=["inbox"],
        labels=["INBOX"],
        raw=RAW,
        checked_at="2024-01-01T12:00:00+00:00",
    )
    assert stored(cache.db.db_path, entry["id"]) == STORED
    with closing(sqlite3.connect(cache.db.db_path)) as conn, conn:
        conn.execute("DELETE FROM thread_inputs")
    cache.rebuild_index()
    assert stored(cache.db.db_path, entry["id"]) == STORED


def test_reindex_without_inputs_drops_stale_row(temp_dir):
    db = ArchiveDatabase(temp_dir)
    db.mark_downloaded("e1", "p1", "m.eml", account=ACCOUNT)
    db.index_email("e1", "s", "f", "t", "d", "b", "", thread_inputs=EXPECTED)
    db.index_email("e1", "s", "f", "t", "d", "b", "")
    assert stored(db.db_path, "e1") is None


def test_deleting_an_emails_row_removes_its_thread_rows(temp_dir):
    db = ArchiveDatabase(temp_dir)
    for eid in ("e1", "e2"):
        db.mark_downloaded(eid, eid, f"{eid}.eml", account=ACCOUNT)
        db.index_email(eid, "s", "f", "t", "d", "b", "", thread_inputs=EXPECTED)
    with closing(sqlite3.connect(db.db_path)) as conn, conn:
        conn.executemany("INSERT INTO thread_members VALUES (?, 'e1')", [("e1",), ("e2",)])
        conn.execute("DELETE FROM emails WHERE email_id = 'e1'")
        assert conn.execute("SELECT email_id FROM thread_inputs").fetchall() == [("e2",)]
        assert conn.execute("SELECT email_id FROM thread_members").fetchall() == [("e2",)]


# -- Refresh, backfill and lookup ----------------------------------------------


def message(mid, refs=(), subject="Topic", sender="sender@example.test"):
    headers = f"From: {sender}\r\nSubject: {subject}\r\nMessage-ID: {mid}\r\n"
    if refs:
        headers += f"References: {' '.join(refs)}\r\n"
    return (headers + "\r\nBody\r\n").encode()


def owned(archive, eid, raw):
    """Download and index a message the way a normal capture does."""
    path = archive.archive_dir / f"{eid}.eml"
    path.write_bytes(raw)
    archive.db.mark_downloaded(eid, eid, path.name, account=ACCOUNT)
    archive._index_email(eid, path)


def membership(db_path):
    with closing(sqlite3.connect(db_path)) as conn:
        return sorted(conn.execute("SELECT email_id, thread_id FROM thread_members").fetchall())


def all_inputs(db_path):
    with closing(sqlite3.connect(db_path)) as conn:
        return sorted(conn.execute("SELECT * FROM thread_inputs").fetchall())


def chain(archive):
    """Owned a <- b <- c <- d, each referencing only its parent."""
    owned(archive, "a", message("<a@x>"))
    owned(archive, "b", message("<b@x>", ["<a@x>"]))
    owned(archive, "c", message("<c@x>", ["<b@x>"]))
    owned(archive, "d", message("<d@x>", ["<c@x>"]))


def test_refresh_joins_active_copy_to_its_owned_capture(tmp_path):
    root = tmp_path / "archive"
    root.mkdir()
    entry = ActiveCache(root).put(
        source_name="mail",
        account=ACCOUNT,
        provider_id="42",
        identity="epoch:42",
        roles=["inbox"],
        labels=["INBOX"],
        raw=RAW,
        checked_at="2024-01-01T12:00:00+00:00",
    )
    archive = EmailArchive(root, {})
    owned(archive, "o1", RAW)
    owned(archive, "o2", message("<other@x>"))
    archive.refresh_threads()
    assert archive.db.get_thread_member_ids("o1") == sorted(["o1", entry["id"]])
    assert archive.db.get_thread_member_ids(entry["id"]) == sorted(["o1", entry["id"]])
    assert archive.db.get_thread_member_ids("o2") == ["o2"]


def test_refresh_joins_a_reply_to_a_parent_whose_message_id_has_a_comment(temp_dir):
    archive = EmailArchive(temp_dir, {})
    owned(archive, "parent", message("(ticket <tag@x>) <parent@x>"))
    owned(archive, "reply", message("<reply@x>", ["<parent@x>"]))
    archive.refresh_threads()
    assert archive.db.get_thread_member_ids("reply") == ["parent", "reply"]


def test_equal_subjects_and_a_reply_prefix_never_join_messages(temp_dir):
    archive = EmailArchive(temp_dir, {})
    owned(archive, "original", message("<original@x>", subject="Invoice"))
    owned(archive, "reply", message("<reply@x>", subject="Re: Invoice"))
    archive.refresh_threads()
    assert membership(archive.db.db_path) == []


def test_placeholder_reference_shared_by_unrelated_messages_never_joins_them(temp_dir):
    archive = EmailArchive(temp_dir, {})
    owned(archive, "receipt", message("<receipt@x>", ["<unknown>"], subject="Receipt"))
    owned(archive, "newsletter", message("<newsletter@x>", ["<unknown>"], subject="Newsletter"))
    archive.refresh_threads()
    assert membership(archive.db.db_path) == []


def test_reply_with_a_changed_subject_stays_in_its_parents_thread(temp_dir):
    archive = EmailArchive(temp_dir, {})
    owned(archive, "parent", message("<parent@x>", subject="Plan"))
    owned(archive, "reply", message("<reply@x>", ["<parent@x>"], subject="Venue for next month"))
    archive.refresh_threads()
    assert archive.db.get_thread_member_ids("reply") == ["parent", "reply"]


def test_refresh_reads_active_inputs_without_opening_the_cache(tmp_path, monkeypatch):
    root = tmp_path / "archive"
    root.mkdir()
    entry = ActiveCache(root).put(
        source_name="mail", account=ACCOUNT, provider_id="42", identity="epoch:42", roles=[], labels=[], raw=RAW
    )
    archive = EmailArchive(root, {})
    owned(archive, "o1", RAW)

    def refuse(*args, **kwargs):
        raise ValueError("Active cache belongs to a different archive or version")

    monkeypatch.setattr(ActiveCache, "__init__", refuse)
    commands.cmd_rebuild(archive, file_path=root / "o1.eml")
    assert archive.db.get_thread_member_ids("o1") == sorted(["o1", entry["id"]])

    for damage in ("UPDATE thread_inputs SET references_json = '['", "DROP TABLE thread_inputs"):
        with closing(sqlite3.connect(tmp_path / ".archive-active" / "ownmail.db")) as conn, conn:
            conn.execute(damage)
        archive.refresh_threads()
        assert archive.db.get_thread_member_ids("o1") == ["o1"]


def test_refresh_ignores_stored_inputs_of_a_cache_for_another_archive(tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    ActiveCache(other).put(
        source_name="mail",
        account=ACCOUNT,
        provider_id="42",
        identity="epoch:42",
        roles=[],
        labels=[],
        raw=message("<bridge@x>", ["<o1@x>", "<o2@x>"]),
    )
    root = tmp_path / "archive"
    root.mkdir()
    archive = EmailArchive(root, {"active_cache_dir": str(tmp_path / ".other-active")})
    owned(archive, "o1", message("<o1@x>"))
    owned(archive, "o2", message("<o2@x>"))
    for marker in (None, b"{"):
        if marker:
            (tmp_path / ".other-active" / "active-cache.json").write_bytes(marker)
        archive.refresh_threads()
        assert membership(archive.db.db_path) == []


def test_refresh_reads_a_relative_active_cache_dir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "archive"
    root.mkdir()
    entry = ActiveCache(root, Path("rel-active")).put(
        source_name="mail", account=ACCOUNT, provider_id="42", identity="epoch:42", roles=[], labels=[], raw=RAW
    )
    archive = EmailArchive(root, {"active_cache_dir": "rel-active"})
    owned(archive, "o1", RAW)
    archive.refresh_threads()
    assert archive.db.get_thread_member_ids("o1") == sorted(["o1", entry["id"]])


def test_refresh_after_removal_splits_the_bridged_component(temp_dir):
    archive = EmailArchive(temp_dir, {})
    chain(archive)
    archive.refresh_threads()
    assert archive.db.get_thread_member_ids("a") == ["a", "b", "c", "d"]
    with closing(sqlite3.connect(archive.db.db_path)) as conn, conn:
        conn.execute("DELETE FROM emails WHERE email_id = 'b'")
    archive.refresh_threads()
    assert archive.db.get_thread_member_ids("a") == ["a"]
    assert archive.db.get_thread_member_ids("d") == ["c", "d"]


def test_failed_refresh_keeps_previous_membership(temp_dir, monkeypatch):
    archive = EmailArchive(temp_dir, {})
    chain(archive)
    archive.refresh_threads()
    before = membership(archive.db.db_path)

    class Failing(dict):
        def items(self):
            yield ("a", "zzz")
            raise RuntimeError("interrupted mid-write")

    monkeypatch.setattr("ownmail.threads.group_threads", lambda records: Failing())
    with pytest.raises(RuntimeError):
        refresh_threads(archive.db.db_path)
    assert membership(archive.db.db_path) == before


def test_refresh_holds_the_write_lock_from_reading_inputs_until_it_publishes(temp_dir, monkeypatch):
    archive = EmailArchive(temp_dir, {})
    owned(archive, "parent", message("<parent@x>"))

    def refuse_another_writer():
        with closing(sqlite3.connect(archive.db.db_path, timeout=0)) as other:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                other.execute("BEGIN IMMEDIATE")

    def read_while_another_writer_starts(conn):
        refuse_another_writer()
        return _read_inputs(conn)

    def group_while_another_writer_starts(records):
        refuse_another_writer()
        return group_threads(records)

    monkeypatch.setattr("ownmail.threads._read_inputs", read_while_another_writer_starts)
    monkeypatch.setattr("ownmail.threads.group_threads", group_while_another_writer_starts)
    archive.refresh_threads()
    owned(archive, "reply", message("<reply@x>", ["<parent@x>"]))
    archive.refresh_threads()
    assert archive.db.get_thread_member_ids("parent") == ["parent", "reply"]


def test_backfill_from_files_reproduces_indexed_membership(temp_dir):
    archive = EmailArchive(temp_dir, {})
    chain(archive)
    owned(archive, "e", message("<e@x>", subject="Re: Topic"))
    archive.trash_email("d")
    archive.refresh_threads()
    inputs, members = all_inputs(archive.db.db_path), membership(archive.db.db_path)
    assert len(inputs) == 5 and members
    with closing(sqlite3.connect(archive.db.db_path)) as conn, conn:
        conn.execute("DELETE FROM thread_inputs")
        conn.execute("DELETE FROM thread_members")
    commands.cmd_rebuild(archive, only="threads")
    assert all_inputs(archive.db.db_path) == inputs
    assert membership(archive.db.db_path) == members


def message_id_groups(db_path):
    """Threads as sorted Message-ID lists, which do not depend on an archive's email IDs."""
    with closing(sqlite3.connect(db_path)) as conn:
        rows = conn.execute(
            "SELECT thread_id, message_id FROM thread_members JOIN thread_inputs USING (email_id)"
        ).fetchall()
    groups: dict = {}
    for thread_id, message_id in rows:
        groups.setdefault(thread_id, []).append(message_id)
    return sorted(sorted(group) for group in groups.values())


def test_fresh_scan_of_imported_files_reproduces_the_grouping(tmp_path):
    incoming = tmp_path / "incoming"
    incoming.mkdir()
    alice, bob = "alice@example.test", "bob@example.test"
    (incoming / "parent.eml").write_bytes(message("<parent@x>", sender=alice))
    (incoming / "reply.eml").write_bytes(message("<reply@x>", ["<parent@x>"], subject="Re: Topic", sender=bob))
    (incoming / "plan.eml").write_bytes(message("<plan@x>", subject="Plan", sender=alice))
    (incoming / "re-plan.eml").write_bytes(message("<re-plan@x>", subject="Re: Plan", sender=bob))
    expected = [["<parent@x>", "<reply@x>"]]

    imported = EmailArchive(tmp_path / "imported", {})
    commands.cmd_import(imported, incoming, account=ACCOUNT)
    assert message_id_groups(imported.db.db_path) == expected

    scanned = EmailArchive(tmp_path / "scanned", {})
    for path in imported.archive_dir.rglob("*.eml"):
        shutil.copy(path, scanned.archive_dir / path.name)
    commands.cmd_scan(scanned)
    with closing(sqlite3.connect(scanned.db.db_path)) as conn:
        accounts = conn.execute("SELECT DISTINCT account FROM emails ORDER BY account").fetchall()
    assert accounts == [(alice,), (bob,)]
    assert message_id_groups(scanned.db.db_path) == expected


def test_index_with_the_earlier_input_columns_is_recreated_and_refilled(temp_dir):
    archive = EmailArchive(temp_dir, {})
    owned(archive, "parent", message("<parent@x>"))
    owned(archive, "reply", message("<reply@x>", ["<parent@x>"]))
    with closing(sqlite3.connect(archive.db.db_path)) as conn, conn:
        conn.execute("DROP TABLE thread_inputs")
        conn.execute(
            "CREATE TABLE thread_inputs (email_id TEXT PRIMARY KEY, account TEXT, message_id TEXT, "
            "references_json TEXT NOT NULL, in_reply_to_json TEXT NOT NULL, "
            "subject_key TEXT NOT NULL, is_reply INTEGER NOT NULL)"
        )
        conn.execute("INSERT INTO thread_inputs VALUES ('parent', ?, '<parent@x>', '[]', '[]', 'topic', 0)", (ACCOUNT,))
        conn.execute("INSERT OR REPLACE INTO thread_members VALUES ('parent', 'stale'), ('reply', 'stale')")

    archive = EmailArchive(temp_dir, {})
    assert archive.db.get_thread_member_ids("parent") == ["parent"]
    assert archive.db.get_thread_member_ids("reply") == ["reply"]
    with closing(sqlite3.connect(archive.db.db_path)) as conn:
        columns = [row[1] for row in conn.execute("PRAGMA table_info(thread_inputs)")]
    assert columns == ["email_id", "message_id", "references_json", "in_reply_to_json"]
    assert all_inputs(archive.db.db_path) == []
    owned(archive, "later", RAW)
    assert stored(archive.db.db_path, "later") == STORED
    commands.cmd_rebuild(archive, only="threads")
    assert archive.db.get_thread_member_ids("reply") == ["parent", "reply"]


def test_interrupted_backfill_resumes_where_it_stopped(temp_dir, monkeypatch, capsys):
    import signal

    archive = EmailArchive(temp_dir, {})
    chain(archive)
    with closing(sqlite3.connect(archive.db.db_path)) as conn, conn:
        conn.execute("DELETE FROM thread_inputs")
    parse = EmailParser.parse_file
    calls = []

    def interrupt_on_second(**kwargs):
        calls.append(1)
        if len(calls) == 2:
            signal.getsignal(signal.SIGINT)(signal.SIGINT, None)
        return parse(**kwargs)

    monkeypatch.setattr(commands.EmailParser, "parse_file", staticmethod(interrupt_on_second))
    commands.cmd_rebuild(archive, only="threads")
    assert "Run the same command again to resume." in capsys.readouterr().out
    assert len(all_inputs(archive.db.db_path)) == 2
    commands.cmd_rebuild(archive, only="threads")
    assert len(calls) == 4
    assert len(all_inputs(archive.db.db_path)) == 4
    assert archive.db.get_thread_member_ids("a") == ["a", "b", "c", "d"]


def test_interrupted_force_backfill_says_the_next_run_starts_over(temp_dir, monkeypatch, capsys):
    import signal

    archive = EmailArchive(temp_dir, {})
    chain(archive)
    parse = EmailParser.parse_file

    def interrupt(**kwargs):
        signal.getsignal(signal.SIGINT)(signal.SIGINT, None)
        return parse(**kwargs)

    monkeypatch.setattr(commands.EmailParser, "parse_file", staticmethod(interrupt))
    commands.cmd_rebuild(archive, force=True, only="threads")
    out = capsys.readouterr().out
    assert "A forced run starts over each time: run the same command again" in out
    assert "--pattern" in out
    assert "resume" not in out


def test_force_backfill_rederives_every_message_and_skips_missing_files(temp_dir, capsys):
    archive = EmailArchive(temp_dir, {})
    owned(archive, "a", message("<a@x>"))
    owned(archive, "b", message("<b@x>"))
    owned(archive, "gone", message("<gone@x>"))
    (temp_dir / "gone.eml").unlink()
    (temp_dir / "b.eml").write_bytes(message("<b@x>", ["<a@x>"]))
    commands.cmd_rebuild(archive, only="threads")
    assert archive.db.get_thread_member_ids("a") == ["a"]
    commands.cmd_rebuild(archive, force=True, only="threads")
    out = capsys.readouterr().out
    assert "Skipped gone.eml: FileNotFoundError" in out and "Skipped (unreadable or unparseable file): 1" in out
    assert stored(archive.db.db_path, "b")[1] == json.dumps(["<a@x>"])
    assert archive.db.get_thread_member_ids("a") == ["a", "b"]


@pytest.mark.parametrize(
    "selection",
    [lambda archive: {"file_path": archive.archive_dir / "named.eml"}, lambda archive: {"pattern": "name?.e*"}],
    ids=["file", "pattern"],
)
def test_force_backfill_rederives_only_the_selected_messages(temp_dir, selection):
    archive = EmailArchive(temp_dir, {})
    owned(archive, "named", message("<named@x>"))
    owned(archive, "other", message("<other@x>"))
    with closing(sqlite3.connect(archive.db.db_path)) as conn, conn:
        conn.execute("UPDATE thread_inputs SET message_id = '<overwritten@x>'")
    commands.cmd_rebuild(archive, force=True, only="threads", **selection(archive))
    assert stored(archive.db.db_path, "named")[0] == "<named@x>"
    assert stored(archive.db.db_path, "other")[0] == "<overwritten@x>"


def test_backfill_of_one_file_regroups_with_inputs_stored_earlier(temp_dir):
    archive = EmailArchive(temp_dir, {})
    owned(archive, "parent", message("<parent@x>"))
    owned(archive, "reply", message("<reply@x>", ["<parent@x>"]))
    owned(archive, "unselected", message("<unselected@x>", ["<parent@x>"]))
    with closing(sqlite3.connect(archive.db.db_path)) as conn, conn:
        conn.execute("DELETE FROM thread_inputs WHERE email_id != 'reply'")
    # As for the search index, --file selects alone and a pattern beside it is ignored.
    commands.cmd_rebuild(archive, file_path=archive.archive_dir / "parent.eml", pattern="reply", only="threads")
    assert archive.db.get_thread_member_ids("parent") == ["parent", "reply"]
    assert stored(archive.db.db_path, "unselected") is None


def test_backfill_of_one_file_finds_a_symlink_under_its_indexed_name(temp_dir):
    archive = EmailArchive(temp_dir, {})
    owned(archive, "alias", message("<alias@x>"))
    target = archive.archive_dir / "target.eml"
    (archive.archive_dir / "alias.eml").rename(target)
    (archive.archive_dir / "alias.eml").symlink_to(target)
    with closing(sqlite3.connect(archive.db.db_path)) as conn, conn:
        conn.execute("DELETE FROM thread_inputs")
    commands.cmd_rebuild(archive, file_path=archive.archive_dir / "alias.eml", only="threads")
    assert stored(archive.db.db_path, "alias") is not None


@pytest.mark.parametrize(
    "name, reason",
    [("absent.eml", "File not found"), ("unindexed.eml", "File is not in the index"), ("../outside.eml", "outside")],
)
def test_backfill_of_a_file_it_cannot_select_derives_nothing(temp_dir, capsys, name, reason):
    archive = EmailArchive(temp_dir / "archive", {})
    owned(archive, "a", message("<a@x>"))
    (archive.archive_dir / "unindexed.eml").write_bytes(message("<unindexed@x>"))
    (temp_dir / "outside.eml").write_bytes(message("<outside@x>"))
    with closing(sqlite3.connect(archive.db.db_path)) as conn, conn:
        conn.execute("DELETE FROM thread_inputs")
    commands.cmd_rebuild(archive, file_path=archive.archive_dir / name, only="threads")
    assert reason in capsys.readouterr().out
    assert all_inputs(archive.db.db_path) == []


def test_backfill_skips_a_message_the_parser_rejects(temp_dir, monkeypatch, capsys):
    archive = EmailArchive(temp_dir, {})
    owned(archive, "a", message("<a@x>"))
    owned(archive, "b", message("<b@x>"))
    (temp_dir / "b.eml").write_bytes(message("<b@x>", ["<a@x>"]))
    parse = EmailParser.parse_file

    def reject_a(*args, content=None, **kwargs):
        if b"<a@x>" in content and b"References" not in content:
            raise ValueError("parser failure")
        return parse(*args, content=content, **kwargs)

    monkeypatch.setattr(EmailParser, "parse_file", staticmethod(reject_a))
    commands.cmd_rebuild(archive, force=True, only="threads")
    assert "Skipped a.eml: ValueError" in capsys.readouterr().out
    assert stored(archive.db.db_path, "b")[1] == json.dumps(["<a@x>"])


def test_lookup_reads_the_index_without_parsing(temp_dir, monkeypatch):
    archive = EmailArchive(temp_dir, {})
    chain(archive)
    archive.refresh_threads()

    def fail(*args, **kwargs):
        raise AssertionError("lookup parsed a message")

    monkeypatch.setattr(EmailParser, "parse_file", fail)
    monkeypatch.setattr("ownmail.threads.group_threads", fail)
    assert archive.db.get_thread_member_ids("c") == ["a", "b", "c", "d"]
    assert archive.db.get_thread_member_ids("unknown") == ["unknown"]


def test_lookup_on_database_without_thread_tables_is_singleton(tmp_path):
    with closing(sqlite3.connect(tmp_path / "old.db")) as conn:
        conn.execute("CREATE TABLE emails (email_id TEXT PRIMARY KEY)")
        assert thread_member_ids(conn, "e1") == ["e1"]


@pytest.mark.parametrize("only, refreshes", [(None, 1), ("index", 1), ("threads", 1), ("dates", 0), ("sidecars", 0)])
def test_rebuild_refreshes_once_in_modes_that_index(temp_dir, monkeypatch, only, refreshes):
    archive = EmailArchive(temp_dir, {})
    owned(archive, "a", message("<a@x>"))
    calls = []
    monkeypatch.setattr(EmailArchive, "refresh_threads", lambda self: calls.append(self))
    commands.cmd_rebuild(archive, force=True, only=only)
    assert len(calls) == refreshes


@pytest.mark.parametrize("command", ["import", "scan"])
@pytest.mark.parametrize("dry_run, refreshes", [(False, 1), (True, 0)])
def test_import_and_scan_refresh_once(temp_dir, command, dry_run, refreshes):
    archive = EmailArchive(temp_dir, {})
    source_dir = temp_dir.parent / f"{temp_dir.name}-incoming"
    source_dir.mkdir()
    (source_dir / "x.eml").write_bytes(message("<x@x>"))
    (temp_dir / "y.eml").write_bytes(message("<y@x>", ["<x@x>"]))
    calls = []
    with patch.object(EmailArchive, "refresh_threads", lambda self: calls.append(self)):
        if command == "import":
            commands.cmd_import(archive, source_dir, account=ACCOUNT, dry_run=dry_run)
        else:
            commands.cmd_scan(archive, account=ACCOUNT, dry_run=dry_run)
    assert len(calls) == refreshes
