"""When the Gmail sign-in may open a browser, and which sign-ins it saves."""

import json
import sys
import traceback
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import httplib2
import pytest
import requests
from google.auth.exceptions import RefreshError, TransportError
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

from ownmail.cli import main
from ownmail.download_progress import FAILURE_REASONS
from ownmail.live import LiveLookupError
from ownmail.providers import cleanup_auth, gmail
from ownmail.providers.base import ConnectionLost

ACCOUNT = "alice@example.com"
SECRETS = ("old-access", "old-refresh", "new-access", "new-refresh")


def credentials(name, year):
    creds = Credentials(f"{name}-access", f"{name}-refresh", None, "https://token.test", "client", "secret")
    creds.expiry = datetime(year, 1, 1)
    return creds


def answer(status, text=None, **body):
    return MagicMock(status_code=status, headers={}, content=(json.dumps(body) if text is None else text).encode())


REVOKED = answer(400, error="invalid_grant", error_description="Token has been expired or revoked.")


@pytest.fixture
def sign_in(monkeypatch):
    """A provider with an expired token, whose token server, browser and Gmail are fakes."""
    keychain = MagicMock()
    keychain.load_gmail_token.return_value = credentials("old", 2020)
    keychain.load_client_credentials.return_value = '{"installed": {}}'
    flow = MagicMock()
    flow.run_local_server.return_value = credentials("new", 2100)
    monkeypatch.setattr(gmail.InstalledAppFlow, "from_client_config", MagicMock(return_value=flow))
    service = MagicMock()
    profile = service.users.return_value.getProfile.return_value.execute
    profile.return_value = {"emailAddress": ACCOUNT}
    monkeypatch.setattr(gmail, "build", MagicMock(return_value=service))
    token_server = MagicMock(return_value=REVOKED)
    monkeypatch.setattr(requests.Session, "request", token_server)
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    monkeypatch.setattr(sys, "stdin", MagicMock(isatty=lambda: True))
    return SimpleNamespace(
        provider=gmail.GmailProvider(ACCOUNT, keychain),
        keychain=keychain,
        consent=flow.run_local_server,
        profile=profile,
        token_server=token_server,
    )


def without_terminal(monkeypatch):
    monkeypatch.setattr(sys, "stdin", MagicMock(isatty=lambda: False))


@pytest.mark.parametrize("address", [ACCOUNT, ACCOUNT.upper()])
def test_a_refused_token_opens_consent_at_a_terminal(sign_in, capsys, address):
    sign_in.profile.return_value = {"emailAddress": address}

    sign_in.provider.authenticate()

    sign_in.consent.assert_called_once_with(port=0, timeout_seconds=300)
    sign_in.keychain.save_gmail_token.assert_called_once_with(ACCOUNT, sign_in.consent.return_value)
    output = capsys.readouterr().out
    assert not any(secret in output for secret in SECRETS)


@pytest.mark.parametrize("saved", ["refused", "revoked early", "missing"])
def test_no_consent_without_a_terminal(sign_in, monkeypatch, saved):
    without_terminal(monkeypatch)
    if saved == "revoked early":
        sign_in.keychain.load_gmail_token.return_value = credentials("old", 2100)
        sign_in.profile.side_effect = RefreshError("invalid_grant: revoked", {"error": "invalid_grant"})
    elif saved == "missing":
        sign_in.keychain.load_gmail_token.return_value = None

    with pytest.raises(LiveLookupError, match="Run 'ownmail download' in a terminal"):
        sign_in.provider.authenticate()

    sign_in.consent.assert_not_called()
    sign_in.keychain.save_gmail_token.assert_not_called()


@pytest.mark.parametrize(
    "result",
    [
        requests.ConnectionError("offline"),
        requests.Timeout("slow"),
        answer(503, error="backend_error"),
        answer(503, "<html>Service unavailable</html>"),
        answer(503, ""),
        answer(504, "upstream request timeout"),
        answer(502, "<html>Bad gateway</html>"),
        answer(502, message="bad gateway"),
    ],
    ids=["offline", "slow", "503", "503 HTML", "503 empty", "504 text", "502 HTML", "502 JSON"],
)
def test_a_renewal_without_an_answer_keeps_the_token(sign_in, result):
    sign_in.token_server.side_effect = [result] * 10

    with pytest.raises(ConnectionLost):
        sign_in.provider.authenticate()

    sign_in.consent.assert_not_called()
    sign_in.keychain.save_gmail_token.assert_not_called()


@pytest.mark.parametrize("failure", [ConnectionResetError(), TransportError("offline")])
def test_a_saved_token_that_cannot_be_checked_opens_no_consent(sign_in, failure):
    sign_in.keychain.load_gmail_token.return_value = credentials("old", 2100)
    sign_in.profile.side_effect = failure

    with pytest.raises(ConnectionLost):
        sign_in.provider.authenticate()

    sign_in.consent.assert_not_called()


@pytest.mark.parametrize("profile", [{"emailAddress": "other@example.com"}, {"emailAddress": ""}, {}, None])
def test_consent_by_another_account_is_not_saved(sign_in, profile):
    sign_in.profile.return_value = profile

    with pytest.raises(LiveLookupError, match="The sign-in was not saved") as refused:
        sign_in.provider.authenticate()

    assert ACCOUNT in str(refused.value)
    assert ((profile or {}).get("emailAddress") or "") in str(refused.value)
    sign_in.keychain.save_gmail_token.assert_not_called()


@pytest.mark.parametrize("reason", ["no refresh token", "session control"])
def test_a_token_that_cannot_be_renewed_needs_consent(sign_in, monkeypatch, reason):
    """google-auth reports these two without an answer from Google, in the form that it uses for an error page."""
    if reason == "no refresh token":
        creds = credentials("old", 2100)
        creds._refresh_token = None
        sign_in.keychain.load_gmail_token.return_value = creds
        sign_in.profile.side_effect = lambda: creds.refresh(None)
        monkeypatch.setattr(sign_in.provider, "_run_oauth_flow", sign_in.consent)
    else:
        sign_in.token_server.return_value = answer(400, error="invalid_grant", error_subtype="invalid_rapt")

    sign_in.provider.authenticate()

    sign_in.consent.assert_called_once()


@pytest.mark.parametrize("checked", ["saved token", "new sign-in"])
@pytest.mark.parametrize("status,error", [(200, {}), (400, {"error": "invalid_grant"}), (502, {})])
def test_the_answer_of_the_token_server_is_never_shown(sign_in, monkeypatch, capsys, checked, status, error):
    """Gmail refuses the access token, and the renewal that follows gets an answer with a secret in it."""
    if checked == "saved token":
        sign_in.keychain.load_gmail_token.return_value = credentials("old", 2100)
        without_terminal(monkeypatch)
    monkeypatch.setattr(gmail, "build", build)
    body = json.dumps({**error, "refresh_token": "raw-secret"}).encode()

    def request(http, uri, *args, **kwargs):
        renewal = uri.startswith("https://token.test")
        return httplib2.Response({"status": str(status if renewal else 401)}), body if renewal else b"{}"

    monkeypatch.setattr(httplib2.Http, "request", request)

    with pytest.raises((LiveLookupError, ConnectionLost)) as failure:
        sign_in.provider.authenticate()

    shown = capsys.readouterr().out + "".join(traceback.format_exception(failure.value))
    assert not any(secret in shown for secret in ("raw-secret", *SECRETS))
    sign_in.keychain.save_gmail_token.assert_not_called()


def test_only_the_time_limit_is_reported_as_one(sign_in):
    sign_in.consent.side_effect = AttributeError("raw-secret")

    with pytest.raises(LiveLookupError, match="without a usable answer") as failure:
        sign_in.provider.authenticate()

    assert "raw-secret" not in "".join(traceback.format_exception(failure.value))


@pytest.mark.parametrize("failure", [ConnectionResetError(), httplib2.ServerNotFoundError()])
def test_consent_is_not_saved_when_its_account_cannot_be_read(sign_in, failure):
    sign_in.profile.side_effect = failure

    with pytest.raises((ConnectionLost, httplib2.ServerNotFoundError)):
        sign_in.provider.authenticate()

    sign_in.consent.assert_called_once()
    sign_in.keychain.save_gmail_token.assert_not_called()


def test_consent_that_nobody_answers_ends_with_the_next_step(monkeypatch):
    """Runs the library's own wait, because its error at the time limit is undocumented."""
    client = {
        "client_id": "client",
        "client_secret": "secret",
        "auth_uri": "https://a.test",
        "token_uri": "https://t.test",
    }
    keychain = MagicMock()
    keychain.load_gmail_token.return_value = None
    keychain.load_client_credentials.return_value = json.dumps({"installed": client})
    monkeypatch.setattr(sys, "stdin", MagicMock(isatty=lambda: True))
    monkeypatch.setattr(cleanup_auth, "CONSENT_SECONDS", 0.01)

    with patch("webbrowser.get") as browser, pytest.raises(LiveLookupError, match="did not answer within"):
        gmail.GmailProvider(ACCOUNT, keychain).authenticate()

    browser.return_value.open.assert_called_once()
    keychain.save_gmail_token.assert_not_called()


@pytest.mark.parametrize("offline,reason", [(False, "authentication"), (True, "network")])
def test_an_unattended_download_reports_why_it_could_not_sign_in(
    sign_in, tmp_path, monkeypatch, capsys, offline, reason
):
    without_terminal(monkeypatch)
    sign_in.consent.side_effect = KeyboardInterrupt  # Stop here, before a download from the fake Gmail
    if offline:
        sign_in.token_server.side_effect = requests.ConnectionError("offline")
    config = tmp_path / "config.yaml"
    config.write_text(
        "sources:\n"
        "  - name: Synthetic\n"
        "    type: gmail_api\n"
        f"    account: {ACCOUNT}\n"
        f"    auth: {{secret_ref: 'keychain:oauth-token/{ACCOUNT}'}}\n"
    )
    progress = tmp_path / "progress.json"
    arguments = ["--config", config, "--archive-root", tmp_path / "archive", "download", "--progress-file", progress]
    monkeypatch.setattr(sys, "argv", ["ownmail", *map(str, arguments)])

    with patch("ownmail.archive.KeychainStorage", return_value=sign_in.keychain), pytest.raises(SystemExit) as stopped:
        main()

    assert stopped.value.code == 1
    assert json.loads(progress.read_text())["failure_reason"] == FAILURE_REASONS[reason]
    sign_in.consent.assert_not_called()
    assert not any(secret in capsys.readouterr().out for secret in SECRETS)
