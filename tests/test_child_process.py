"""Child processes of the web server run the same ownmail as the server."""

import queue
import time

import pytest

from ownmail import credential_file, inbox_checks
from ownmail.downloads import DownloadManager
from tests import test_imap_tls
from tests.test_inbox_checks import CONFIG

authority = test_imap_tls.authority
server_for = test_imap_tls.server_for


@pytest.fixture
def other_ownmail(tmp_path, monkeypatch):
    """Work in a folder with another ownmail package, which leaves a file there when it runs."""
    package = tmp_path / "ownmail"
    package.mkdir()
    (package / "__init__.py").write_text("open('other-ownmail-ran', 'w').close()\n")
    for name in ("__main__.py", "inbox_checks.py"):
        (package / name).write_text("")
    (tmp_path / "config.yaml").write_text("sources: []\n")
    monkeypatch.chdir(tmp_path)
    return tmp_path / "other-ownmail-ran"


def test_a_download_ignores_an_ownmail_package_in_the_working_folder(other_ownmail, tmp_path):
    manager = DownloadManager(tmp_path / "archive", "config.yaml")
    try:
        assert manager.start_download()
        deadline = time.monotonic() + 30
        while manager.snapshot()["running"] and time.monotonic() < deadline:
            time.sleep(0.05)
        # Only the real program reports that the config has no sources
        assert "ownmail setup" in manager.snapshot()["failure_reason"]
    finally:
        manager.stop()
    assert not other_ownmail.exists()


def test_a_download_signs_in_with_the_credential_file(server_for, authority, monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "home"))
    monkeypatch.setenv(credential_file.PASSPHRASE, "correct horse")
    monkeypatch.delenv(credential_file.PASSPHRASE_FILE, raising=False)
    store = credential_file.CredentialFile(credential_file.default_path())
    store.set_password("ownmail", "imap-password/alice@example.com", test_imap_tls.PASSWORD)
    server = server_for(test_imap_tls._certificate("localhost", authority))
    config = tmp_path / "config.yaml"
    config.write_text(CONFIG.format(port=server.port, auth="auth: {secret_ref: 'keychain:x'}"))
    manager = DownloadManager(tmp_path / "archive", str(config))
    try:
        assert manager.start_download()
        deadline = time.monotonic() + 30
        while manager.snapshot()["running"] and time.monotonic() < deadline:
            time.sleep(0.05)
    finally:
        manager.stop()
    server.stop()
    assert b"LOGIN" in [line.split()[1] for line in server.received]


def test_an_inbox_check_ignores_an_ownmail_package_in_the_working_folder(other_ownmail):
    answers = queue.Queue()
    helper = inbox_checks.InboxHelper("config.yaml", lambda sender, changed: answers.put(changed))
    try:
        helper.ask()
        assert answers.get(timeout=20) == []
    finally:
        helper.stop(at_once=False)
    assert answers.get(timeout=20) is None
    assert not other_ownmail.exists()
