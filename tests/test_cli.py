"""Tests for CLI module."""

import json
import os
import stat
import subprocess
import sys
from unittest.mock import MagicMock, patch

import pytest

from ownmail.cli import (
    cmd_search,
    cmd_sources_list,
    cmd_stats,
)
from ownmail.database import ArchiveDatabase
from ownmail.live import LiveMessage, LiveSnapshot
from ownmail.providers.base import EmailProvider


def _eid(provider_id, account=""):
    return ArchiveDatabase.make_email_id(account, provider_id)


def _configure_live_download(provider, source_name, ids=(), state="eligible"):
    provider.source_name = source_name
    provider.list_live_messages.return_value = LiveSnapshot(
        source_name,
        provider.account,
        [LiveMessage(message_id, identity_token=message_id, state=state) for message_id in ids],
        complete=True,
    )

    def read(message_id):
        raw, labels = provider.download_message(message_id)
        return LiveMessage(message_id, labels=tuple(labels or ()), identity_token=message_id, state=state, raw=raw)

    provider.read_live_message.side_effect = read
    provider.live_batch_size = 1
    provider.read_live_messages.side_effect = lambda ids: EmailProvider.read_live_messages(provider, ids)


class TestCmdSearch:
    """Tests for search command."""

    def test_search_no_results(self, temp_dir, capsys):
        """Test search with no results."""
        from ownmail.archive import EmailArchive

        archive = EmailArchive(temp_dir, {})
        cmd_search(archive, "nonexistent_query_xyz123")
        captured = capsys.readouterr()
        assert "No results found" in captured.out

    def test_search_with_results(self, temp_dir, capsys):
        """Test search with results."""
        from ownmail.archive import EmailArchive

        archive = EmailArchive(temp_dir, {})

        # Add an indexed email
        archive.db.mark_downloaded(_eid("test123"), "test123", "test.eml", email_date="2024-01-15T00:00:00")
        archive.db.index_email(
            email_id=_eid("test123"),
            subject="Test Invoice",
            sender="billing@example.com",
            recipients="user@test.com",
            date_str="2024-01-15",
            body="This is a test invoice for services.",
            attachments="",
        )

        cmd_search(archive, "invoice")
        captured = capsys.readouterr()
        assert "Found" in captured.out
        assert "invoice" in captured.out.lower()
        assert "Active" not in captured.out

    def test_search_shows_a_message_without_a_date(self, temp_dir, capsys):
        from ownmail.archive import EmailArchive

        archive = EmailArchive(temp_dir, {})
        archive.db.mark_downloaded(_eid("undated"), "undated", "undated.eml")
        archive.db.index_email(_eid("undated"), "Invoice", "a@example.com", "", "", "body", "")
        cmd_search(archive, "invoice")
        assert "  (no date)\n  From: a@example.com\n" in capsys.readouterr().out

    @pytest.mark.parametrize(
        "archived, complete, checked_at",
        [(False, True, "2026-09-14T12:00:00+00:00"), (True, False, "2026-09-13T12:00:00+00:00"), (False, False, None)],
    )
    def test_search_prints_active_ownership_and_freshness(self, capsys, archived, complete, checked_at):
        from ownmail.archive import EmailArchive

        archive = MagicMock(spec=EmailArchive)
        archive.config = {}
        archive.search.return_value = [("message", "message.eml", "Subject", "sender@example.test", "", "Body", 0)]
        archive.db = MagicMock()
        archive.db.has_outdated_index.return_value = False
        archive.active_infos.return_value = {
            "message": {"archived": archived, "complete": complete, "checked_at": checked_at}
        }
        cmd_search(archive, "Body")

        output = capsys.readouterr().out
        state = "Archived; Active server copy" if archived else "Active (server-owned)"
        assert f"{state}; last checked: {checked_at or 'unknown'}" in output
        assert ("refresh incomplete, server state unconfirmed" in output) is not complete

    def test_search_reports_a_malformed_query(self, temp_dir, capsys):
        """A parse error came back as zero rows, printed as 'No results found'."""
        from ownmail.archive import EmailArchive

        archive = EmailArchive(temp_dir, {})
        cmd_search(archive, 'subject:"unclosed')
        captured = capsys.readouterr()
        assert "Invalid search: Unclosed quote" in captured.out
        assert "No results found" not in captured.out

        cmd_search(archive, "in:sent")
        assert "Invalid search: ownmail does not support 'in:sent'. Use 'role:sent'." in capsys.readouterr().out


class TestCmdStats:
    """Tests for stats command."""

    def test_stats_empty_archive(self, temp_dir, capsys):
        """Test stats on empty archive."""
        from ownmail.archive import EmailArchive

        config = {}
        archive = EmailArchive(temp_dir, config)
        cmd_stats(archive, config)
        captured = capsys.readouterr()
        assert "Statistics" in captured.out
        assert str(temp_dir) in captured.out

    def test_stats_with_sources(self, temp_dir, capsys):
        """Test stats with configured sources."""
        from ownmail.archive import EmailArchive

        config = {"sources": [{"name": "gmail_personal", "account": "test@gmail.com"}]}
        archive = EmailArchive(temp_dir, config)
        archive.db.mark_downloaded(_eid("msg1", "test@gmail.com"), "msg1", "test.eml", account="test@gmail.com")

        cmd_stats(archive, config)
        captured = capsys.readouterr()
        assert "gmail_personal" in captured.out
        assert "test@gmail.com" in captured.out


class TestCmdSourcesList:
    """Tests for sources list command."""

    def test_list_empty_sources(self, capsys):
        """Test listing when no sources configured."""
        config = {}
        cmd_sources_list(config)
        captured = capsys.readouterr()
        assert "No sources configured" in captured.out

    def test_list_configured_sources(self, capsys):
        """Test listing configured sources."""
        config = {
            "sources": [
                {"name": "gmail_personal", "type": "gmail_api", "account": "alice@gmail.com"},
                {"name": "work_imap", "type": "imap", "account": "alice@company.com"},
            ]
        }
        cmd_sources_list(config)
        captured = capsys.readouterr()
        assert "Configured sources" in captured.out
        assert "gmail_personal" in captured.out
        assert "gmail_api" in captured.out
        assert "alice@gmail.com" in captured.out
        assert "work_imap" in captured.out
        assert "imap" in captured.out


class TestMainEntryPoint:
    """Tests for main() entry point."""

    def test_main_no_command_shows_help(self, capsys):
        """Test that running without command shows help."""
        from ownmail.cli import main

        with pytest.raises(SystemExit) as exc_info:
            with patch.object(sys, "argv", ["ownmail"]):
                main()
        assert exc_info.value.code == 1

    def test_main_version_flag(self, capsys):
        """Test --version flag."""
        from ownmail.cli import main

        with pytest.raises(SystemExit) as exc_info:
            with patch.object(sys, "argv", ["ownmail", "--version"]):
                main()
        assert exc_info.value.code == 0
        captured = capsys.readouterr()
        assert "ownmail" in captured.out

    def test_main_stats_command(self, temp_dir, capsys, monkeypatch):
        """Test stats command via main."""
        from ownmail.cli import main

        # Create a minimal config
        config_path = temp_dir / "config.yaml"
        config_path.write_text(f"archive_root: {temp_dir}\n")
        monkeypatch.chdir(temp_dir)

        with patch.object(sys, "argv", ["ownmail", "stats"]):
            main()

        captured = capsys.readouterr()
        assert "Statistics" in captured.out

    def test_main_sources_list_command(self, temp_dir, capsys, monkeypatch):
        """Test sources list command via main."""
        from ownmail.cli import main

        config_path = temp_dir / "config.yaml"
        config_path.write_text(f"""
archive_root: {temp_dir}
sources:
  - name: test_source
    type: gmail_api
    account: test@test.com
    auth:
      secret_ref: keychain:test
""")
        monkeypatch.chdir(temp_dir)

        with patch.object(sys, "argv", ["ownmail", "sources", "list"]):
            main()

        captured = capsys.readouterr()
        assert "test_source" in captured.out

    def test_main_search_command(self, temp_dir, capsys, monkeypatch):
        """Test search command via main."""
        from ownmail.cli import main

        config_path = temp_dir / "config.yaml"
        config_path.write_text(f"archive_root: {temp_dir}\n")
        monkeypatch.chdir(temp_dir)

        with patch.object(sys, "argv", ["ownmail", "search", "test query"]):
            main()

        captured = capsys.readouterr()
        assert "Searching for" in captured.out

    def test_main_rebuild_command(self, temp_dir, capsys, monkeypatch):
        """Test rebuild command via main."""
        from ownmail.cli import main

        config_path = temp_dir / "config.yaml"
        config_path.write_text(f"archive_root: {temp_dir}\n")
        monkeypatch.chdir(temp_dir)

        with patch.object(sys, "argv", ["ownmail", "rebuild"]):
            main()

        captured = capsys.readouterr()
        assert "Rebuild" in captured.out

    def test_main_verify_command(self, temp_dir, capsys, monkeypatch):
        """Test verify command via main."""
        from ownmail.cli import main

        config_path = temp_dir / "config.yaml"
        config_path.write_text(f"archive_root: {temp_dir}\n")
        monkeypatch.chdir(temp_dir)

        with patch.object(sys, "argv", ["ownmail", "verify"]):
            main()

        captured = capsys.readouterr()
        assert "Verify" in captured.out


class TestCmdDownload:
    """Tests for download command."""

    def test_download_no_sources_exits(self, temp_dir, capsys, monkeypatch):
        """Test download exits when no sources configured."""
        from ownmail.archive import EmailArchive
        from ownmail.cli import cmd_download

        archive = EmailArchive(temp_dir, {})
        config = {}

        with pytest.raises(SystemExit):
            cmd_download(archive, config)

        captured = capsys.readouterr()
        assert "No sources configured" in captured.out

    def test_download_source_not_found(self, temp_dir, capsys):
        """Test download with nonexistent source name."""
        from ownmail.archive import EmailArchive
        from ownmail.cli import cmd_download

        config = {"sources": [{"name": "existing", "type": "gmail_api", "account": "test@test.com"}]}
        archive = EmailArchive(temp_dir, config)

        with pytest.raises(SystemExit):
            cmd_download(archive, config, source_name="nonexistent")

        captured = capsys.readouterr()
        assert "not found" in captured.out

    def test_download_unknown_source_type(self, temp_dir, capsys):
        """Test download with unknown source type."""
        from ownmail.archive import EmailArchive
        from ownmail.cli import cmd_download

        config = {"sources": [{"name": "test", "type": "unknown_type", "account": "test@test.com"}]}
        archive = EmailArchive(temp_dir, config)

        cmd_download(archive, config)

        captured = capsys.readouterr()
        assert "Unknown source type" in captured.out

    def test_download_imap(self, temp_dir, capsys):
        """Test download with IMAP source."""
        from ownmail.archive import EmailArchive
        from ownmail.cli import cmd_download

        config = {
            "sources": [
                {
                    "name": "test",
                    "type": "imap",
                    "active_downloads": True,
                    "account": "test@test.com",
                    "host": "imap.test.com",
                    "auth": {"secret_ref": "keychain:test"},
                }
            ]
        }
        archive = EmailArchive(temp_dir, config)

        with patch("ownmail.providers.imap.ImapProvider") as mock_provider_cls:
            mock_provider = MagicMock()
            mock_provider.account = "test@gmail.com"
            mock_provider.name = "imap"
            _configure_live_download(mock_provider, "test")
            mock_provider_cls.return_value = mock_provider

            cmd_download(archive, config)

        captured = capsys.readouterr()
        assert "Download" in captured.out or "Connected" in captured.out or "up to date" in captured.out.lower()


class TestCmdSetup:
    """Tests for setup command."""

    def test_setup_oauth_first_time_prompts_for_paste(self, temp_dir, capsys, monkeypatch):
        """Test OAuth setup prompts for credentials when none exist."""
        from unittest.mock import MagicMock

        from ownmail.cli import cmd_setup
        from ownmail.keychain import KeychainStorage

        mock_keychain = MagicMock(spec=KeychainStorage)
        mock_keychain.has_client_credentials.return_value = False

        config = {}

        # Simulate user input - empty path (paste mode), then credentials, then email/source
        inputs = iter(
            [
                "",  # press Enter to paste credentials
                '{"installed": {"client_id": "test"}}',  # credentials
                "",  # end of paste
                "",
                "test@gmail.com",  # email (now first)
                "test_source",  # source name
            ]
        )
        monkeypatch.setattr("builtins.input", lambda _: next(inputs))

        # Mock the OAuth flow
        with patch("ownmail.cli.GmailProvider") as mock_provider:
            mock_instance = MagicMock()
            mock_provider.return_value = mock_instance
            mock_keychain.load_gmail_token.return_value = None

            # Will fail because we're not fully mocking everything
            try:
                cmd_setup(mock_keychain, config, None, method="oauth")
            except (StopIteration, Exception):
                pass  # Expected due to mock limitations

        captured = capsys.readouterr()
        assert "Setup" in captured.out

    def test_setup_imap_method(self, temp_dir, capsys, monkeypatch):
        """Test IMAP setup flow."""
        from unittest.mock import MagicMock

        from ownmail.cli import cmd_setup

        mock_keychain = MagicMock()
        config = {}

        inputs = iter(
            [
                "user@gmail.com",  # email address
                "test-app-password",  # app password (via getpass)
                "my_source",  # source name
                "",  # archive root (accept default)
            ]
        )

        monkeypatch.setattr("builtins.input", lambda _: next(inputs))
        monkeypatch.chdir(temp_dir)

        with patch("getpass.getpass", return_value="test-app-password"):
            with patch("ownmail.providers.imap.Connection") as mock_imap:
                mock_conn = MagicMock()
                mock_imap.return_value = mock_conn

                cmd_setup(mock_keychain, config, None, method="imap")

        captured = capsys.readouterr()
        assert "Setup complete" in captured.out
        mock_keychain.save_imap_password.assert_called_once()

    def test_setup_imap_reports_the_server_s_own_excluded_names(self, temp_dir, capsys, monkeypatch):
        """Setup shows which of this server's folders the filter skips.

        Reported, not written into the config: naming them in
        exclude_folders would teach that removing them re-admits the role,
        which is exactly what the fixed exclusion prevents.
        """
        from unittest.mock import MagicMock

        from ownmail.cli import cmd_setup

        inputs = iter(["user@company.com", "imap.company.com", "my_source", ""])
        monkeypatch.setattr("builtins.input", lambda _: next(inputs))
        monkeypatch.chdir(temp_dir)

        with patch("getpass.getpass", return_value="pw"):
            with patch("ownmail.providers.imap.Connection") as mock_imap:
                mock_conn = MagicMock()
                mock_conn.list.return_value = (
                    "OK",
                    [
                        b'(\\HasNoChildren) "/" "INBOX"',
                        b'(\\HasNoChildren \\Trash) "/" "Papierkorb"',
                        b'(\\HasNoChildren \\Junk) "/" "Unerw\xc3\xbcnscht"',
                    ],
                )
                mock_imap.return_value = mock_conn
                cmd_setup(MagicMock(), {}, None, method="imap")

        reported = capsys.readouterr().out
        assert "Skipped by default: INBOX, Papierkorb, Unerwünscht" in reported
        written = (temp_dir / "config.yaml").read_text()
        assert "\n    exclude_folders:" not in written
        assert "\n    exclude_roles:" not in written

    def test_setup_imap_omits_block_when_nothing_found(self, temp_dir, capsys, monkeypatch):
        from unittest.mock import MagicMock

        from ownmail.cli import cmd_setup

        inputs = iter(["user@company.com", "imap.company.com", "my_source", ""])
        monkeypatch.setattr("builtins.input", lambda _: next(inputs))
        monkeypatch.chdir(temp_dir)

        with patch("getpass.getpass", return_value="pw"):
            with patch("ownmail.providers.imap.Connection") as mock_imap:
                mock_conn = MagicMock()
                mock_conn.list.return_value = ("OK", [b'(\\HasNoChildren) "/" "INBOX"'])
                mock_imap.return_value = mock_conn
                cmd_setup(MagicMock(), {}, None, method="imap")

        written = (temp_dir / "config.yaml").read_text()
        assert "exclude_folders" not in written
        # The filter itself is still described, since it applies regardless
        assert "exclude_roles" in written
        assert (temp_dir / "config.yaml").exists()

    def test_setup_creates_config_with_comments(self, temp_dir, capsys, monkeypatch):
        """Test that setup creates a config.yaml with commented options when none exists."""
        from unittest.mock import MagicMock

        from ownmail.cli import cmd_setup

        mock_keychain = MagicMock()
        config = {}

        inputs = iter(
            [
                "user@example.com",  # email address
                "imap.example.com",  # IMAP host (non-Gmail)
                "my_source",  # source name
                "",  # archive root (accept default)
            ]
        )

        monkeypatch.setattr("builtins.input", lambda _: next(inputs))
        monkeypatch.chdir(temp_dir)

        with patch("getpass.getpass", return_value="secret"):
            with patch("ownmail.providers.imap.Connection") as mock_imap:
                mock_imap.return_value = MagicMock()
                cmd_setup(mock_keychain, config, None, method="imap")

        config_file = temp_dir / "config.yaml"
        assert config_file.exists()
        if os.name != "nt":
            assert stat.S_IMODE(config_file.stat().st_mode) == 0o600
        content = config_file.read_text()
        # Source is present
        assert "my_source" in content
        assert "imap.example.com" in content
        assert "user@example.com" in content
        # archive_root is set to absolute path
        assert "archive_root:" in content
        assert str((temp_dir / "archive").resolve()) in content
        # Commented options are present
        assert "# db_dir:" in content
        assert "# web:" in content
        assert "port:" in content
        assert "block_images:" in content

    def test_setup_appends_source_to_existing_config(self, temp_dir, capsys, monkeypatch):
        """Test that setup appends a new source to an existing config.yaml."""
        from unittest.mock import MagicMock

        from ownmail.cli import cmd_setup

        mock_keychain = MagicMock()

        config_path = temp_dir / "config.yaml"
        config_path.write_text(
            "archive_root: /tmp/mail\n\nsources:\n  - name: existing\n    type: imap\n    host: imap.old.com\n    account: old@example.com\n    auth:\n      secret_ref: keychain:imap-password/old@example.com\n"
        )
        config_path.chmod(0o600)

        config = {
            "archive_root": "/tmp/mail",
            "sources": [
                {
                    "name": "existing",
                    "type": "imap",
                    "host": "imap.old.com",
                    "account": "old@example.com",
                    "auth": {"secret_ref": "keychain:imap-password/old@example.com"},
                }
            ],
        }

        inputs = iter(
            [
                "new@example.com",
                "imap.new.com",
                "new_source",
            ]
        )

        monkeypatch.setattr("builtins.input", lambda _: next(inputs))

        with patch("getpass.getpass", return_value="secret"):
            with patch("ownmail.providers.imap.Connection") as mock_imap:
                mock_imap.return_value = MagicMock()
                cmd_setup(mock_keychain, config, config_path, method="imap")

        content = config_path.read_text()
        assert "new_source" in content
        assert "existing" in content  # Original source still there
        if os.name != "nt":
            assert stat.S_IMODE(config_path.stat().st_mode) == 0o600

    def test_setup_skips_existing_source(self, temp_dir, capsys, monkeypatch):
        """Test that setup skips config update when source already exists."""
        from unittest.mock import MagicMock

        from ownmail.cli import cmd_setup

        mock_keychain = MagicMock()

        config = {
            "sources": [
                {
                    "name": "my_source",
                    "type": "imap",
                    "host": "imap.gmail.com",
                    "account": "user@gmail.com",
                    "auth": {"secret_ref": "keychain:imap-password/user@gmail.com"},
                }
            ],
        }

        inputs = iter(
            [
                "user@gmail.com",
                "my_source",
            ]
        )

        monkeypatch.setattr("builtins.input", lambda _: next(inputs))

        with patch("getpass.getpass", return_value="secret"):
            with patch("ownmail.providers.imap.Connection") as mock_imap:
                mock_imap.return_value = MagicMock()
                cmd_setup(mock_keychain, config, None, method="imap")

        captured = capsys.readouterr()
        assert "already exists" in captured.out

    def test_setup_imap_empty_email_exits(self, temp_dir, capsys, monkeypatch):
        """Test that setup exits when email address is empty."""
        from unittest.mock import MagicMock

        from ownmail.cli import cmd_setup

        mock_keychain = MagicMock()
        monkeypatch.setattr("builtins.input", lambda _: "")

        with pytest.raises(SystemExit):
            cmd_setup(mock_keychain, {}, None, method="imap")

    def test_setup_imap_empty_password_exits(self, temp_dir, capsys, monkeypatch):
        """Test that setup exits when password is empty."""
        from unittest.mock import MagicMock

        from ownmail.cli import cmd_setup

        mock_keychain = MagicMock()
        monkeypatch.setattr("builtins.input", lambda _: "user@gmail.com")

        with patch("getpass.getpass", return_value=""):
            with pytest.raises(SystemExit):
                cmd_setup(mock_keychain, {}, None, method="imap")

    def test_setup_imap_connection_failure_exits(self, temp_dir, capsys, monkeypatch):
        """Test that setup exits on IMAP auth failure."""
        import imaplib
        from unittest.mock import MagicMock

        from ownmail.cli import cmd_setup

        mock_keychain = MagicMock()
        monkeypatch.setattr("builtins.input", lambda _: "user@gmail.com")

        with patch("getpass.getpass", return_value="bad-password"):
            with patch("ownmail.providers.imap.Connection") as mock_imap:
                mock_conn = MagicMock()
                mock_conn.login.side_effect = imaplib.IMAP4.error("AUTHENTICATIONFAILED")
                mock_imap.return_value = mock_conn
                with pytest.raises(SystemExit):
                    cmd_setup(mock_keychain, {}, None, method="imap")

        captured = capsys.readouterr()
        assert "Failed" in captured.out

    def test_setup_imap_non_gmail_host(self, temp_dir, capsys, monkeypatch):
        """Test IMAP setup for non-Gmail server."""
        from unittest.mock import MagicMock

        from ownmail.cli import cmd_setup

        mock_keychain = MagicMock()
        config = {}

        inputs = iter(
            [
                "user@company.com",  # email
                "imap.company.com",  # hostname
                "my_source",  # source name
                "",  # archive root default
            ]
        )
        monkeypatch.setattr("builtins.input", lambda _: next(inputs))
        monkeypatch.chdir(temp_dir)

        with patch("getpass.getpass", return_value="password123"):
            with patch("ownmail.providers.imap.Connection") as mock_imap:
                mock_imap.return_value = MagicMock()
                cmd_setup(mock_keychain, config, None, method="imap")

        captured = capsys.readouterr()
        assert "Setup complete" in captured.out
        # Should have saved password
        mock_keychain.save_imap_password.assert_called_once()

    def test_setup_imap_non_gmail_empty_host_exits(self, temp_dir, capsys, monkeypatch):
        """Test that setup exits when non-Gmail host is empty."""
        from unittest.mock import MagicMock

        from ownmail.cli import cmd_setup

        mock_keychain = MagicMock()
        inputs = iter(
            [
                "user@company.com",  # email (not gmail)
                "",  # empty hostname
            ]
        )
        monkeypatch.setattr("builtins.input", lambda _: next(inputs))

        with pytest.raises(SystemExit):
            cmd_setup(mock_keychain, {}, None, method="imap")

    def test_setup_imap_generic_connection_error(self, temp_dir, capsys, monkeypatch):
        """Test setup handles generic connection errors."""
        from unittest.mock import MagicMock

        from ownmail.cli import cmd_setup

        mock_keychain = MagicMock()
        monkeypatch.setattr("builtins.input", lambda _: "user@gmail.com")

        with patch("getpass.getpass", return_value="password"):
            with patch("ownmail.providers.imap.Connection") as mock_imap:
                mock_imap.side_effect = OSError("Connection refused")
                with pytest.raises(SystemExit):
                    cmd_setup(mock_keychain, {}, None, method="imap")

    def test_setup_method_prompt_chooses_imap(self, temp_dir, capsys, monkeypatch):
        """Test method selection prompt defaults to IMAP."""
        from unittest.mock import MagicMock

        from ownmail.cli import cmd_setup

        mock_keychain = MagicMock()

        inputs = iter(
            [
                "1",  # choose IMAP
                "user@gmail.com",  # email
                "my_source",  # source name
                "",  # archive root default
            ]
        )
        monkeypatch.setattr("builtins.input", lambda _: next(inputs))
        monkeypatch.chdir(temp_dir)

        with patch("getpass.getpass", return_value="password"):
            with patch("ownmail.providers.imap.Connection") as mock_imap:
                mock_imap.return_value = MagicMock()
                cmd_setup(mock_keychain, {}, None)

        captured = capsys.readouterr()
        assert "Setup complete" in captured.out

    def test_setup_method_prompt_chooses_oauth(self, temp_dir, capsys, monkeypatch):
        """Test method selection prompt choosing OAuth."""
        from unittest.mock import MagicMock

        from ownmail.cli import cmd_setup

        mock_keychain = MagicMock()
        mock_keychain.has_client_credentials.return_value = False

        inputs = iter(
            [
                "2",  # choose OAuth
                "",  # press Enter to paste credentials
                '{"installed": {"client_id": "test"}}',  # paste credentials
                "",  # end of paste
                "",
                "test@gmail.com",  # email
                "test_source",  # source name
            ]
        )
        monkeypatch.setattr("builtins.input", lambda _: next(inputs))

        with patch("ownmail.cli.GmailProvider") as mock_provider:
            mock_keychain.load_gmail_token.return_value = None
            mock_instance = MagicMock()
            mock_provider.return_value = mock_instance

            try:
                cmd_setup(mock_keychain, {}, None)
            except (StopIteration, Exception):
                pass

        captured = capsys.readouterr()
        assert "OAuth" in captured.out

    def test_setup_credentials_file(self, temp_dir, capsys, monkeypatch):
        """Test setup with credentials file via interactive prompt."""
        from unittest.mock import MagicMock

        from ownmail.cli import cmd_setup

        mock_keychain = MagicMock()
        mock_keychain.has_client_credentials.return_value = False

        creds_file = temp_dir / "client_secret.json"
        creds_file.write_text('{"installed": {"client_id": "test"}}')

        inputs = iter(
            [
                str(creds_file),  # path to credentials file
                "test@gmail.com",
                "test_source",
                "",
            ]
        )
        monkeypatch.setattr("builtins.input", lambda _: next(inputs))
        monkeypatch.chdir(temp_dir)

        with patch("ownmail.cli.GmailProvider") as mock_provider:
            mock_keychain.load_gmail_token.return_value = None
            mock_instance = MagicMock()
            mock_provider.return_value = mock_instance

            try:
                cmd_setup(mock_keychain, {}, None, method="oauth")
            except (StopIteration, Exception):
                pass

        mock_keychain.save_client_credentials.assert_called_once()

    def test_setup_credentials_file_not_found(self, temp_dir, capsys, monkeypatch):
        """Test setup exits when credentials file doesn't exist."""
        from unittest.mock import MagicMock

        from ownmail.cli import cmd_setup

        mock_keychain = MagicMock()
        mock_keychain.has_client_credentials.return_value = False

        # Provide a nonexistent file path interactively
        monkeypatch.setattr("builtins.input", lambda _: "/nonexistent/file.json")

        with pytest.raises(SystemExit):
            cmd_setup(mock_keychain, {}, None, method="oauth")

    def test_setup_oauth_empty_email_exits(self, temp_dir, capsys, monkeypatch):
        """Test OAuth setup exits when email is empty."""
        from unittest.mock import MagicMock

        from ownmail.cli import cmd_setup

        mock_keychain = MagicMock()
        mock_keychain.has_client_credentials.return_value = True

        monkeypatch.setattr("builtins.input", lambda _: "")

        with pytest.raises(SystemExit):
            cmd_setup(mock_keychain, {}, None, method="oauth")

    def test_setup_oauth_existing_token(self, temp_dir, capsys, monkeypatch):
        """Test OAuth setup when token already exists."""
        from unittest.mock import MagicMock

        from ownmail.cli import cmd_setup

        mock_keychain = MagicMock()
        mock_keychain.has_client_credentials.return_value = True
        mock_keychain.load_gmail_token.return_value = MagicMock()  # Token exists

        inputs = iter(
            [
                "test@gmail.com",
                "test_source",
                "",
            ]
        )
        monkeypatch.setattr("builtins.input", lambda _: next(inputs))
        monkeypatch.chdir(temp_dir)

        cmd_setup(mock_keychain, {}, None, method="oauth")

        captured = capsys.readouterr()
        assert "already exists" in captured.out

    def test_setup_oauth_empty_credentials_paste(self, temp_dir, capsys, monkeypatch):
        """Test OAuth setup exits when no credentials are pasted."""
        from unittest.mock import MagicMock

        from ownmail.cli import cmd_setup

        mock_keychain = MagicMock()
        mock_keychain.has_client_credentials.return_value = False

        # Simulate immediate EOF
        monkeypatch.setattr("builtins.input", MagicMock(side_effect=EOFError))

        with pytest.raises(SystemExit):
            cmd_setup(mock_keychain, {}, None, method="oauth")

    def test_update_config_with_custom_archive_path(self, temp_dir, capsys, monkeypatch):
        """Test config creation with custom archive path."""
        from unittest.mock import MagicMock

        from ownmail.cli import cmd_setup

        mock_keychain = MagicMock()

        custom_path = str(temp_dir / "my_archive")
        inputs = iter(
            [
                "user@gmail.com",
                "my_source",
                custom_path,
            ]
        )
        monkeypatch.setattr("builtins.input", lambda _: next(inputs))
        monkeypatch.chdir(temp_dir)

        with patch("getpass.getpass", return_value="password"):
            with patch("ownmail.providers.imap.Connection") as mock_imap:
                mock_imap.return_value = MagicMock()
                cmd_setup(mock_keychain, {}, None, method="imap")

        config_content = (temp_dir / "config.yaml").read_text()
        assert custom_path in config_content


class TestSetupWeb:
    """Tests for the setup step that provisions the web interface's sanitizer dependencies."""

    @pytest.fixture
    def sanitizer_dir(self, temp_dir, monkeypatch):
        """A sanitizer directory whose installed dompurify is outside its package.json range."""
        path = temp_dir / "sanitizer"
        self._install(path, "3.3.1")
        (path / "package.json").write_text(json.dumps({"dependencies": {"dompurify": "^3.4.16"}}))
        (path / "package-lock.json").write_text("{}")
        monkeypatch.setattr("ownmail.sanitizer._SANITIZER_DIR", str(path))
        monkeypatch.chdir(temp_dir)
        return path

    @staticmethod
    def _install(path, version):
        package = path / "node_modules" / "dompurify"
        package.mkdir(parents=True, exist_ok=True)
        (package / "package.json").write_text(json.dumps({"name": "dompurify", "version": version}))

    @staticmethod
    def _main(*args):
        from ownmail.cli import main

        with patch.object(sys, "argv", ["ownmail", "setup", *args]):
            main()

    @staticmethod
    def _worker():
        worker = MagicMock()
        worker.stdout.readline.return_value = '{"ready": true}\n'
        worker.stderr.readline.return_value = ""
        return worker

    def test_web_only_installs_under_the_install_lock_and_checks_the_worker(self, sanitizer_dir, capsys):
        """setup --web runs npm (mocked) under the install lock, then starts and stops the worker."""
        from ownmail.download_lock import LockHeld, ProcessLock

        def npm(args, **kwargs):
            with pytest.raises(LockHeld):
                with ProcessLock(sanitizer_dir / ".install.lock"):
                    pass
            self._install(sanitizer_dir / ".install", "3.4.16")
            return subprocess.CompletedProcess(args, 0, "", "")

        worker = self._worker()
        with (
            patch("ownmail.sanitizer.shutil.which", side_effect=lambda name: f"/usr/bin/{name}"),
            patch("ownmail.sanitizer.subprocess.run", side_effect=npm) as run,
            patch("ownmail.sanitizer.subprocess.Popen", return_value=worker) as popen,
            patch("ownmail.cli.KeychainStorage") as keychain,
            patch("ownmail.cli.cmd_setup") as credentials,
            patch("ownmail.cli.load_config") as config,
        ):
            self._main("--web")
        run.assert_called_once()
        assert run.call_args.args[0][:4] == ["/usr/bin/npm", "ci", "--ignore-scripts", "--omit=dev"]
        assert run.call_args.kwargs["cwd"] == str(sanitizer_dir / ".install")
        assert not (sanitizer_dir / ".install").exists()
        popen.assert_called_once()
        worker.terminate.assert_called_once()
        keychain.assert_not_called()
        credentials.assert_not_called()
        config.assert_not_called()
        out = capsys.readouterr().out
        assert "Updating HTML sanitizer dependencies (dompurify) from npm" in out
        assert "✓ HTML sanitizer ready for ownmail serve" in out

    def test_failed_install_exits_nonzero_with_repair_guidance(self, sanitizer_dir, capsys):
        """An npm failure (mocked) exits 1, names the setup step again and never starts the worker."""
        failed = subprocess.CompletedProcess([], 1, "", "npm error code ENOTFOUND\n")
        with (
            patch("ownmail.sanitizer.shutil.which", side_effect=lambda name: f"/usr/bin/{name}"),
            patch("ownmail.sanitizer.subprocess.run", return_value=failed) as run,
            patch("ownmail.sanitizer.subprocess.Popen") as popen,
            patch("ownmail.sanitizer.logger.warning"),
            pytest.raises(SystemExit) as exc_info,
        ):
            self._main("--web")
        assert exc_info.value.code == 1
        run.assert_called_once()
        popen.assert_not_called()
        out = capsys.readouterr().out
        assert "❌ The HTML sanitizer is not ready, so ownmail serve may refuse to start." in out
        assert "could not be installed: npm ci failed with ENOTFOUND." in out
        assert "Check the internet connection, then run ownmail setup --web again, or install them with:" in out

    def test_web_only_setup_handles_interruption(self, capsys):
        with (
            patch("ownmail.cli.cmd_setup_web", side_effect=KeyboardInterrupt),
            pytest.raises(SystemExit) as error,
        ):
            self._main("--web")

        assert error.value.code == 1
        assert "Operation interrupted by user." in capsys.readouterr().out

    def test_setup_provisions_the_web_interface_after_credentials(self, temp_dir, monkeypatch):
        """Plain setup runs credential setup, then the web step."""
        monkeypatch.chdir(temp_dir)
        steps = MagicMock()
        steps.web.return_value = True
        with (
            patch("ownmail.cli.KeychainStorage") as keychain,
            patch("ownmail.cli.cmd_setup", steps.credentials),
            patch("ownmail.cli.cmd_setup_web", steps.web),
        ):
            self._main("--method", "imap")
        assert [call[0] for call in steps.mock_calls] == ["credentials", "web"]
        assert steps.credentials.call_args.args[0] is keychain.return_value
        assert steps.credentials.call_args.kwargs == {"method": "imap"}

    def test_setup_exits_nonzero_when_the_web_step_fails(self, temp_dir, monkeypatch):
        """Credential setup that succeeds still reports an unprovisioned web interface as a failure."""
        monkeypatch.chdir(temp_dir)
        with (
            patch("ownmail.cli.KeychainStorage"),
            patch("ownmail.cli.cmd_setup") as credentials,
            patch("ownmail.cli.cmd_setup_web", return_value=False),
            pytest.raises(SystemExit) as exc_info,
        ):
            self._main()
        assert exc_info.value.code == 1
        credentials.assert_called_once()

    def test_web_and_method_are_exclusive(self, capsys):
        """--web skips credential setup, so it cannot be combined with --method."""
        with patch("ownmail.cli.cmd_setup_web") as web, pytest.raises(SystemExit) as exc_info:
            self._main("--web", "--method", "imap")
        assert exc_info.value.code == 2
        web.assert_not_called()
        assert "not allowed with argument" in capsys.readouterr().err


class TestMainEdgeCases:
    """Edge case tests for main entry point."""

    def test_main_with_archive_root_override(self, temp_dir, capsys, monkeypatch):
        """Test --archive-root overrides config."""
        from ownmail.cli import main

        config_path = temp_dir / "config.yaml"
        config_path.write_text("archive_root: /ignored/path\n")
        monkeypatch.chdir(temp_dir)

        custom_dir = temp_dir / "custom"
        custom_dir.mkdir()

        with patch.object(sys, "argv", ["ownmail", "--archive-root", str(custom_dir), "stats"]):
            main()

        captured = capsys.readouterr()
        assert str(custom_dir) in captured.out

    def test_main_sync_check_command(self, temp_dir, capsys, monkeypatch):
        """Test sync-check command via main."""
        from ownmail.cli import main

        config_path = temp_dir / "config.yaml"
        config_path.write_text(f"archive_root: {temp_dir}\n")
        monkeypatch.chdir(temp_dir)

        with patch.object(sys, "argv", ["ownmail", "sync-check"]):
            main()

        captured = capsys.readouterr()
        # Should fail gracefully without sources
        assert "No sources" in captured.out or "Sync Check" in captured.out

    def test_main_update_labels_command(self, temp_dir, capsys, monkeypatch):
        """Test update-labels command via main."""
        from ownmail.cli import main

        config_path = temp_dir / "config.yaml"
        config_path.write_text(f"archive_root: {temp_dir}\n")
        monkeypatch.chdir(temp_dir)

        with patch.object(sys, "argv", ["ownmail", "update-labels"]):
            main()

        captured = capsys.readouterr()
        # Should fail gracefully without sources
        assert "No sources" in captured.out or "Update Labels" in captured.out

    def test_main_relabel_command(self, temp_dir, capsys, monkeypatch):
        """relabel reaches the command with its strategy and dry-run default."""
        from ownmail.cli import main

        (temp_dir / "config.yaml").write_text(f"archive_root: {temp_dir}\n")
        monkeypatch.chdir(temp_dir)

        with patch("ownmail.commands.cmd_relabel") as mock_relabel:
            with patch.object(sys, "argv", ["ownmail", "relabel", "--source", "fastmail"]):
                main()
            assert mock_relabel.call_args[0][1:] == ("fastmail", "union", False)

            with patch.object(
                sys, "argv", ["ownmail", "relabel", "--source", "fastmail", "--strategy", "server", "--apply"]
            ):
                main()
            assert mock_relabel.call_args[0][1:] == ("fastmail", "server", True)

    def test_main_reconcile_command(self, temp_dir, capsys, monkeypatch):
        """reconcile reaches the command, reporting unless --apply is given."""
        from ownmail.cli import main

        (temp_dir / "config.yaml").write_text(f"archive_root: {temp_dir}\n")
        monkeypatch.chdir(temp_dir)

        with patch("ownmail.commands.cmd_reconcile") as mock_reconcile:
            with patch.object(sys, "argv", ["ownmail", "reconcile"]):
                main()
            assert mock_reconcile.call_args[0][1] is False

            with patch.object(sys, "argv", ["ownmail", "reconcile", "--apply"]):
                main()
            assert mock_reconcile.call_args[0][1] is True

    def test_main_relabel_source_is_optional(self, temp_dir, monkeypatch):
        """Bare relabel sweeps every IMAP source rather than refusing to run."""
        from ownmail.cli import main

        (temp_dir / "config.yaml").write_text(f"archive_root: {temp_dir}\n")
        monkeypatch.chdir(temp_dir)

        with patch("ownmail.commands.cmd_relabel") as mock_relabel:
            with patch.object(sys, "argv", ["ownmail", "relabel"]):
                main()
            assert mock_relabel.call_args[0][1:] == (None, "union", False)

    def test_main_verify_command_2(self, temp_dir, capsys, monkeypatch):
        """Test verify command via main."""
        from ownmail.cli import main

        config_path = temp_dir / "config.yaml"
        config_path.write_text(f"archive_root: {temp_dir}\n")
        monkeypatch.chdir(temp_dir)

        with patch.object(sys, "argv", ["ownmail", "verify"]):
            main()

        captured = capsys.readouterr()
        assert "Verify" in captured.out

    def test_main_verify_fix_command(self, temp_dir, capsys, monkeypatch):
        """Test verify --fix command via main."""
        from ownmail.cli import main

        config_path = temp_dir / "config.yaml"
        config_path.write_text(f"archive_root: {temp_dir}\n")
        monkeypatch.chdir(temp_dir)

        with patch.object(sys, "argv", ["ownmail", "verify", "--fix"]):
            main()

        captured = capsys.readouterr()
        assert "Verify" in captured.out

    def test_main_search_with_limit(self, temp_dir, capsys, monkeypatch):
        """Test search with --limit option."""
        from ownmail.cli import main

        config_path = temp_dir / "config.yaml"
        config_path.write_text(f"archive_root: {temp_dir}\n")
        monkeypatch.chdir(temp_dir)

        with patch.object(sys, "argv", ["ownmail", "search", "test", "--limit", "5"]):
            main()

        captured = capsys.readouterr()
        assert "Searching" in captured.out

    def test_main_rebuild_force(self, temp_dir, capsys, monkeypatch):
        """Test rebuild --force command."""
        from ownmail.cli import main

        config_path = temp_dir / "config.yaml"
        config_path.write_text(f"archive_root: {temp_dir}\n")
        monkeypatch.chdir(temp_dir)

        with patch.object(sys, "argv", ["ownmail", "rebuild", "--force"]):
            main()

        captured = capsys.readouterr()
        assert "(force)" in captured.out

    def test_main_rebuild_threads_only(self, temp_dir, capsys, monkeypatch):
        """Test rebuild --threads-only runs the thread input backfill."""
        from ownmail.cli import main

        config_path = temp_dir / "config.yaml"
        config_path.write_text(f"archive_root: {temp_dir}\n")
        monkeypatch.chdir(temp_dir)

        with patch.object(sys, "argv", ["ownmail", "rebuild", "--threads-only"]):
            main()

        captured = capsys.readouterr()
        assert "Backfill Thread Inputs" in captured.out

    def test_main_rebuild_pattern(self, temp_dir, capsys, monkeypatch):
        """Test rebuild --pattern command."""
        from ownmail.cli import main

        config_path = temp_dir / "config.yaml"
        config_path.write_text(f"archive_root: {temp_dir}\n")
        monkeypatch.chdir(temp_dir)

        with patch.object(sys, "argv", ["ownmail", "rebuild", "--pattern", "2024/*"]):
            main()

        captured = capsys.readouterr()
        assert "matching '2024/*'" in captured.out

    @pytest.mark.parametrize(
        "args, verbose",
        [
            (["verify"], False),
            (["--verbose", "verify"], True),
            (["-v", "verify"], True),
            (["verify", "--verbose"], True),
            (["verify", "-v"], True),
            (["-v", "--verbose", "verify"], True),
            (["verify", "-v", "--verbose"], True),
            (["--verbose", "verify", "-v"], True),
        ],
    )
    def test_main_verify_verbose(self, args, verbose):
        """Preserve either verbose spelling and position when dispatching."""
        from ownmail.cli import main

        with (
            patch.object(sys, "argv", ["ownmail", "--config", "/synthetic-task12/config.yaml", *args]),
            patch("ownmail.cli.load_config", return_value={}),
            patch("ownmail.cli.validate_config", return_value=[]),
            patch("ownmail.cli.get_archive_root", return_value="synthetic-archive"),
            patch("ownmail.cli.EmailArchive") as archive,
            patch("ownmail.cli.KeychainStorage") as keychain,
            patch("ownmail.commands.cmd_verify") as verify,
        ):
            main()

        archive.assert_called_once_with("synthetic-archive", {})
        verify.assert_called_once_with(archive.return_value, False, verbose)
        keychain.assert_not_called()

    def test_main_refuses_duplicate_source_names(self, temp_dir, capsys, monkeypatch):
        """Test that CLI exits with error on duplicate source names."""
        from ownmail.cli import main

        config_path = temp_dir / "config.yaml"
        config_path.write_text(
            f"archive_root: {temp_dir}\n"
            "sources:\n"
            "  - name: personal\n"
            "    type: gmail_api\n"
            "    account: a@test.com\n"
            "    auth:\n"
            "      secret_ref: keychain:tok-a\n"
            "  - name: personal\n"
            "    type: gmail_api\n"
            "    account: b@test.com\n"
            "    auth:\n"
            "      secret_ref: keychain:tok-b\n"
        )
        monkeypatch.chdir(temp_dir)

        with patch.object(sys, "argv", ["ownmail", "download"]):
            with pytest.raises(SystemExit) as exc_info:
                main()
            assert exc_info.value.code == 1

        captured = capsys.readouterr()
        assert "Duplicate source name" in captured.out

    def test_setup_skips_validation(self, temp_dir, capsys, monkeypatch):
        """Test that setup command skips config validation (config may not exist yet)."""
        from ownmail.cli import main

        config_path = temp_dir / "config.yaml"
        config_path.write_text(
            f"archive_root: {temp_dir}\n"
            "sources:\n"
            "  - name: dup\n"
            "    type: gmail_api\n"
            "    account: a@test.com\n"
            "    auth:\n"
            "      secret_ref: keychain:tok\n"
            "  - name: dup\n"
            "    type: gmail_api\n"
            "    account: b@test.com\n"
            "    auth:\n"
            "      secret_ref: keychain:tok\n"
        )
        monkeypatch.chdir(temp_dir)

        # setup should not fail on duplicate names — it needs to run
        # to let the user fix the config
        with patch.object(sys, "argv", ["ownmail", "setup"]):
            with (
                patch("ownmail.cli.KeychainStorage"),  # A test machine can have no keychain
                patch("ownmail.cli.cmd_setup") as mock_setup,
                patch("ownmail.cli.cmd_setup_web") as mock_web,
            ):
                main()
                mock_setup.assert_called_once()
                mock_web.assert_called_once_with()


class TestDownloadCommand:
    """Tests for download command with mocked provider."""

    def test_download_with_gmail_source(self, temp_dir, capsys, monkeypatch):
        """Test download command with Gmail source configured."""
        from ownmail.cli import main

        config_path = temp_dir / "config.yaml"
        config_path.write_text(f"""
archive_root: {temp_dir}
sources:
  - name: test_gmail
    type: gmail_api
    active_downloads: true
    account: test@gmail.com
    auth:
      secret_ref: keychain:test_token
    include_labels: true
""")
        monkeypatch.chdir(temp_dir)

        # Mock the GmailProvider
        with patch("ownmail.cli.GmailProvider") as mock_provider_class:
            mock_provider = MagicMock()
            mock_provider.account = "test@gmail.com"
            _configure_live_download(mock_provider, "test_gmail")
            mock_provider_class.return_value = mock_provider

            with patch.object(sys, "argv", ["ownmail", "download"]):
                main()

        captured = capsys.readouterr()
        assert "up to date" in captured.out.lower() or "Download" in captured.out

    def test_download_source_specified(self, temp_dir, capsys, monkeypatch):
        """Test download with source specified via --source."""
        from ownmail.cli import main

        config_path = temp_dir / "config.yaml"
        config_path.write_text(f"""
archive_root: {temp_dir}
sources:
  - name: test_gmail
    type: gmail_api
    active_downloads: true
    account: test@gmail.com
    auth:
      secret_ref: keychain:test_token
""")
        monkeypatch.chdir(temp_dir)

        # Mock the GmailProvider
        with patch("ownmail.cli.GmailProvider") as mock_provider_class:
            mock_provider = MagicMock()
            mock_provider.account = "test@gmail.com"
            _configure_live_download(mock_provider, "test_gmail")
            mock_provider_class.return_value = mock_provider

            with patch.object(sys, "argv", ["ownmail", "download", "--source", "test_gmail"]):
                main()

        captured = capsys.readouterr()
        assert "up to date" in captured.out.lower() or "Download" in captured.out

    def test_download_missing_auth(self, temp_dir, capsys, monkeypatch):
        """Test download with missing auth config."""
        from ownmail.cli import main

        config_path = temp_dir / "config.yaml"
        config_path.write_text(f"""
archive_root: {temp_dir}
sources:
  - name: test_gmail
    type: gmail_api
    account: test@gmail.com
""")
        monkeypatch.chdir(temp_dir)

        with patch.object(sys, "argv", ["ownmail", "download"]):
            with pytest.raises(SystemExit) as exc_info:
                main()
            assert exc_info.value.code == 1

        captured = capsys.readouterr()
        # Should report missing auth
        assert "missing" in captured.out.lower() or "auth" in captured.out.lower()

    def test_download_with_new_emails(self, temp_dir, capsys, monkeypatch):
        """Test download fetches new emails."""
        from ownmail.cli import main

        config_path = temp_dir / "config.yaml"
        config_path.write_text(f"""
archive_root: {temp_dir}
sources:
  - name: test_gmail
    type: gmail_api
    active_downloads: true
    account: test@gmail.com
    auth:
      secret_ref: keychain:test_token
""")
        monkeypatch.chdir(temp_dir)

        # Mock the GmailProvider
        with patch("ownmail.cli.GmailProvider") as mock_provider_class:
            mock_provider = MagicMock()
            mock_provider.account = "test@gmail.com"
            mock_provider.download_message.return_value = (
                b"From: test@example.com\nDate: Mon, 15 Jan 2024 10:00:00 +0000\n\nBody",
                ["INBOX"],
            )
            _configure_live_download(mock_provider, "test_gmail", ["msg1", "msg2"], state="active")
            mock_provider_class.return_value = mock_provider

            with patch.object(sys, "argv", ["ownmail", "download"]):
                main()

        assert [call.args[0] for call in mock_provider.read_live_message.call_args_list] == ["msg1", "msg2"]

        captured = capsys.readouterr()
        assert "Downloaded" in captured.out or "Download" in captured.out

    def test_download_with_errors(self, temp_dir, capsys, monkeypatch):
        """Test download handles errors."""
        from ownmail.cli import main

        config_path = temp_dir / "config.yaml"
        config_path.write_text(f"""
archive_root: {temp_dir}
sources:
  - name: test_gmail
    type: gmail_api
    active_downloads: true
    account: test@gmail.com
    auth:
      secret_ref: keychain:test_token
""")
        monkeypatch.chdir(temp_dir)

        # Mock the GmailProvider with download failures
        with patch("ownmail.cli.GmailProvider") as mock_provider_class:
            mock_provider = MagicMock()
            mock_provider.account = "test@gmail.com"
            mock_provider.download_message.return_value = (None, None)  # Download fails
            _configure_live_download(mock_provider, "test_gmail", ["msg1"])
            mock_provider_class.return_value = mock_provider

            with patch.object(sys, "argv", ["ownmail", "download"]):
                with pytest.raises(SystemExit) as exc_info:
                    main()
                assert exc_info.value.code == 1

        mock_provider.read_live_message.assert_called_once_with("msg1")

        captured = capsys.readouterr()
        assert "Error" in captured.out or "Download" in captured.out

    def test_download_invalid_secret_ref(self, temp_dir, capsys, monkeypatch):
        """Test download with invalid secret_ref format."""
        from ownmail.cli import main

        config_path = temp_dir / "config.yaml"
        config_path.write_text(f"""
archive_root: {temp_dir}
sources:
  - name: test_gmail
    type: gmail_api
    account: test@gmail.com
    auth:
      secret_ref: invalid_format
""")
        monkeypatch.chdir(temp_dir)

        with patch.object(sys, "argv", ["ownmail", "download"]):
            with pytest.raises(SystemExit) as exc_info:
                main()
            assert exc_info.value.code == 1

        captured = capsys.readouterr()
        # Should report error about secret_ref format
        assert (
            "error" in captured.out.lower() or "invalid" in captured.out.lower() or "keychain:" in captured.out.lower()
        )


class TestCmdTrash:
    """Tests for the trash CLI command."""

    def _archive(self):
        archive = MagicMock()
        archive.db = MagicMock()
        return archive

    def test_empty_permanently_deletes(self, capsys):
        """--empty should permanently delete everything in trash."""
        from ownmail.cli import cmd_trash

        archive = self._archive()
        archive.empty_trash.return_value = 7

        cmd_trash(archive, empty=True)

        archive.empty_trash.assert_called_once_with(expired_only=False)
        assert "Permanently deleted 7 email(s)" in capsys.readouterr().out

    def test_expire_removes_old_entries(self, capsys):
        """--expire should drop entries older than the retention window."""
        from ownmail.cli import cmd_trash

        archive = self._archive()
        archive.auto_expire_trash.return_value = 3

        cmd_trash(archive, expire=True)

        archive.auto_expire_trash.assert_called_once_with(days=30)
        assert "Expired 3 email(s) from trash" in capsys.readouterr().out

    def test_empty_trash_reports_nothing(self, capsys):
        """An empty trash should say so and list nothing."""
        from ownmail.cli import cmd_trash

        archive = self._archive()
        archive.db.get_trashed_emails.return_value = []
        archive.db.get_trash_count.return_value = 0

        cmd_trash(archive)

        assert "Trash is empty" in capsys.readouterr().out

    def test_lists_trashed_emails(self, temp_dir, capsys):
        """Trashed emails should be listed with date, sender and subject."""
        import sqlite3

        from ownmail.cli import cmd_trash

        archive = self._archive()
        archive.db = ArchiveDatabase(temp_dir)
        email_id = _eid("trash-listing")
        archive.db.mark_downloaded(email_id, "trash-listing", "original.eml")
        archive.db.index_email(
            email_id,
            "Hello there",
            "someone@example.com",
            "reader@example.com",
            "2024-01-15",
            "Body snippet",
            "report.pdf",
        )
        with sqlite3.connect(archive.db.db_path) as conn:
            conn.execute(
                "UPDATE emails SET trashed_at = ?, original_filename = filename, filename = ? WHERE email_id = ?",
                ("2025-03-04T05:06:07", "trash/message.eml", email_id),
            )
        rows = archive.db.get_trashed_emails()
        assert len(rows) == 1
        assert len(rows[0]) == 9

        cmd_trash(archive)

        out = capsys.readouterr().out
        assert "Trash (1 email(s))" in out
        assert "2025-03-04" in out
        assert "2024-01-15" not in out
        assert "someone@example.com" in out
        assert "Hello there" in out
        archive.empty_trash.assert_not_called()
        archive.auto_expire_trash.assert_not_called()

    def test_missing_subject_and_sender_get_placeholders(self, capsys):
        """Rows with no subject/sender should render placeholders."""
        from ownmail.cli import cmd_trash

        archive = self._archive()
        archive.db.get_trashed_emails.return_value = [
            ("id1", "f1.eml", None, None, "2024-01-15", "Body snippet", "2025-03-04T05:06:07", "o1.eml", 0),
        ]
        archive.db.get_trash_count.return_value = 1

        cmd_trash(archive)

        out = capsys.readouterr().out
        assert "(No subject)" in out
        assert "(Unknown)" in out

    def test_truncation_notice_beyond_page(self, capsys):
        """More than 50 trashed emails should show a '... and N more' notice."""
        from ownmail.cli import cmd_trash

        archive = self._archive()
        archive.db.get_trashed_emails.return_value = [
            (
                f"id{i}",
                f"f{i}.eml",
                "Subj",
                "a@example.com",
                "2024-01-15",
                "Body snippet",
                "2025-03-04T05:06:07",
                f"o{i}.eml",
                0,
            )
            for i in range(50)
        ]
        archive.db.get_trash_count.return_value = 63

        cmd_trash(archive)

        out = capsys.readouterr().out
        assert "... and 13 more" in out
        assert out.count("2025-03-04") == 50
        archive.db.get_trashed_emails.assert_called_once_with(limit=50)


class TestMainServeCommand:
    """Tests for the `serve` dispatch in main()."""

    def _write_config(self, temp_dir, body):
        config = temp_dir / "config.yaml"
        config.write_text(body)
        return config

    @pytest.mark.parametrize("verbose", [False, True])
    @pytest.mark.parametrize("refusal", ["sanitizer", "debug-host"])
    def test_serve_refusal_exits_nonzero(self, temp_dir, monkeypatch, capsys, verbose, refusal):
        """The actual server guards must propagate failure through the CLI."""
        from ownmail.cli import main

        self._write_config(temp_dir, "archive_root: .\n")
        monkeypatch.chdir(temp_dir)
        argv = ["ownmail", "serve"]
        if verbose:
            argv.append("--verbose")
        if refusal == "debug-host":
            argv.extend(["--debug", "--host", "0.0.0.0"])
        sanitizer = MagicMock(available=refusal != "sanitizer", error="Synthetic startup failure")
        with (
            patch.object(sys, "argv", argv),
            patch("ownmail.cli.EmailArchive") as mock_archive,
            patch("ownmail.sanitizer.HtmlSanitizer", return_value=sanitizer),
            patch("ownmail.web.create_app") as mock_create,
            patch("flask.Flask.run") as mock_run,
            patch("threading.Timer") as mock_timer,
            pytest.raises(SystemExit) as exc_info,
        ):
            main()
        assert exc_info.value.code == 1
        mock_create.assert_not_called()
        mock_archive.return_value.auto_expire_trash.assert_not_called()
        mock_run.assert_not_called()
        mock_timer.assert_not_called()
        out = capsys.readouterr().out
        expected_error = "Refusing to serve" if refusal == "sanitizer" else "remote code execution"
        assert expected_error in out
        assert "Running at" not in out

    def test_serve_with_unmet_sanitizer_dependencies_never_runs_npm(self, temp_dir, monkeypatch, capsys):
        """serve refuses out-of-range dependencies, naming setup, without running npm (mocked) or the worker."""
        from ownmail.cli import main

        sanitizer_dir = temp_dir / "sanitizer"
        package = sanitizer_dir / "node_modules" / "dompurify"
        package.mkdir(parents=True)
        (package / "package.json").write_text(json.dumps({"name": "dompurify", "version": "3.3.1"}))
        (sanitizer_dir / "package.json").write_text(json.dumps({"dependencies": {"dompurify": "^3.4.16"}}))
        self._write_config(temp_dir, "archive_root: .\n")
        monkeypatch.chdir(temp_dir)
        with (
            patch.object(sys, "argv", ["ownmail", "serve", "--no-browser"]),
            patch("ownmail.cli.EmailArchive") as mock_archive,
            patch("ownmail.sanitizer._SANITIZER_DIR", str(sanitizer_dir)),
            patch("ownmail.sanitizer.shutil.which", side_effect=lambda name: f"/usr/bin/{name}"),
            patch("ownmail.sanitizer.subprocess.run") as npm,
            patch("ownmail.sanitizer.subprocess.Popen") as worker,
            patch("flask.Flask.run") as mock_run,
            pytest.raises(SystemExit) as exc_info,
        ):
            main()
        assert exc_info.value.code == 1
        npm.assert_not_called()
        worker.assert_not_called()
        mock_run.assert_not_called()
        mock_archive.return_value.auto_expire_trash.assert_not_called()
        assert not (sanitizer_dir / ".install.lock").exists()
        assert json.loads((package / "package.json").read_text())["version"] == "3.3.1"
        out = capsys.readouterr().out
        assert (
            "   The sanitizer dependencies (dompurify) are missing or outside the package.json ranges.\n"
            "   Run ownmail setup --web to install them, then restart ownmail serve.\n"
        ) in out
        assert "Refusing to serve without sanitization." in out
        assert "Running at" not in out

    def test_serve_passes_web_config_through(self, temp_dir, monkeypatch):
        """Values from config.yaml [web] should reach run_server."""
        from ownmail.cli import main

        self._write_config(
            temp_dir,
            "archive_root: .\n"
            "web:\n"
            "  page_size: 33\n"
            "  block_images: false\n"
            "  trusted_senders:\n"
            "    - a@example.com\n"
            "  date_format: '%Y-%m-%d'\n"
            "  detail_date_format: '%Y-%m-%d %H:%M'\n"
            "  auto_scale: false\n"
            "  conversations: false\n"
            "  brand_name: MyMail\n"
            "  timezone: Asia/Seoul\n"
            "  allowed_hosts:\n"
            "    - mail.example\n"
            "  allowed_origins:\n"
            "    - https://mail.example\n",
        )
        monkeypatch.chdir(temp_dir)

        with patch("ownmail.web.run_server") as mock_run:
            with patch.object(sys, "argv", ["ownmail", "serve"]):
                main()

        args, kwargs = mock_run.call_args
        assert args[1] == "127.0.0.1"  # host
        assert args[2] == 8080  # port
        assert args[6] == 33  # page_size
        assert args[7] == ["a@example.com"]  # trusted_senders
        assert args[9] == "%Y-%m-%d"  # date_format
        assert args[10] is False  # auto_scale
        assert args[11] == "MyMail"  # brand_name
        assert args[12] == "Asia/Seoul"  # display_timezone
        assert args[13] == "%Y-%m-%d %H:%M"  # detail_date_format
        assert kwargs["open_browser"] is True
        assert kwargs["allowed_hosts"] == ["mail.example"]
        assert kwargs["allowed_origins"] == ["https://mail.example"]
        assert kwargs["conversations"] is False

    @pytest.mark.parametrize("section", ["", "web:\n"], ids=["no section", "empty section"])
    def test_serve_defaults_without_web_config(self, temp_dir, monkeypatch, section):
        """With no [web] settings, run_server should get the documented defaults."""
        from ownmail.cli import main

        self._write_config(temp_dir, "archive_root: .\n" + section)
        monkeypatch.chdir(temp_dir)

        with patch("ownmail.web.run_server") as mock_run:
            with patch.object(sys, "argv", ["ownmail", "serve"]):
                main()

        args, kwargs = mock_run.call_args
        assert args[5] is True  # block_images defaults on
        assert args[6] == 20  # page_size
        assert args[7] == []  # trusted_senders
        assert args[10] is True  # auto_scale
        assert args[11] == "ownmail"  # brand_name
        assert kwargs["reload"] is False
        assert kwargs["conversations"] is True
        assert kwargs["allowed_hosts"] is None  # run_server applies the loopback default
        assert kwargs["allowed_origins"] is None  # only each request's own origin

    def test_serve_reload_without_debug(self, temp_dir, monkeypatch):
        from ownmail.cli import main

        self._write_config(temp_dir, "archive_root: .\n")
        monkeypatch.chdir(temp_dir)

        with patch("ownmail.web.run_server") as mock_run:
            with patch.object(sys, "argv", ["ownmail", "serve", "--reload"]):
                main()

        assert mock_run.call_args.kwargs["reload"] is True
        assert mock_run.call_args.args[3] is False  # debug

    def test_serve_cli_flags_override(self, temp_dir, monkeypatch):
        """--host/--port/--allowed-host/--allowed-origin/--no-browser should be honoured."""
        from ownmail.cli import main

        config = "archive_root: .\nweb:\n  allowed_hosts: [mail.example]\n  allowed_origins: [https://mail.example]\n"
        self._write_config(temp_dir, config)
        monkeypatch.chdir(temp_dir)

        argv = ["ownmail", "serve", "--host", "0.0.0.0", "--port", "9000", "--no-browser"]
        argv += ["--allowed-host", "192.0.2.10", "--allowed-host", "[2001:db8::1]:9000"]
        argv += ["--allowed-origin", "https://192.0.2.10"]
        with patch("ownmail.web.run_server") as mock_run:
            with patch.object(sys, "argv", argv):
                main()

        args, kwargs = mock_run.call_args
        assert args[1] == "0.0.0.0"
        assert args[2] == 9000
        assert kwargs["open_browser"] is False
        assert kwargs["allowed_hosts"] == ["192.0.2.10", "[2001:db8::1]:9000"]
        assert kwargs["allowed_origins"] == ["https://192.0.2.10"]

    def test_serve_archive_dir_overrides_root(self, temp_dir, monkeypatch):
        """serve --archive-dir should serve that directory instead of the root."""
        from ownmail.cli import main

        self._write_config(temp_dir, "archive_root: .\n")
        other = temp_dir / "other-archive"
        other.mkdir()
        monkeypatch.chdir(temp_dir)

        with patch("ownmail.web.run_server") as mock_run:
            with patch.object(sys, "argv", ["ownmail", "serve", "--archive-dir", str(other)]):
                main()

        served = mock_run.call_args.args[0]
        assert served.archive_dir == other


class TestMainErrorHandling:
    """Tests for main()'s top-level error handling."""

    def _config(self, temp_dir):
        (temp_dir / "config.yaml").write_text("archive_root: .\n")

    def test_keyboard_interrupt_exits_1(self, temp_dir, capsys, monkeypatch):
        """Ctrl-C should exit cleanly with status 1."""
        from ownmail.cli import main

        self._config(temp_dir)
        monkeypatch.chdir(temp_dir)

        with patch("ownmail.cli.cmd_search", side_effect=KeyboardInterrupt):
            with patch.object(sys, "argv", ["ownmail", "search", "x"]):
                with pytest.raises(SystemExit) as exc:
                    main()

        assert exc.value.code == 1
        assert "interrupted by user" in capsys.readouterr().out

    def test_unexpected_error_is_reported_and_exits_1(self, temp_dir, capsys, monkeypatch):
        """An unexpected error should print a message and exit 1."""
        from ownmail.cli import main

        self._config(temp_dir)
        monkeypatch.chdir(temp_dir)

        with patch("ownmail.cli.cmd_search", side_effect=RuntimeError("kaboom")):
            with patch.object(sys, "argv", ["ownmail", "search", "x"]):
                with pytest.raises(SystemExit) as exc:
                    main()

        assert exc.value.code == 1
        assert "Error: kaboom" in capsys.readouterr().out

    @pytest.mark.parametrize(
        "args, target, exit_code",
        [
            (["verify"], "ownmail.commands.cmd_verify", 1),
            (["--verbose", "verify"], "ownmail.commands.cmd_verify", None),
            (["-v", "verify"], "ownmail.commands.cmd_verify", None),
            (["verify", "--verbose"], "ownmail.commands.cmd_verify", None),
            (["verify", "-v"], "ownmail.commands.cmd_verify", None),
            (["--verbose", "sources", "list"], "ownmail.cli.cmd_sources_list", None),
            (["sources", "--verbose", "list"], "ownmail.cli.cmd_sources_list", None),
            (["sources", "list", "--verbose"], "ownmail.cli.cmd_sources_list", 2),
            (["sources", "list", "-v"], "ownmail.cli.cmd_sources_list", 2),
        ],
    )
    def test_verbose_reraises_for_traceback(self, args, target, exit_code, capsys):
        """Verbose preserves tracebacks without adding new flag positions."""
        from ownmail.cli import main

        error = RuntimeError("kaboom")
        with (
            patch.object(sys, "argv", ["ownmail", "--config", "/synthetic-task12/config.yaml", *args]),
            patch("ownmail.cli.load_config", return_value={}) as load_config,
            patch("ownmail.cli.validate_config", return_value=[]),
            patch("ownmail.cli.get_archive_root", return_value="synthetic-archive"),
            patch("ownmail.cli.EmailArchive"),
            patch("ownmail.cli.KeychainStorage") as keychain,
            patch(target, side_effect=error) as command,
        ):
            if exit_code is None:
                with pytest.raises(RuntimeError, match="kaboom") as exc:
                    main()
                assert exc.value is error
            else:
                with pytest.raises(SystemExit) as exc:
                    main()
                assert exc.value.code == exit_code

        output = capsys.readouterr()
        if exit_code == 2:
            load_config.assert_not_called()
            command.assert_not_called()
            assert "unrecognized arguments" in output.err
        else:
            load_config.assert_called_once()
            command.assert_called_once()
            assert "Error: kaboom" in output.out
        keychain.assert_not_called()


class TestCmdDownloadSources:
    """Tests for cmd_download's per-source-type handling."""

    def _archive(self, temp_dir):
        from ownmail.archive import EmailArchive

        return EmailArchive(temp_dir, {})

    def _result(self, success=2, errors=0, interrupted=False):
        return {"success_count": success, "error_count": errors, "interrupted": interrupted, "failed_ids": []}

    def _gmail_config(self, **overrides):
        source = {
            "name": "personal",
            "type": "gmail_api",
            "account": "alice@gmail.com",
            "auth": {"secret_ref": "keychain:oauth-token/alice@gmail.com"},
        }
        source.update(overrides)
        return {"sources": [source]}

    def _imap_config(self, **overrides):
        source = {
            "name": "work",
            "type": "imap",
            "account": "alice@example.com",
            "host": "imap.example.com",
            "auth": {"secret_ref": "keychain:imap-password/alice@example.com"},
        }
        source.update(overrides)
        return {"sources": [source]}

    @pytest.mark.parametrize("success", [0, 2])
    def test_gmail_source_downloads(self, temp_dir, capsys, success):
        """A gmail_api source should authenticate and back up."""
        from ownmail.cli import cmd_download

        archive = self._archive(temp_dir)
        provider = MagicMock()
        with patch("ownmail.cli.GmailProvider", return_value=provider):
            with patch.object(archive, "backup", return_value=self._result(success=success)) as mock_backup:
                assert cmd_download(archive, self._gmail_config()) is True

        provider.authenticate.assert_called_once()
        mock_backup.assert_called_once()
        per_source, overall = capsys.readouterr().out.split("Overall Download Summary")
        assert "Download Complete!" in per_source
        assert f"Downloaded: {success} emails" in per_source
        assert f"Downloaded: {success} emails" in overall
        assert "Errors: 0" in overall
        assert "Total archived: 0 emails" in overall
        assert "resume" not in overall

    @pytest.mark.parametrize("source_type", ["gmail_api", "imap"])
    def test_duplicate_only_download_keeps_account_total(self, temp_dir, capsys, source_type):
        """Successful duplicate reads do not increase the stored account total."""
        import hashlib

        from ownmail.cli import cmd_download

        archive = self._archive(temp_dir)
        config = self._gmail_config() if source_type == "gmail_api" else self._imap_config()
        source = config["sources"][0]
        raw = b"From: sender@example.com\nSubject: Duplicate\n\nSynthetic message.\n"
        existing = temp_dir / "existing.eml"
        existing.write_bytes(raw)
        archive.db.mark_downloaded(
            _eid("old", source["account"]),
            "old",
            existing.name,
            content_hash=hashlib.sha256(raw).hexdigest(),
            account=source["account"],
        )
        provider = MagicMock(account=source["account"], source_name=source["name"])
        provider.name = "gmail" if source_type == "gmail_api" else "imap"
        provider.get_new_message_ids.return_value = (["new-id"], None)
        provider.get_current_sync_state.return_value = None
        provider.download_message.return_value = (raw, [])
        target = "ownmail.cli.GmailProvider" if source_type == "gmail_api" else "ownmail.providers.imap.ImapProvider"
        with patch(target, return_value=provider), patch.object(archive, "auto_expire_trash", return_value=0):
            assert cmd_download(archive, config) is True

        provider.authenticate.assert_called_once()
        provider.download_message.assert_called_once_with("new-id")
        if source_type == "imap":
            provider.close.assert_called_once()
        assert archive.db.get_email_count(source["account"]) == 1
        assert list(temp_dir.rglob("*.eml")) == [existing]
        assert existing.read_bytes() == raw
        per_source, overall = capsys.readouterr().out.split("Overall Download Summary")
        assert "Previously downloaded: 1 emails" in per_source
        assert "skipped (already downloaded)" in per_source
        for summary in (per_source, overall):
            assert "Downloaded: 1 emails" in summary
            assert "Total archived: 1 emails" in summary

    @pytest.mark.parametrize("same_account", [False, True])
    def test_overall_summary_sums_downloads_and_counts_archive(self, temp_dir, capsys, same_account):
        """Run totals include both providers; archive counts include each row once."""
        from ownmail.cli import cmd_download

        archive = self._archive(temp_dir)
        gmail = self._gmail_config()["sources"][0]
        imap = self._imap_config(account=gmail["account"] if same_account else "alice@example.com")["sources"][0]
        config = {"sources": [gmail, imap]}
        for provider_id, account in [
            ("old-personal", gmail["account"]),
            ("old-work", imap["account"]),
            ("old-import", "import@example.com"),
        ]:
            archive.db.mark_downloaded(_eid(provider_id, account), provider_id, f"{provider_id}.eml", account=account)

        results = iter([self._result(success=1234, errors=2), self._result(success=567, errors=1000)])

        def backup(provider, **kwargs):
            provider_id = f"new-{provider.source_name}"
            archive.db.mark_downloaded(
                _eid(provider_id, provider.account), provider_id, f"{provider_id}.eml", account=provider.account
            )
            # Successful content-dedup skips do not add archive rows.
            return next(results)

        with patch(
            "ownmail.cli.GmailProvider", return_value=MagicMock(account=gmail["account"], source_name="personal")
        ):
            with patch(
                "ownmail.providers.imap.ImapProvider",
                return_value=MagicMock(account=imap["account"], source_name="work"),
            ):
                with patch.object(archive, "backup", side_effect=backup):
                    assert cmd_download(archive, config) is False

        per_source, overall = capsys.readouterr().out.split("Overall Download Summary")
        assert per_source.count("Download Complete!") == 2
        assert "Downloaded: 1234 emails" in per_source
        assert "Downloaded: 567 emails" in per_source
        assert "Errors: 2" in per_source
        assert "Errors: 1000" in per_source
        gmail_summary, imap_summary = per_source.split("Source: work")
        assert f"Total archived: {3 if same_account else 2} emails" in gmail_summary
        assert f"Total archived: {4 if same_account else 2} emails" in imap_summary
        assert "Downloaded: 1,801 emails" in overall
        assert "Errors: 1,002" in overall
        assert "Total archived: 5 emails" in overall
        assert "Source:" not in overall
        assert "Download Complete!" not in overall

    def test_gmail_missing_secret_ref_is_skipped(self, temp_dir, capsys):
        """A source without auth.secret_ref should be skipped with a message."""
        from ownmail.cli import cmd_download

        archive = self._archive(temp_dir)
        with patch("ownmail.cli.GmailProvider") as mock_provider:
            assert cmd_download(archive, self._gmail_config(auth={})) is False

        mock_provider.assert_not_called()
        per_source, overall = capsys.readouterr().out.split("Overall Download Summary")
        assert "missing auth.secret_ref" in per_source
        assert "Downloaded: 0 emails" in overall
        assert "Errors: 0" in overall

    def test_gmail_malformed_secret_ref_is_skipped(self, temp_dir, capsys):
        """An unparseable secret_ref should be reported and skipped."""
        from ownmail.cli import cmd_download

        archive = self._archive(temp_dir)
        with patch("ownmail.cli.GmailProvider") as mock_provider:
            with patch("ownmail.cli.parse_secret_ref", side_effect=ValueError("bad ref")):
                assert cmd_download(archive, self._gmail_config()) is False

        mock_provider.assert_not_called()
        per_source, overall = capsys.readouterr().out.split("Overall Download Summary")
        assert "bad ref" in per_source
        assert "Downloaded: 0 emails" in overall
        assert "Errors: 0" in overall

    @pytest.mark.parametrize("interrupted_source", [0, 1])
    @pytest.mark.parametrize("imap_first", [False, True])
    def test_interrupted_download_reports_resume(self, temp_dir, capsys, interrupted_source, imap_first):
        """Stop later sources and retain counts through the interrupted source."""
        from ownmail.cli import cmd_download

        archive = self._archive(temp_dir)
        config = {"sources": self._gmail_config()["sources"] + self._imap_config()["sources"]}
        if imap_first:
            config["sources"].reverse()
        results = [self._result(success=1, errors=2), self._result(success=2, errors=3)]
        results[interrupted_source]["interrupted"] = True
        with patch("ownmail.cli.GmailProvider") as gmail_cls:
            with patch("ownmail.providers.imap.ImapProvider") as imap_cls:
                with (
                    patch.object(archive, "auto_expire_trash", return_value=0),
                    patch.object(archive, "backup", side_effect=results) as backup,
                ):
                    assert cmd_download(archive, config) is False

        constructors = [imap_cls, gmail_cls] if imap_first else [gmail_cls, imap_cls]
        for index, constructor in enumerate(constructors):
            if index <= interrupted_source:
                constructor.assert_called_once()
                constructor.return_value.authenticate.assert_called_once()
            else:
                constructor.assert_not_called()
                constructor.return_value.authenticate.assert_not_called()
        if imap_first or interrupted_source == 1:
            imap_cls.return_value.close.assert_called_once()
        else:
            imap_cls.return_value.close.assert_not_called()
        assert backup.call_count == interrupted_source + 1
        per_source, overall = capsys.readouterr().out.split("Overall Download Summary")
        assert "Download Paused!" in per_source
        assert "Run 'download' again to resume" in per_source
        assert f"Downloaded: {1 if interrupted_source == 0 else 3} emails" in overall
        assert f"Errors: {2 if interrupted_source == 0 else 5}" in overall
        assert "Download interrupted." in overall
        assert "Run 'download' again to resume" in overall

    def test_errors_are_reported(self, temp_dir, capsys):
        """A run with errors should surface the error count."""
        from ownmail.cli import cmd_download

        archive = self._archive(temp_dir)
        with patch("ownmail.cli.GmailProvider"):
            with patch.object(archive, "backup", return_value=self._result(errors=3)):
                assert cmd_download(archive, self._gmail_config()) is False

        assert "Errors: 3" in capsys.readouterr().out

    def test_date_filter_is_shown_and_passed_through(self, temp_dir, capsys):
        """since/until should be echoed and forwarded to backup."""
        from ownmail.cli import cmd_download

        archive = self._archive(temp_dir)
        with patch("ownmail.cli.GmailProvider"):
            with patch.object(archive, "backup", return_value=self._result()) as mock_backup:
                cmd_download(archive, self._gmail_config(), since="2024-01-01", until="2024-02-01")

        out = capsys.readouterr().out
        assert "Date filter: from 2024-01-01 until 2024-02-01" in out
        assert mock_backup.call_args.kwargs["since"] == "2024-01-01"
        assert mock_backup.call_args.kwargs["until"] == "2024-02-01"

    def test_verbose_narrates_provider_setup(self, temp_dir, capsys):
        """Verbose mode should log provider creation and authentication."""
        from ownmail.cli import cmd_download

        archive = self._archive(temp_dir)
        with patch("ownmail.cli.GmailProvider"):
            with patch.object(archive, "backup", return_value=self._result()):
                cmd_download(archive, self._gmail_config(), verbose=True)

        out = capsys.readouterr().out
        assert "Creating Gmail provider" in out
        assert "Authenticating" in out
        assert "Starting download" in out

    def test_imap_source_downloads(self, temp_dir, capsys):
        """An imap source should build an ImapProvider from config."""
        from ownmail.cli import cmd_download

        archive = self._archive(temp_dir)
        provider = MagicMock()
        with patch("ownmail.providers.imap.ImapProvider", return_value=provider) as mock_cls:
            with patch.object(archive, "backup", return_value=self._result()):
                assert cmd_download(archive, self._imap_config(port=1993, exclude_folders=["Spam"])) is True
                assert mock_cls.call_args.kwargs["max_message_mb"] == 200
                assert cmd_download(archive, self._imap_config(port=1993, exclude_folders=["Spam"], max_message_mb=5))

        kwargs = mock_cls.call_args.kwargs
        assert kwargs["host"] == "imap.example.com"
        assert kwargs["port"] == 1993
        assert kwargs["exclude_folders"] == ["Spam"]
        assert kwargs["max_message_mb"] == 5
        assert provider.authenticate.call_count == provider.close.call_count == 2
        assert "Download Complete!" in capsys.readouterr().out

    @pytest.mark.parametrize("step", ["connecting", "checking for new mail"])
    def test_unreachable_imap_source_does_not_stop_the_next_one(self, temp_dir, capsys, step):
        """Its connection is closed, the next source is downloaded, and the run counts as failed."""
        from ownmail.cli import cmd_download
        from ownmail.download_progress import DownloadProgress
        from ownmail.providers.base import ConnectionLost

        archive = self._archive(temp_dir)
        config = self._imap_config(active_downloads=True)
        config["sources"].append({**config["sources"][0], "name": "home", "account": "bob@example.com"})
        progress = DownloadProgress(temp_dir / "progress.json")
        first, second = MagicMock(), MagicMock()
        lost = ConnectionLost("The connection to imap.example.com ended")
        if step == "connecting":
            first.authenticate.side_effect = lost

        def backup(provider, **_):
            if provider is first:
                raise lost
            progress.set_active_complete(True)
            return self._result()

        with patch("ownmail.providers.imap.ImapProvider", side_effect=[first, second]):
            with patch.object(archive, "backup", side_effect=backup):
                assert cmd_download(archive, config, progress=progress) is False
        progress.flush()
        assert json.loads((temp_dir / "progress.json").read_text())["active_complete"] is False

        first.close.assert_called_once()
        second.close.assert_called_once()
        overall = capsys.readouterr().out.split("Overall Download Summary")[1]
        assert "Downloaded: 2 emails" in overall
        assert "Errors: 1" in overall

    def test_imap_defaults(self, temp_dir):
        """Omitted host/port should fall back to the Gmail IMAP defaults."""
        from ownmail.cli import cmd_download

        archive = self._archive(temp_dir)
        config = self._imap_config()
        del config["sources"][0]["host"]
        with patch("ownmail.providers.imap.ImapProvider") as mock_cls:
            with patch.object(archive, "backup", return_value=self._result()):
                cmd_download(archive, config)

        kwargs = mock_cls.call_args.kwargs
        assert kwargs["host"] == "imap.gmail.com"
        assert kwargs["port"] == 993

    def test_unknown_source_type_is_skipped(self, temp_dir, capsys):
        """An unrecognized source type should be reported, not crash."""
        from ownmail.cli import cmd_download

        archive = self._archive(temp_dir)
        assert cmd_download(archive, {"sources": [{"name": "x", "type": "pop3", "account": "a@example.com"}]}) is False

        per_source, overall = capsys.readouterr().out.split("Overall Download Summary")
        assert "Unknown source type: pop3" in per_source
        assert "Downloaded: 0 emails" in overall
        assert "Errors: 0" in overall
        assert "Total archived: 0 emails" in overall

    def test_named_source_selects_one(self, temp_dir, capsys):
        """--source should restrict the run to that source."""
        from ownmail.cli import cmd_download

        archive = self._archive(temp_dir)
        config = {"sources": self._gmail_config()["sources"] + self._imap_config()["sources"]}
        other_account = config["sources"][0]["account"]
        archive.db.mark_downloaded(_eid("old", other_account), "old", "old.eml", account=other_account)
        with patch("ownmail.providers.imap.ImapProvider"):
            with patch("ownmail.cli.GmailProvider") as mock_gmail:
                with patch.object(archive, "backup", return_value=self._result(errors=3)) as mock_backup:
                    cmd_download(archive, config, source_name="work")

        mock_gmail.assert_not_called()
        mock_backup.assert_called_once()
        per_source, overall = capsys.readouterr().out.split("Overall Download Summary")
        assert "Source: work" in per_source
        assert "Source: personal" not in per_source
        assert "Downloaded: 2 emails" in overall
        assert "Errors: 3" in overall
        assert "Total archived: 1 emails" in overall

    def test_unknown_source_name_exits(self, temp_dir, capsys):
        """An unknown --source name should exit with an error."""
        from ownmail.cli import cmd_download

        archive = self._archive(temp_dir)
        with pytest.raises(SystemExit):
            cmd_download(archive, self._gmail_config(), source_name="nope")

        assert "not found in config" in capsys.readouterr().out

    def test_expired_trash_is_reported(self, temp_dir, capsys):
        """Auto-expired trash should be announced before downloading."""
        from ownmail.cli import cmd_download

        archive = self._archive(temp_dir)
        with patch("ownmail.cli.GmailProvider"):
            with patch.object(archive, "auto_expire_trash", return_value=4):
                with patch.object(archive, "backup", return_value=self._result()):
                    cmd_download(archive, self._gmail_config())

        assert "Auto-expired 4 email(s) from trash" in capsys.readouterr().out

    def test_trash_expiry_failure_does_not_block_download(self, temp_dir):
        """A failure expiring trash must not stop the download."""
        from ownmail.cli import cmd_download

        archive = self._archive(temp_dir)
        with patch("ownmail.cli.GmailProvider"):
            with patch.object(archive, "auto_expire_trash", side_effect=OSError("locked")):
                with patch.object(archive, "backup", return_value=self._result()) as mock_backup:
                    cmd_download(archive, self._gmail_config())

        mock_backup.assert_called_once()


class TestCmdResetSync:
    """Tests for the reset-sync command."""

    def _archive(self, temp_dir):
        from ownmail.archive import EmailArchive

        return EmailArchive(temp_dir, {})

    def test_no_sources_configured(self, temp_dir, capsys):
        """With no sources there is nothing to reset."""
        from ownmail.cli import cmd_reset_sync

        cmd_reset_sync(self._archive(temp_dir), {})

        assert "No sources configured." in capsys.readouterr().out

    def test_unknown_source_name_exits(self, temp_dir, capsys):
        """An unknown --source should exit with an error."""
        from ownmail.cli import cmd_reset_sync

        config = {"sources": [{"name": "g", "type": "gmail_api", "account": "a@example.com"}]}
        with pytest.raises(SystemExit):
            cmd_reset_sync(self._archive(temp_dir), config, source_name="nope")

        assert "not found in config" in capsys.readouterr().out

    def test_clears_gmail_history_id(self, temp_dir):
        """A gmail_api source should have its history_id cleared."""
        from ownmail.cli import cmd_reset_sync

        archive = self._archive(temp_dir)
        archive.db.set_sync_state("a@example.com", "history_id", "12345")
        config = {"sources": [{"name": "g", "type": "gmail_api", "account": "a@example.com"}]}

        cmd_reset_sync(archive, config)

        assert archive.db.get_sync_state("a@example.com", "history_id") is None

    def test_clears_imap_sync_state(self, temp_dir):
        """An imap source should have its sync_state cleared."""
        from ownmail.cli import cmd_reset_sync

        archive = self._archive(temp_dir)
        archive.db.set_sync_state("a@example.com", "sync_state", "{}")
        config = {"sources": [{"name": "w", "type": "imap", "account": "a@example.com"}]}

        cmd_reset_sync(archive, config)

        assert archive.db.get_sync_state("a@example.com", "sync_state") is None

    def test_named_source_only_resets_that_one(self, temp_dir):
        """--source should leave other sources' state intact."""
        from ownmail.cli import cmd_reset_sync

        archive = self._archive(temp_dir)
        archive.db.set_sync_state("a@example.com", "history_id", "1")
        archive.db.set_sync_state("b@example.com", "history_id", "2")
        config = {
            "sources": [
                {"name": "one", "type": "gmail_api", "account": "a@example.com"},
                {"name": "two", "type": "gmail_api", "account": "b@example.com"},
            ]
        }

        cmd_reset_sync(archive, config, source_name="one")

        assert archive.db.get_sync_state("a@example.com", "history_id") is None
        assert archive.db.get_sync_state("b@example.com", "history_id") == "2"


class TestImapDownloadSummary:
    """Tests for the IMAP branch's run summary output."""

    def _run(self, temp_dir, result, **kwargs):
        from ownmail.archive import EmailArchive
        from ownmail.cli import cmd_download

        archive = EmailArchive(temp_dir, {})
        config = {"sources": [{"name": "work", "type": "imap", "account": "a@example.com", "host": "imap.example.com"}]}
        with patch("ownmail.providers.imap.ImapProvider"):
            with patch.object(archive, "backup", return_value=result) as mock_backup:
                cmd_download(archive, config, **kwargs)
        return mock_backup

    def test_interrupted_imap_run_reports_resume(self, temp_dir, capsys):
        """An interrupted IMAP run should tell the user how to resume."""
        self._run(
            temp_dir,
            {"success_count": 1, "error_count": 0, "interrupted": True, "failed_ids": []},
        )
        out = capsys.readouterr().out
        assert "Download Paused!" in out
        assert "Run 'download' again to resume" in out

    def test_imap_errors_are_reported(self, temp_dir, capsys):
        """Errors during an IMAP run should surface in the summary."""
        self._run(
            temp_dir,
            {"success_count": 2, "error_count": 5, "interrupted": False, "failed_ids": []},
        )
        assert "Errors: 5" in capsys.readouterr().out

    def test_imap_date_filter_is_shown(self, temp_dir, capsys):
        """since/until should be echoed for IMAP sources too."""
        mock_backup = self._run(
            temp_dir,
            {"success_count": 0, "error_count": 0, "interrupted": False, "failed_ids": []},
            since="2024-01-01",
            until="2024-02-01",
        )
        assert "Date filter: from 2024-01-01 until 2024-02-01" in capsys.readouterr().out
        assert mock_backup.call_args.kwargs["since"] == "2024-01-01"
