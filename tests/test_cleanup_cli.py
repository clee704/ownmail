"""Cleanup command dispatch preserves the local archive and authentication boundary."""

import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ownmail import cli
from ownmail.live import LiveLookupError
from ownmail.providers.base import ConnectionLost


@pytest.fixture
def cleanup_cli(tmp_path, monkeypatch):
    from ownmail import cleanup

    root = tmp_path / "archive"
    root.mkdir()
    source = {
        "name": "mail",
        "account": "reader@example.test",
        "type": "gmail_api",
        "auth": {"secret_ref": "keychain:oauth-token/reader@example.test"},
    }
    config = {"archive_root": str(root), "sources": [source]}
    summary = {"checked": 0, "eligible": 0, "held": 0, "trashed": 0, "errors": 0, "interrupted": False}
    actual_runner = cleanup.run_cleanup
    runner = Mock(return_value=summary)
    provider = SimpleNamespace(authenticate=Mock(), authenticate_cleanup=Mock(), authorize_cleanup=Mock(), close=Mock())
    factory = Mock(return_value=provider)
    keychain = Mock()
    archive_factory = Mock(side_effect=AssertionError("Cleanup must not initialize the archive"))
    loader = Mock(return_value=config)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "load_config", loader)
    monkeypatch.setattr(cli, "EmailArchive", archive_factory)
    monkeypatch.setattr(cli, "GmailProvider", factory)
    monkeypatch.setattr(cli, "KeychainStorage", keychain)
    monkeypatch.setattr(cleanup, "run_cleanup", runner)
    return SimpleNamespace(
        root=root,
        source=source,
        config=config,
        summary=summary,
        runner=runner,
        actual_runner=actual_runner,
        provider=provider,
        factory=factory,
        keychain=keychain,
        archive_factory=archive_factory,
        loader=loader,
    )


def invoke(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["ownmail", *args])
    cli.main()


@pytest.mark.parametrize("apply", [False, True])
def test_cleanup_previews_unless_apply_is_explicit(cleanup_cli, monkeypatch, capsys, apply):
    case = cleanup_cli
    case.source.update(include_labels=False, exclude_roles=[])
    args = ["cleanup", "--source", "mail"] + (["--apply"] if apply else [])

    invoke(monkeypatch, *args)

    case.factory.assert_called_once_with(
        account=case.source["account"],
        keychain=case.keychain.return_value,
        include_labels=False,
        source_name="mail",
        exclude_roles=[],
    )
    expected = case.provider.authenticate_cleanup if apply else case.provider.authenticate
    unused = case.provider.authenticate if apply else case.provider.authenticate_cleanup
    expected.assert_called_once_with()
    unused.assert_not_called()
    case.provider.authorize_cleanup.assert_not_called()
    call = case.runner.call_args
    assert call.args == (case.root, case.source, case.provider)
    assert call.kwargs["apply"] is apply
    assert call.kwargs["db_path"] == case.root / "ownmail.db"
    assert callable(call.kwargs["report"])
    case.archive_factory.assert_not_called()
    output = capsys.readouterr().out
    assert f"Cleanup {'apply' if apply else 'preview'}: mail (reader@example.test)" in output
    assert "Moved to server Trash: 0" in output


@pytest.mark.parametrize("linked_root", [False, True])
def test_cleanup_preserves_archive_index_cache_and_local_trash(monkeypatch, tmp_path, capsys, linked_root):
    from ownmail.archive import EmailArchive
    from ownmail.thread_protection import ThreadProtection
    from tests.test_live_sync import MailServer, message, owned_rows, sync

    archive = EmailArchive(tmp_path / "archive")
    saved = message("saved", state="eligible", identity="gmail:saved", labels=("Saved",), thread_id="thread")
    discarded = message("local-trash", state="eligible", identity="gmail:local-trash")
    server = MailServer([saved, discarded, message("active")])
    assert sync(archive, server)["success_count"] == 2
    trash_id = next(
        email_id
        for email_id, filename in owned_rows(archive)
        if (archive.archive_dir / filename).read_bytes() == discarded.raw
    )
    assert archive.trash_email(trash_id)
    server.authenticate = Mock()
    server.authenticate_cleanup = Mock(side_effect=AssertionError("Preview must use read-only access"))
    server.verify_cleanup_account = Mock()
    server.check_thread_protection = lambda message_id: ThreadProtection(
        source_name="mail", account=server.account, message_id=message_id, thread_id="thread", complete=True
    )
    server.trash_message = Mock(side_effect=AssertionError("Preview must not move server mail"))
    root = archive.archive_dir
    if linked_root:
        root = tmp_path / "archive-alias"
        root.symlink_to(archive.archive_dir, target_is_directory=True)
    config = {
        "archive_root": str(root),
        "sources": [
            {
                "name": "mail",
                "account": server.account,
                "type": "gmail_api",
                "auth": {"secret_ref": "keychain:synthetic"},
            }
        ],
    }
    forbidden = Mock(side_effect=AssertionError("Cleanup must not initialize the archive"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "load_config", Mock(return_value=config))
    monkeypatch.setattr(cli, "GmailProvider", Mock(return_value=server))
    monkeypatch.setattr(cli, "KeychainStorage", Mock())
    monkeypatch.setattr(cli, "EmailArchive", forbidden)
    before = {path.relative_to(tmp_path): path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}

    invoke(monkeypatch, "cleanup", "--source", "mail")

    after = {path.relative_to(tmp_path): path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    assert after == before
    forbidden.assert_not_called()
    server.trash_message.assert_not_called()
    server.authenticate_cleanup.assert_not_called()
    assert not (archive.archive_dir / ".download.lock").exists()
    output = capsys.readouterr().out
    assert "Eligible: 1" in output
    assert "Held: 1" in output
    assert "Errors: 0" in output


def test_cleanup_honors_archive_override_and_external_index(cleanup_cli, monkeypatch, tmp_path):
    case = cleanup_cli
    override = tmp_path / "selected-archive"
    override.mkdir()
    index_dir = tmp_path / "index"
    case.config["db_dir"] = str(index_dir)

    invoke(monkeypatch, "--archive-root", str(override), "cleanup", "--source", "mail")

    assert case.runner.call_args.args[0] == override
    assert case.runner.call_args.kwargs["db_path"] == index_dir / "ownmail.db"
    assert not index_dir.exists()
    assert list(override.iterdir()) == []


def test_unavailable_index_is_reported_without_creating_it(cleanup_cli, monkeypatch, capsys):
    from ownmail import cleanup

    case = cleanup_cli
    monkeypatch.setattr(cleanup, "run_cleanup", case.actual_runner)

    with pytest.raises(SystemExit) as error:
        invoke(monkeypatch, "cleanup", "--source", "mail")

    assert error.value.code == 1
    assert list(case.root.iterdir()) == []
    output = capsys.readouterr().out
    assert "error: archive: Archive index is unavailable for cleanup" in output
    assert "rebuilding" not in output
    assert "Errors: 1" in output


@pytest.fixture
def imap_cli(cleanup_cli, monkeypatch):
    from ownmail import cleanup_prepare

    case = cleanup_cli
    case.source.update(type="imap", host="imap.example.test")
    case.imap = SimpleNamespace(authenticate=Mock(), verify_cleanup_account=Mock(), close=Mock())
    case.imap_factory = Mock(return_value=case.imap)
    case.prepare = Mock(return_value={**case.summary, "confirmed": 0, "ready": 0})
    monkeypatch.setattr("ownmail.providers.imap.ImapProvider", case.imap_factory)
    monkeypatch.setattr(cleanup_prepare, "prepare_cleanup", case.prepare)
    return case


@pytest.mark.parametrize("args", [["prepare-cleanup"], ["cleanup"], ["cleanup", "--apply"]])
def test_imap_commands_see_folders_that_downloads_skip(imap_cli, monkeypatch, args):
    case = imap_cli
    apply = "--apply" in args
    case.source.update(exclude_folders=["Drafts"], active_exclude_folders=["INBOX"], port=1993)
    if apply:
        case.source["allow_cleanup"] = True

    def finish(*args, **kwargs):
        case.imap.close.assert_not_called()
        return {**case.summary, "confirmed": 0, "ready": 0}

    runner = case.prepare if args == ["prepare-cleanup"] else case.runner
    runner.side_effect = finish
    invoke(monkeypatch, *args, "--source", "mail")

    case.imap_factory.assert_called_once_with(
        account=case.source["account"],
        keychain=case.keychain.return_value,
        host="imap.example.test",
        port=1993,
        source_name="mail",
        allow_cleanup=apply,
    )
    case.imap.authenticate.assert_called_once_with()
    case.imap.verify_cleanup_account.assert_called_once_with()
    assert runner.call_args.args == (case.root, case.source, case.imap)
    case.imap.close.assert_called_once_with()
    case.factory.assert_not_called()
    case.archive_factory.assert_not_called()


@pytest.mark.parametrize("setting", [{}, {"allow_cleanup": False}])
def test_imap_apply_needs_the_setting_before_it_signs_in(imap_cli, monkeypatch, capsys, setting):
    imap_cli.source.update(setting)
    with pytest.raises(SystemExit) as error:
        invoke(monkeypatch, "cleanup", "--source", "mail", "--apply")
    assert error.value.code == 1
    assert "set allow_cleanup: true" in capsys.readouterr().out
    imap_cli.keychain.assert_not_called()
    imap_cli.runner.assert_not_called()


@pytest.mark.parametrize("command", ["cleanup", "prepare-cleanup"])
def test_gmail_over_imap_is_refused_before_it_signs_in(imap_cli, monkeypatch, capsys, command):
    imap_cli.source.update(host="imap.gmail.com")
    with pytest.raises(SystemExit) as error:
        invoke(monkeypatch, command, "--source", "mail")
    assert error.value.code == 1
    assert "requires a source of type gmail_api" in capsys.readouterr().out
    imap_cli.keychain.assert_not_called()


@pytest.mark.parametrize("step", ["authenticate", "verify_cleanup_account"])
@pytest.mark.parametrize(
    "error,text",
    [
        (LiveLookupError("The IMAP server must mark one folder as Trash"), "must mark one folder"),
        (ConnectionLost("The mail server ended the connection"), "ended the connection"),
        (RuntimeError("No password found. Run 'ownmail setup' first."), "Run 'ownmail setup'"),
        (ValueError("private response"), "The IMAP server could not be checked"),
    ],
)
def test_failed_imap_check_closes_the_connection(imap_cli, monkeypatch, capsys, step, error, text):
    getattr(imap_cli.imap, step).side_effect = error
    with pytest.raises(SystemExit) as result:
        invoke(monkeypatch, "cleanup", "--source", "mail")
    assert result.value.code == 1
    output = capsys.readouterr().out
    assert text in output
    assert "private" not in output
    imap_cli.imap.close.assert_called_once_with()
    imap_cli.runner.assert_not_called()


@pytest.mark.parametrize("command", ["cleanup", "authorize-cleanup", "prepare-cleanup"])
def test_cleanup_requires_source_before_loading_config(cleanup_cli, monkeypatch, capsys, command):
    with pytest.raises(SystemExit) as error:
        invoke(monkeypatch, command)
    assert error.value.code == 2
    assert "--source" in capsys.readouterr().err
    cleanup_cli.loader.assert_not_called()
    cleanup_cli.keychain.assert_not_called()


@pytest.mark.parametrize("command", ["cleanup", "authorize-cleanup", "prepare-cleanup"])
def test_unknown_cleanup_source_does_not_authenticate(cleanup_cli, monkeypatch, capsys, command):
    with pytest.raises(SystemExit) as error:
        invoke(monkeypatch, command, "--source", "missing")
    assert error.value.code == 1
    assert "Source 'missing' not found" in capsys.readouterr().out
    cleanup_cli.keychain.assert_not_called()
    cleanup_cli.factory.assert_not_called()
    cleanup_cli.runner.assert_not_called()


@pytest.mark.parametrize("command", ["cleanup", "prepare-cleanup"])
def test_missing_archive_is_not_created_or_authenticated(cleanup_cli, monkeypatch, tmp_path, capsys, command):
    missing = tmp_path / "missing-archive"
    with pytest.raises(SystemExit) as error:
        invoke(monkeypatch, "--archive-root", str(missing), command, "--source", "mail")
    assert error.value.code == 1
    assert "Archive directory does not exist" in capsys.readouterr().out
    assert not missing.exists()
    cleanup_cli.keychain.assert_not_called()
    cleanup_cli.runner.assert_not_called()


def test_cleanup_reports_outcomes_and_fails_on_operation_errors(cleanup_cli, monkeypatch, capsys):
    case = cleanup_cli
    outcomes = {
        "eligible": None,
        "held": "Thread is Active",
        "trashed": None,
        "error": "Local file is unreadable",
        "uncertain": "Server move outcome could not be confirmed",
        "denied": "Current authorization does not permit server cleanup",
    }
    case.summary.update(checked=6, eligible=2, held=1, trashed=1, errors=3)

    def run(*args, report, **kwargs):
        for status, reason in outcomes.items():
            report(
                {
                    "email_id": status + "-message",
                    "status": status,
                    "reason": reason,
                    "checked_at": "2026-09-15T00:00:00Z",
                }
            )
        return case.summary

    case.runner.side_effect = run
    with pytest.raises(SystemExit) as error:
        invoke(monkeypatch, "cleanup", "--source", "mail", "--apply")

    assert error.value.code == 1
    output = capsys.readouterr().out
    for status, reason in outcomes.items():
        assert f"{status}: {status}-message" in output
        if reason:
            assert reason in output
    assert output.count("checked 2026-09-15T00:00:00Z") == 6
    assert "Checked: 6" in output
    assert "Eligible: 2" in output
    assert "Moved to server Trash: 1" in output
    assert "Errors: 3" in output
    assert "retry after resolving the reported errors" in output


def test_interrupted_cleanup_reports_partial_summary(cleanup_cli, monkeypatch, capsys):
    cleanup_cli.summary.update(checked=2, eligible=1, held=1, interrupted=True)
    with pytest.raises(SystemExit) as error:
        invoke(monkeypatch, "cleanup", "--source", "mail")
    assert error.value.code == 1
    output = capsys.readouterr().out
    assert "Checked: 2" in output
    assert "Held: 1" in output
    assert "Cleanup interrupted. Run cleanup again to recheck remaining candidates." in output


@pytest.mark.parametrize("apply", [False, True])
@pytest.mark.parametrize("error", [RuntimeError("sensitive-auth-response"), KeyboardInterrupt()])
def test_cleanup_authentication_failure_exits_safely(cleanup_cli, monkeypatch, capsys, error, apply):
    method = cleanup_cli.provider.authenticate_cleanup if apply else cleanup_cli.provider.authenticate
    method.side_effect = error
    with pytest.raises(SystemExit) as result:
        invoke(monkeypatch, "cleanup", "--source", "mail", *(["--apply"] if apply else []))
    assert result.value.code == 1
    output = capsys.readouterr().out
    assert (
        "interrupted by user" in output
        if isinstance(error, KeyboardInterrupt)
        else "Cleanup authentication failed" in output
    )
    assert "sensitive-auth-response" not in output
    cleanup_cli.provider.authorize_cleanup.assert_not_called()
    cleanup_cli.runner.assert_not_called()


@pytest.mark.parametrize("error", [RuntimeError("Verification unavailable"), KeyboardInterrupt()])
def test_unhandled_cleanup_failure_preserves_prior_reports(cleanup_cli, monkeypatch, capsys, error):
    def run(*args, report, **kwargs):
        report({"email_id": "first", "status": "held", "reason": "Thread is Active", "checked_at": None})
        raise error

    cleanup_cli.runner.side_effect = run
    with pytest.raises(SystemExit) as result:
        invoke(monkeypatch, "cleanup", "--source", "mail")
    assert result.value.code == 1
    output = capsys.readouterr().out
    assert "held: first: Thread is Active" in output
    assert (
        "interrupted by user" in output
        if isinstance(error, KeyboardInterrupt)
        else "Verification unavailable" in output
    )


def test_cleanup_help_describes_preview_and_explicit_apply(cleanup_cli, monkeypatch, capsys):
    with pytest.raises(SystemExit) as error:
        invoke(monkeypatch, "cleanup", "--help")
    assert error.value.code == 0
    output = capsys.readouterr().out
    assert "Preview is the default" in output
    assert "--source" in output
    assert "--apply" in output
    assert "authorize-cleanup" in output
    cleanup_cli.keychain.assert_not_called()


def test_download_keeps_readonly_authentication(cleanup_cli):
    case = cleanup_cli
    archive = SimpleNamespace(
        archive_dir=case.root,
        keychain=case.keychain.return_value,
        auto_expire_trash=Mock(return_value=0),
        db=SimpleNamespace(get_email_count=Mock(return_value=0)),
        backup=Mock(return_value={"success_count": 0, "error_count": 0, "interrupted": False}),
        refresh_threads=Mock(),
    )

    assert cli.cmd_download(archive, case.config, source_name="mail")

    case.provider.authenticate.assert_called_once_with()
    case.provider.authenticate_cleanup.assert_not_called()
    case.provider.authorize_cleanup.assert_not_called()
    assert archive.backup.call_args.args == (case.provider,)


def test_authorize_cleanup_needs_no_archive_and_only_requests_consent(cleanup_cli, monkeypatch, tmp_path, capsys):
    case = cleanup_cli
    missing = tmp_path / "uncreated-archive"
    case.config.update(archive_root=str(missing), db_dir=str(tmp_path / "uncreated-index"))
    before = set(tmp_path.rglob("*"))

    invoke(monkeypatch, "authorize-cleanup", "--source", "mail")

    case.factory.assert_called_once_with(
        account=case.source["account"], keychain=case.keychain.return_value, source_name="mail"
    )
    case.provider.authorize_cleanup.assert_called_once_with()
    case.provider.authenticate.assert_not_called()
    case.provider.authenticate_cleanup.assert_not_called()
    case.archive_factory.assert_not_called()
    case.runner.assert_not_called()
    assert set(tmp_path.rglob("*")) == before
    assert "Cleanup authorization saved for source 'mail'" in capsys.readouterr().out


def test_authorize_cleanup_rejects_imap_before_credentials(cleanup_cli, monkeypatch, capsys):
    case = cleanup_cli
    case.source.update(type="imap", host="imap.example.test")
    with pytest.raises(SystemExit) as error:
        invoke(monkeypatch, "authorize-cleanup", "--source", "mail")
    assert error.value.code == 1
    output = capsys.readouterr().out
    assert "requires a configured Gmail API source" in output
    assert "allow_cleanup: true" in output
    case.keychain.assert_not_called()
    case.factory.assert_not_called()


@pytest.mark.parametrize("command", ["cleanup", "authorize-cleanup"])
@pytest.mark.parametrize("field", ["account", "auth"])
def test_invalid_cleanup_configuration_never_accesses_credentials(cleanup_cli, monkeypatch, capsys, command, field):
    del cleanup_cli.source[field]
    with pytest.raises(SystemExit) as error:
        invoke(monkeypatch, command, "--source", "mail", *(["--apply"] if command == "cleanup" else []))
    assert error.value.code == 1
    assert "Configuration errors" in capsys.readouterr().out
    cleanup_cli.keychain.assert_not_called()
    cleanup_cli.factory.assert_not_called()


@pytest.mark.parametrize("reason", ["Cleanup authorization is missing", "Cleanup authorization is invalid"])
def test_apply_authorization_hold_never_opens_browser_or_runs_cleanup(cleanup_cli, monkeypatch, capsys, reason):
    guidance = reason + ". Run ownmail authorize-cleanup --source mail to authorize cleanup."
    cleanup_cli.provider.authenticate_cleanup.side_effect = LiveLookupError(guidance)
    with pytest.raises(SystemExit) as error:
        invoke(monkeypatch, "cleanup", "--source", "mail", "--apply")
    assert error.value.code == 1
    assert guidance in capsys.readouterr().out
    cleanup_cli.provider.authenticate.assert_not_called()
    cleanup_cli.provider.authorize_cleanup.assert_not_called()
    cleanup_cli.runner.assert_not_called()


@pytest.mark.parametrize(
    "error, expected",
    [
        (LiveLookupError("Cleanup account could not be verified; retry authorization."), "retry authorization"),
        (RuntimeError("sensitive-consent-response"), "Cleanup authorization failed"),
        (KeyboardInterrupt(), "interrupted by user"),
    ],
)
def test_cleanup_authorization_errors_are_safe_and_actionable(cleanup_cli, monkeypatch, capsys, error, expected):
    cleanup_cli.provider.authorize_cleanup.side_effect = error
    with pytest.raises(SystemExit) as result:
        invoke(monkeypatch, "authorize-cleanup", "--source", "mail", "--verbose")
    assert result.value.code == 1
    output = capsys.readouterr().out
    assert expected in output
    assert "sensitive-consent-response" not in output
    assert "authorization saved" not in output
    cleanup_cli.runner.assert_not_called()


def test_authorize_cleanup_help_explains_scope_and_separate_access(cleanup_cli, monkeypatch, capsys):
    with pytest.raises(SystemExit) as error:
        invoke(monkeypatch, "authorize-cleanup", "--help")
    assert error.value.code == 0
    output = " ".join(capsys.readouterr().out.split())
    assert "gmail.modify" in output
    assert "mailbox changes and sending" in output
    assert "stored separately from read-only download access" in output
    cleanup_cli.keychain.assert_not_called()


def test_prepare_cleanup_confirms_with_the_read_only_login(cleanup_cli, monkeypatch, capsys):
    from ownmail.archive import EmailArchive
    from tests.test_cleanup_prepare import Gmail, save_legacy

    case = cleanup_cli
    archive, server = EmailArchive(case.root), Gmail(3)
    email_ids = [save_legacy(archive, server, number)[0] for number in server.messages]
    server.messages["1"] = None
    server.authenticate = Mock()
    server.authenticate_cleanup = Mock(side_effect=AssertionError("Preparing must use read-only access"))
    case.factory.return_value = server
    case.source.update(include_labels=False)

    invoke(monkeypatch, "prepare-cleanup", "--source", "mail")

    assert case.factory.call_args.kwargs["include_labels"] is True  # Or a missing label goes unseen
    server.authenticate.assert_called_once_with()
    case.archive_factory.assert_not_called()
    case.runner.assert_not_called()
    output = capsys.readouterr().out
    assert f"held: {email_ids[1]}: Server copy is absent" in output
    assert "Confirmed now: 2" in output
    assert "Held: 1" in output
    assert "again" not in output

    server.messages["1"] = LiveLookupError("Gmail live lookup failed")
    with pytest.raises(SystemExit) as error:
        invoke(monkeypatch, "prepare-cleanup", "--source", "mail")
    assert error.value.code == 1
    output = capsys.readouterr().out
    assert "Already confirmed: 2" in output
    assert "Errors: 1" in output
    assert "Run prepare-cleanup again" in output
