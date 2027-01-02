"""When the Gmail sign-in may open a browser, and which sign-ins it saves."""

import json
import sys
import traceback
import webbrowser
from datetime import datetime
from http.client import BadStatusLine, IncompleteRead
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import httplib2
import pytest
import requests
from google.auth.exceptions import RefreshError, TransportError
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from requests_oauthlib import OAuth2Session

from ownmail.cli import main
from ownmail.download_progress import FAILURE_REASONS
from ownmail.live import LiveLookupError
from ownmail.providers import cleanup_auth, gmail
from ownmail.providers.base import ConnectionLost
from ownmail.terminal import UNATTENDED

ACCOUNT = "alice@example.com"
SECRETS = ("old-access", "old-refresh", "new-access", "new-refresh")


def credentials(name, year=None):
    """A token as load_gmail_token returns it, which has no expiry unless a year is given."""
    creds = Credentials(f"{name}-access", f"{name}-refresh", None, "https://token.test", "client", "secret")
    creds.expiry = year and datetime(year, 1, 1)
    return creds


def answer(status, text=None, **body):
    return MagicMock(status_code=status, headers={}, content=(json.dumps(body) if text is None else text).encode())


def http_error(status, message):
    return HttpError(httplib2.Response({"status": str(status)}), json.dumps({"error": {"message": message}}).encode())


REVOKED = {"error": "invalid_grant", "error_description": "Token old-refresh has been revoked."}
NO_ANSWER = [
    ConnectionResetError("old-access"),
    TransportError("old-access"),
    httplib2.ServerNotFoundError("old-access"),
    BadStatusLine("old-access"),
    IncompleteRead(b"old-access"),
    http_error(429, "old-access"),
    http_error(503, "old-access"),
]
no_answer = pytest.mark.parametrize("failure", NO_ANSWER, ids=lambda error: type(error).__name__)


@pytest.fixture
def sign_in(monkeypatch):
    """A provider with a stored token, whose token server, browser and Gmail are fakes."""
    keychain = MagicMock()
    keychain.load_gmail_token.return_value = credentials("old")
    keychain.load_client_credentials.return_value = '{"installed": {}}'
    flow = MagicMock()
    flow.run_local_server.return_value = credentials("new", 2100)
    monkeypatch.setattr(gmail.InstalledAppFlow, "from_client_config", MagicMock(return_value=flow))
    service = MagicMock()
    profile = service.users.return_value.getProfile.return_value.execute
    profile.return_value = {"emailAddress": ACCOUNT}
    monkeypatch.setattr(gmail, "build", MagicMock(return_value=service))
    token_server = MagicMock(return_value=answer(400, **REVOKED))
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


def refuse(sign_in, saved, profile=None):
    """Let Google refuse the saved token, and then answer the check of the account after consent."""
    if saved == "expired":
        sign_in.keychain.load_gmail_token.return_value = credentials("old", 2020)
        sign_in.profile.side_effect = [profile]
    elif saved == "stored":
        sign_in.profile.side_effect = [RefreshError("invalid_grant: old-refresh", REVOKED), profile]
    else:
        sign_in.keychain.load_gmail_token.return_value = None


def assert_no_secret(capsys, failure=None):
    output = capsys.readouterr()
    shown = output.out + output.err + "".join(traceback.format_exception(failure.value) if failure else ())
    assert not any(secret in shown for secret in SECRETS)


@pytest.mark.parametrize("saved", ["stored", "expired"])
@pytest.mark.parametrize("address", [ACCOUNT, ACCOUNT.upper()])
def test_a_refused_token_opens_consent_at_a_terminal(sign_in, capsys, saved, address):
    refuse(sign_in, saved, {"emailAddress": address})

    sign_in.provider.authenticate()

    sign_in.consent.assert_called_once_with(port=0, timeout_seconds=300)
    sign_in.keychain.save_gmail_token.assert_called_once_with(ACCOUNT, sign_in.consent.return_value)
    assert_no_secret(capsys)


@pytest.mark.parametrize("saved", ["stored", "expired", "missing"])
def test_no_consent_without_a_terminal(sign_in, monkeypatch, capsys, saved):
    without_terminal(monkeypatch)
    refuse(sign_in, saved)

    with pytest.raises(LiveLookupError, match="Run 'ownmail download' in a terminal") as failure:
        sign_in.provider.authenticate()

    sign_in.consent.assert_not_called()
    sign_in.keychain.save_gmail_token.assert_not_called()
    assert_no_secret(capsys, failure)


@no_answer
def test_a_stored_token_stays_when_gmail_gives_no_answer(sign_in, capsys, failure):
    sign_in.profile.side_effect = failure

    with pytest.raises(ConnectionLost) as lost:
        sign_in.provider.authenticate()

    sign_in.consent.assert_not_called()
    sign_in.keychain.save_gmail_token.assert_not_called()
    assert_no_secret(capsys, lost)


@pytest.mark.parametrize(
    "result",
    [
        requests.ConnectionError("old-refresh"),
        requests.Timeout("old-refresh"),
        answer(503, error="backend_error", error_description="old-refresh"),
        answer(503, "<html>old-refresh</html>"),
        answer(503, ""),
        answer(504, "upstream request timeout old-refresh"),
        answer(502, "<html>old-refresh</html>"),
        answer(502, message="old-refresh"),
        answer(502, error="Bad Gateway", error_description="old-refresh"),
        answer(200, "<html>old-refresh</html>"),
        answer(200, '{"access_token": "old-refresh'),
        answer(200, access_token="new-access", expires_in="old-refresh"),
    ],
    ids=[
        "offline",
        "slow",
        "503",
        "503 HTML",
        "503 empty",
        "504 text",
        "502 HTML",
        "502 JSON",
        "502 error",
        "200 HTML",
        "200 truncated",
        "200 bad expiry",
    ],
)
def test_an_expired_token_stays_when_its_renewal_gets_no_answer(sign_in, capsys, result):
    sign_in.keychain.load_gmail_token.return_value = credentials("old", 2020)
    sign_in.token_server.side_effect = [result] * 10

    with pytest.raises(ConnectionLost) as lost:
        sign_in.provider.authenticate()

    sign_in.consent.assert_not_called()
    sign_in.keychain.save_gmail_token.assert_not_called()
    assert_no_secret(capsys, lost)


def test_another_gmail_error_keeps_its_explanation(sign_in):
    sign_in.profile.side_effect = http_error(403, "Gmail API has not been used in project 1")

    with pytest.raises(HttpError, match="has not been used in project 1"):
        sign_in.provider.authenticate()

    sign_in.consent.assert_not_called()


def test_a_gmail_error_that_repeats_the_token_is_not_shown(sign_in, capsys):
    sign_in.profile.side_effect = http_error(403, "old-access is not allowed")

    with pytest.raises(LiveLookupError, match="HTTP status 403") as failure:
        sign_in.provider.authenticate()

    assert_no_secret(capsys, failure)


def test_consent_by_another_account_is_not_saved(sign_in):
    refuse(sign_in, "stored", {"emailAddress": "other@example.com"})

    with pytest.raises(LiveLookupError, match="The sign-in was not saved") as refused:
        sign_in.provider.authenticate()

    assert ACCOUNT in str(refused.value)
    assert "other@example.com" in str(refused.value)
    sign_in.keychain.save_gmail_token.assert_not_called()


@pytest.mark.parametrize("profile", [{"emailAddress": ""}, {}, None, "<html>"])
def test_consent_is_not_saved_when_gmail_names_no_account(sign_in, profile):
    refuse(sign_in, "stored", profile)

    with pytest.raises(ConnectionLost):
        sign_in.provider.authenticate()

    sign_in.keychain.save_gmail_token.assert_not_called()


@no_answer
def test_consent_is_not_saved_when_its_account_cannot_be_read(sign_in, capsys, failure):
    refuse(sign_in, "stored", failure)

    with pytest.raises(ConnectionLost) as lost:
        sign_in.provider.authenticate()

    sign_in.consent.assert_called_once()
    sign_in.keychain.save_gmail_token.assert_not_called()
    assert_no_secret(capsys, lost)


@pytest.mark.parametrize("reason", ["no refresh token", "session control"])
def test_a_token_that_cannot_be_renewed_needs_consent(sign_in, monkeypatch, reason):
    """google-auth reports these two without an answer from Google, in the form that it uses for an error page."""
    creds = credentials("old")
    if reason == "no refresh token":
        creds._refresh_token = None
    sign_in.token_server.return_value = answer(400, error="invalid_grant", error_subtype="invalid_rapt")
    sign_in.keychain.load_gmail_token.return_value = creds
    sign_in.profile.side_effect = lambda: creds.refresh(gmail.Request())
    monkeypatch.setattr(sign_in.provider, "_run_oauth_flow", sign_in.consent)

    sign_in.provider.authenticate()

    sign_in.consent.assert_called_once()


@pytest.mark.parametrize("checked", ["stored token", "new sign-in"])
@pytest.mark.parametrize("status,error", [(200, {}), (400, {"error": "invalid_grant"}), (502, {})])
def test_the_answer_of_the_token_server_is_never_shown(sign_in, monkeypatch, capsys, checked, status, error):
    """Gmail refuses the access token, and the renewal that follows gets an answer with a secret in it."""
    if checked == "stored token":
        without_terminal(monkeypatch)
    else:
        refuse(sign_in, "missing")
    monkeypatch.setattr(gmail, "build", build)
    body = json.dumps({**error, "refresh_token": "new-refresh"}).encode()

    def request(http, uri, *args, **kwargs):
        renewal = uri.startswith("https://token.test")
        return httplib2.Response({"status": str(status if renewal else 401)}), body if renewal else b"{}"

    monkeypatch.setattr(httplib2.Http, "request", request)

    with pytest.raises((LiveLookupError, ConnectionLost)) as failure:
        sign_in.provider.authenticate()

    assert_no_secret(capsys, failure)
    sign_in.keychain.save_gmail_token.assert_not_called()


@pytest.mark.parametrize("body", [b"<html>old-access</html>", b'{"emailAddress": "alice@ex', b"{}", b"[]"])
def test_a_stored_token_needs_a_usable_account_check(sign_in, monkeypatch, capsys, body):
    monkeypatch.setattr(gmail, "build", build)
    monkeypatch.setattr(httplib2.Http, "request", lambda *args, **kwargs: (httplib2.Response({"status": "200"}), body))

    with pytest.raises(ConnectionLost) as lost:
        sign_in.provider.authenticate()

    sign_in.consent.assert_not_called()
    assert_no_secret(capsys, lost)


def test_a_stored_token_of_another_address_still_works(sign_in):
    """An account configured under another spelling keeps downloading."""
    sign_in.profile.return_value = {"emailAddress": "other@example.com"}

    sign_in.provider.authenticate()

    sign_in.consent.assert_not_called()


@pytest.mark.parametrize(
    "result,expected",
    [
        (answer(400, error="invalid_grant", error_description="new-refresh"), LiveLookupError),
        (requests.ConnectionError("new-refresh"), ConnectionLost),
    ],
    ids=["refused", "offline"],
)
def test_a_failed_exchange_of_the_browser_code_shows_no_answer(sign_in, monkeypatch, capsys, result, expected):
    """Runs the library's own exchange, whose errors repeat what the token server says."""
    refuse(sign_in, "missing")
    if isinstance(result, MagicMock):
        result.text = result.content.decode()
    sign_in.token_server.side_effect = [result]
    client = {
        "client_id": "client",
        "client_secret": "secret",
        "auth_uri": "https://a.test",
        "token_uri": "https://t.test",
    }
    flow = InstalledAppFlow(OAuth2Session("client", state="state"), "installed", {"installed": client})
    sign_in.consent.side_effect = lambda **options: flow.fetch_token(code="code")

    with pytest.raises(expected) as failure:
        sign_in.provider.authenticate()

    sign_in.token_server.assert_called_once()
    sign_in.keychain.save_gmail_token.assert_not_called()
    assert_no_secret(capsys, failure)


def test_a_missing_browser_is_named(sign_in):
    refuse(sign_in, "missing")
    sign_in.consent.side_effect = webbrowser.Error("could not locate runnable browser")

    with pytest.raises(webbrowser.Error):
        sign_in.provider.authenticate()


def test_a_download_that_the_server_starts_has_no_terminal(sign_in, monkeypatch):
    """On Windows, the empty input of such a download can report that it is a terminal."""
    refuse(sign_in, "missing")
    monkeypatch.setenv(UNATTENDED, "1")

    with pytest.raises(LiveLookupError, match="in a terminal"):
        sign_in.provider.authenticate()

    sign_in.consent.assert_not_called()


def test_only_the_time_limit_is_reported_as_one(sign_in, capsys):
    refuse(sign_in, "missing")
    sign_in.consent.side_effect = AttributeError("new-access")

    with pytest.raises(LiveLookupError, match="without a usable answer") as failure:
        sign_in.provider.authenticate()

    assert_no_secret(capsys, failure)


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


@pytest.mark.parametrize(
    "failure,reason",
    [
        (RefreshError("invalid_grant: old-refresh", REVOKED), "authentication"),
        (httplib2.ServerNotFoundError("old-access"), "network"),
        (http_error(503, "old-access"), "network"),
    ],
    ids=["refused", "offline", "server error"],
)
def test_an_unattended_download_reports_why_it_could_not_sign_in(
    sign_in, tmp_path, monkeypatch, capsys, failure, reason
):
    without_terminal(monkeypatch)
    sign_in.consent.side_effect = KeyboardInterrupt  # Stop here, before a download from the fake Gmail
    sign_in.profile.side_effect = failure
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
    assert_no_secret(capsys)
