"""Tests for the IMAP connection against a local TLS server."""

import datetime
import imaplib
import socket
import ssl
import threading
from unittest.mock import MagicMock

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from ownmail.cli import cmd_setup
from ownmail.download_progress import FAILURE_REASONS, DownloadProgress
from ownmail.providers.base import ConnectionLost
from ownmail.providers.imap import ImapProvider, connect
from ownmail.providers.live_imap import CUT_SHORT, _all_uids, _has_warning, _message_id, _select, read_messages

PASSWORD = "synthetic-app-password"


def _certificate(name, issuer=None, days_left=1):
    """Create a certificate and key, signed by the issuer or by itself."""
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    issuer_cert, issuer_key = issuer or (None, key)
    now = datetime.datetime.now(datetime.timezone.utc)
    usage = dict.fromkeys(
        (
            "content_commitment",
            "key_encipherment",
            "data_encipherment",
            "key_agreement",
            "encipher_only",
            "decipher_only",
        ),
        False,
    )
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer_cert.subject if issuer_cert else subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=2))
        .not_valid_after(now + datetime.timedelta(days=days_left))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=issuer is None, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(digital_signature=True, key_cert_sign=issuer is None, crl_sign=issuer is None, **usage),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()), critical=False)
        .sign(issuer_key, hashes.SHA256())
    )
    return cert, key


class _Server:
    """An IMAP server that records each command and can refuse one, answer one late or say goodbye at one."""

    def __init__(self, certificate, tmp_path):
        cert, key = certificate
        pem = tmp_path / "server.pem"
        pem.write_bytes(
            cert.public_bytes(serialization.Encoding.PEM)
            + key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        self._context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._context.load_cert_chain(pem)
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port = self._listener.getsockname()[1]
        self.received = []
        self.late = None  # A command, the folder of a fetch, or the greeting
        self.refused = None
        self.leaves_at = None  # A command or the greeting
        self.answer = lambda command: None  # Complete answers, with TAG in place of the tag
        self.answer_late = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self):
        try:
            connection, _ = self._listener.accept()
            connection.settimeout(10)
            with self._context.wrap_socket(connection, server_side=True) as tls:
                if self.late == b"greeting":
                    self.answer_late.wait(10)
                tls.sendall(b"* BYE busy\r\n" if self.leaves_at == b"greeting" else b"* OK ready\r\n")
                folder = b""
                for line in tls.makefile("rb"):
                    self.received.append(line)
                    tag, command, *rest = line.split()
                    if self.late in (command, folder if command == b"UID" else b""):
                        self.answer_late.wait(10)
                    if command == self.leaves_at:
                        tls.sendall(b"* BYE busy\r\n")
                        continue
                    if command == self.refused:
                        tls.sendall(tag + b" NO refused\r\n")
                        continue
                    if answer := self.answer(line.split(b" ", 1)[1].strip()):
                        tls.sendall(answer.replace(b"TAG", tag))
                        continue
                    if command == b"CAPABILITY":
                        tls.sendall(b"* CAPABILITY IMAP4rev1\r\n")
                    elif command == b"EXAMINE":
                        folder = rest[0].strip(b'"')
                        tls.sendall(b"* 1 EXISTS\r\n")
                    elif command == b"UID":
                        body = b"Subject: from " + folder + b"\r\n\r\n"
                        tls.sendall(
                            b"* 1 FETCH (UID 5 RFC822.SIZE %d BODY[] {%d}\r\n%s)\r\n" % (len(body), len(body), body)
                        )
                    tls.sendall(tag + b" OK done\r\n")
        except OSError:
            pass  # The client refused the certificate or left

    def stop(self):
        self.answer_late.set()
        self._thread.join(15)
        self._listener.close()


@pytest.fixture
def server_for(tmp_path):
    servers = []

    def start(certificate):
        servers.append(_Server(certificate, tmp_path))
        return servers[-1]

    yield start
    for server in servers:
        server.stop()


@pytest.fixture
def authority(tmp_path, monkeypatch):
    """A certificate authority that this process trusts."""
    issuer = _certificate("Synthetic test authority")
    trusted = tmp_path / "authority.pem"
    trusted.write_bytes(issuer[0].public_bytes(serialization.Encoding.PEM))
    monkeypatch.setenv("SSL_CERT_FILE", str(trusted))
    return issuer


@pytest.fixture
def provider_for():
    providers = []

    def create(server):
        keychain = MagicMock()
        keychain.load_imap_password.return_value = PASSWORD
        providers.append(ImapProvider("alice@example.com", keychain, host="localhost", port=server.port))
        return providers[-1]

    yield create
    for provider in providers:
        provider.close()


def test_logs_in_to_a_server_with_a_trusted_certificate(server_for, authority, provider_for):
    server = server_for(_certificate("localhost", authority))
    provider_for(server).authenticate()
    assert any(PASSWORD.encode() in line for line in server.received)


@pytest.mark.parametrize("problem", ["self-signed", "other name", "expired"])
def test_sends_no_password_to_an_unverified_server(server_for, authority, provider_for, tmp_path, problem):
    certificates = {
        "self-signed": _certificate("localhost"),
        "other name": _certificate("mail.test", authority),
        "expired": _certificate("localhost", authority, days_left=-1),
    }
    server = server_for(certificates[problem])
    with pytest.raises(ConnectionError, match="certificate of localhost could not be verified") as error:
        provider_for(server).authenticate()
    server.stop()
    assert server.received == []
    assert PASSWORD not in str(error.value)
    progress = DownloadProgress(tmp_path / "progress.json")
    progress.fail_exception(error.value, context="authenticating")
    assert progress.failure_reason == FAILURE_REASONS["certificate"]


def test_setup_saves_no_password_for_an_unverified_server(server_for, monkeypatch, tmp_path, capsys):
    server = server_for(_certificate("localhost"))
    answers = iter(["alice@example.com", "localhost"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    monkeypatch.setattr("getpass.getpass", lambda _: PASSWORD)
    monkeypatch.setattr("ownmail.cli.DEFAULT_PORT", server.port)
    monkeypatch.chdir(tmp_path)
    keychain = MagicMock()
    with pytest.raises(SystemExit):
        cmd_setup(keychain, {}, None, method="imap")
    server.stop()
    assert server.received == []
    keychain.save_imap_password.assert_not_called()
    output = capsys.readouterr().out
    assert "could not be verified" in output
    assert PASSWORD not in output


def test_setup_finishes_when_the_server_stops_answering_after_login(
    server_for, authority, monkeypatch, tmp_path, capsys
):
    monkeypatch.setattr("ownmail.providers.imap.READ_TIMEOUT", 1)
    server = server_for(_certificate("localhost", authority))
    server.late = b"LIST"
    answers = iter(["alice@example.com", "localhost", "synthetic", str(tmp_path / "mail")])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    monkeypatch.setattr("getpass.getpass", lambda _: PASSWORD)
    monkeypatch.setattr("ownmail.cli.DEFAULT_PORT", server.port)
    monkeypatch.chdir(tmp_path)
    keychain = MagicMock()
    cmd_setup(keychain, {}, None, method="imap")
    keychain.save_imap_password.assert_called_once_with("alice@example.com", PASSWORD, "localhost", server.port)
    assert "Setup complete" in capsys.readouterr().out


def test_a_late_answer_is_not_taken_for_another_message(server_for, authority, provider_for, monkeypatch, tmp_path):
    monkeypatch.setattr("ownmail.providers.imap.READ_TIMEOUT", 1)
    server = server_for(_certificate("localhost", authority))
    server.late = b"First"
    provider = provider_for(server)
    provider.authenticate()

    with pytest.raises(ConnectionLost, match="timed out") as error:
        provider.download_messages_batch(["First:5"])
    server.answer_late.set()
    with pytest.raises(ConnectionLost):
        provider.download_messages_batch(["Second:5"])
    server.stop()
    assert not any(b"Second" in line for line in server.received)
    progress = DownloadProgress(tmp_path / "progress.json")
    progress.fail_exception(error.value, context="downloading")
    assert progress.failure_reason == FAILURE_REASONS["timeout"]


def test_a_timeout_keeps_the_messages_that_arrived(server_for, authority, provider_for, monkeypatch):
    monkeypatch.setattr("ownmail.providers.imap.READ_TIMEOUT", 1)
    server = server_for(_certificate("localhost", authority))
    server.late = b"Second"
    provider = provider_for(server)
    provider.authenticate()

    with pytest.raises(ConnectionLost, match="timed out") as error:
        provider.download_messages_batch(["First:5", "Second:5", "Third:5"])
    assert error.value.results == {"First:5": (b"Subject: from First\r\n\r\n", ["First"], None)}
    assert not any(b"Third" in line for line in server.received)


@pytest.mark.parametrize("late", [b"greeting", b"LOGIN", b"LIST", b"EXAMINE", b"First"])
def test_every_request_has_a_time_limit(server_for, authority, monkeypatch, tmp_path, late):
    monkeypatch.setattr("ownmail.providers.imap.CONNECTION_TIMEOUT", 1 if late == b"greeting" else 60)
    monkeypatch.setattr("ownmail.providers.imap.READ_TIMEOUT", 1)
    server = server_for(_certificate("localhost", authority))
    server.late = late
    with pytest.raises(ConnectionLost, match="timed out") as error:
        connection = connect("localhost", server.port)
        connection.login("alice@example.com", PASSWORD)
        connection.list()
        connection.select('"First"', readonly=True)
        connection.uid("fetch", "5", "(BODY.PEEK[])")
    if late != b"greeting":
        assert (b"UID" if late == b"First" else late) in server.received[-1]
    progress = DownloadProgress(tmp_path / "progress.json")
    progress.fail_exception(error.value, context="checking")
    assert progress.failure_reason == FAILURE_REASONS["timeout"]


@pytest.mark.parametrize("stage", [b"greeting", b"LOGIN"])
def test_a_server_that_leaves_is_a_network_failure(server_for, authority, provider_for, tmp_path, stage):
    server = server_for(_certificate("localhost", authority))
    server.leaves_at = stage
    provider = provider_for(server)
    with pytest.raises(ConnectionLost, match="busy" if stage == b"greeting" else "ended") as error:
        provider.authenticate()
    assert provider._conn is None
    server.stop()
    assert not any(b"LOGOUT" in line for line in server.received)
    progress = DownloadProgress(tmp_path / "progress.json")
    progress.fail_exception(error.value, context="authenticating")
    assert progress.failure_reason == FAILURE_REASONS["network"]


def test_a_timeout_while_sending_is_reported_as_a_timeout(server_for, authority, tmp_path):
    server = server_for(_certificate("localhost", authority))
    connection = connect("localhost", server.port)
    connection.send = MagicMock(side_effect=TimeoutError("timed out"))
    with pytest.raises(ConnectionLost) as error:
        connection.login("alice@example.com", PASSWORD)
    assert connection.sock.fileno() == -1
    progress = DownloadProgress(tmp_path / "progress.json")
    progress.fail_exception(error.value, context="checking")
    assert progress.failure_reason == FAILURE_REASONS["timeout"]


def test_closes_the_socket_after_a_timeout(server_for, authority, provider_for, monkeypatch):
    monkeypatch.setattr("ownmail.providers.imap.READ_TIMEOUT", 1)
    server = server_for(_certificate("localhost", authority))
    server.late = b"First"
    provider = provider_for(server)
    provider.authenticate()
    connection = provider._conn
    with pytest.raises(ConnectionLost):
        provider.download_messages_batch(["First:5"])
    provider.close()
    assert connection.sock.fileno() == -1


@pytest.mark.parametrize("operation", ["download", "setup"])
def test_closes_the_socket_after_a_refused_login(server_for, authority, provider_for, monkeypatch, tmp_path, operation):
    opened = []
    server = server_for(_certificate("localhost", authority))
    server.refused = b"LOGIN"

    def connect_and_record(host, *_):
        opened.append(connect(host, server.port))
        return opened[-1]

    if operation == "download":
        monkeypatch.setattr("ownmail.providers.imap.connect", connect_and_record)
        with pytest.raises(RuntimeError, match="refused"):
            provider_for(server).authenticate()
    else:
        monkeypatch.setattr("ownmail.cli.connect", connect_and_record)
        answers = iter(["alice@example.com", "localhost"])
        monkeypatch.setattr("builtins.input", lambda _: next(answers))
        monkeypatch.setattr("getpass.getpass", lambda _: PASSWORD)
        monkeypatch.chdir(tmp_path)
        with pytest.raises(SystemExit):
            cmd_setup(MagicMock(), {}, None, method="imap")
    assert opened[0].sock.fileno() == -1


_MOVE, _COPY = b'UID MOVE 5 "Deleted Messages"', b'UID COPY 5 "Deleted Messages"'
_LAST_CHECK = b"UID FETCH 5 (UID FLAGS)"
_STORE, _EXPUNGE = b"UID STORE 5 +FLAGS.SILENT (\\Deleted)", b"UID EXPUNGE 5"


def _clean_up(server, *, move, nothing=b"* SEARCH\r\n", added=(None, b"")):
    """Move one message. Return the result, and the commands that changed something.

    The server adds the second part of added to its answer to the command in the first part.
    """
    erased = False

    def answer(command):
        lines = ordinary(command)
        return added[1] + lines if command == added[0] else lines

    def ordinary(command):
        nonlocal erased
        if command == b"UID SEARCH UID 5":
            return (nothing if erased else b"* SEARCH 5\r\n") + b"TAG OK done\r\n"
        if command == b"UID SEARCH RETURN (COUNT) UID 5":
            return b'* ESEARCH (tag "TAG") UID COUNT %d\r\nTAG OK done\r\n' % (not erased)
        if command == b"UID EXPUNGE 5":
            erased = True
            return b"* 1 EXPUNGE\r\nTAG OK done\r\n"
        if command == b'UID MOVE 5 "Deleted Messages"':
            erased = True
            return b"* OK [COPYUID 20 5 9] moved\r\n* 1 EXPUNGE\r\nTAG OK done\r\n"
        return {
            b"CAPABILITY": b"* CAPABILITY IMAP4rev1 ESEARCH UIDPLUS%s\r\nTAG OK done\r\n" % (b" MOVE" if move else b""),
            b'LIST "" *': (
                b'* LIST () "/" INBOX\r\n* LIST (\\Drafts) "/" Drafts\r\n* LIST () "/" Archive\r\n'
                b'* LIST (\\Trash) "/" "Deleted Messages"\r\nTAG OK done\r\n'
            ),
            b'SELECT "Archive"': b"* 1 EXISTS\r\n* OK [UIDVALIDITY 10] ok\r\nTAG OK [READ-WRITE] done\r\n",
            b'EXAMINE "Archive"': b"* 1 EXISTS\r\n* OK [UIDVALIDITY 10] ok\r\nTAG OK [READ-ONLY] done\r\n",
            b"UID FETCH 5 (UID FLAGS)": b"* 1 FETCH (UID 5 FLAGS (\\Seen))\r\nTAG OK done\r\n",
            b'UID COPY 5 "Deleted Messages"': b"TAG OK [COPYUID 20 5 9] done\r\n",
            b"UID STORE 5 +FLAGS.SILENT (\\Deleted)": b"TAG OK done\r\n",
        }.get(command)

    server.answer = answer
    keychain = MagicMock()
    keychain.load_imap_password.return_value = PASSWORD
    provider = ImapProvider("alice@example.com", keychain, host="localhost", port=server.port, allow_cleanup=True)
    provider.authenticate()
    try:
        result = provider.trash_message(_message_id("Archive", "10", 5), None)
    finally:
        provider.close()
    sent = [line.split(b" ", 1)[1].strip() for line in server.received]
    return result, [
        line
        for line in sent
        if line.startswith((b"UID MOVE", b"UID COPY", b"UID STORE", b"UID EXPUNGE", b"EXPUNGE", b"CLOSE"))
    ]


@pytest.mark.parametrize(
    "nothing,status",
    [
        (b"* SEARCH\r\n", "trashed"),
        (b"* SEARCH\r\n* NO Some messages could not be searched\r\n", "denied"),
        (b"", "trashed"),  # As iCloud answers; the count then shows that nothing was found
    ],
)
@pytest.mark.parametrize("move", [True, False])
def test_cleanup_moves_a_message_over_a_real_connection(server_for, authority, move, nothing, status):
    server = server_for(_certificate("localhost", authority))
    result, changes = _clean_up(server, move=move, nothing=nothing)
    assert result.status == status
    assert changes == ([_MOVE] if move else [_COPY, _STORE, _EXPUNGE])


@pytest.mark.parametrize(
    "command,line,move,status,sent",
    [
        (b'SELECT "Archive"', b"* OK [UIDVALIDITY 11] now", True, "held", []),
        (_LAST_CHECK, b"* OK [UIDVALIDITY 10] now", True, "trashed", [_MOVE]),  # The same number changes nothing
        (_LAST_CHECK, b"* OK [UIDVALIDITY 11] now", True, "held", []),
        (_LAST_CHECK, b"* No [UidValidity 11] now", True, "held", []),
        (_COPY, b"* OK [UIDVALIDITY 11] now", False, "denied", [_COPY]),
        (_STORE, b"* OK [UIDVALIDITY 11] now", False, "denied", [_COPY, _STORE]),
    ],
)
def test_cleanup_stops_when_the_server_announces_a_rebuilt_folder(
    server_for, authority, command, line, move, status, sent
):
    """The UID can then name another message."""
    server = server_for(_certificate("localhost", authority))
    added = command, line + b"\r\n"
    result, changes = _clean_up(server, move=move, added=added)
    assert (result.status, changes) == (status, sent)


@pytest.mark.parametrize(
    "line,name,value",
    [
        (b"* 3 Exists", "EXISTS", b"3"),
        (b"* 1 EXpunge", "EXPUNGE", b"1"),
        (b"* ok [uidnext 7] next", "UIDNEXT", b"7"),
        (b"* No [Alert] Look at this", "ALERT", b""),
        (b"TAG ok [UidValidity 11] done", "UIDVALIDITY", b"11"),
        (b"* status [Work]/Mail (MESSAGES 3)", "STATUS", b"[Work]/Mail (MESSAGES 3)"),  # A folder name
    ],
)
def test_names_in_small_letters_are_read(server_for, authority, provider_for, line, name, value):
    server = server_for(_certificate("localhost", authority))
    body = b"* 1 expunge\r\n"  # The contents of a message stay as they are
    answer = b"* 1 fetch (UID 5 BODY[] {%d}\r\n%s)\r\n" % (len(body), body) + line + b"\r\n"
    server.answer = {
        b"UID FETCH 5 (BODY.PEEK[])": answer + (b"" if line.startswith(b"TAG") else b"TAG Ok done\r\n")
    }.get
    provider = provider_for(server)
    provider.authenticate()
    provider._conn.select("First", readonly=True)
    status, data = provider._conn.uid("fetch", "5", "(BODY.PEEK[])")
    assert (status, data[0][1]) == ("OK", body)
    assert provider._conn.untagged_responses[name][-1] == value


def test_cleanup_holds_a_message_that_becomes_a_draft_during_the_last_check(server_for, authority):
    server = server_for(_certificate("localhost", authority))
    added = _LAST_CHECK, b"* 1 FETCH (FLAGS (\\Draft))\r\n"
    result, changes = _clean_up(server, move=True, added=added)
    assert (result.status, changes) == ("held", [])


@pytest.mark.parametrize("warned", [False, True])
def test_folder_with_more_uids_than_imaplib_reads_in_one_line_is_searched(server_for, authority, provider_for, warned):
    server = server_for(_certificate("localhost", authority))
    count, top = 100_000, 4_294_967_295  # The highest UIDs, so that one line would have 1.1 million bytes

    def answer(command):
        if command.startswith(b"EXAMINE"):
            return b"* %d EXISTS\r\n* OK [UIDVALIDITY 10] ok\r\nTAG OK done\r\n" % count
        if command.startswith(b"UID SEARCH"):
            first, _, last = command.split()[2].partition(b":")
            first, last = (int(first), count if last == b"*" else int(last)) if last else (1, count)
            uids = b" ".join(b"%d" % (top - count + number) for number in range(first, last + 1))
            warning = b"* NO Look at this\r\n" if warned and first == 1 else b""
            return b"* SEARCH " + uids + b"\r\n" + warning + b"TAG OK done\r\n"

    server.answer = answer
    provider = provider_for(server)
    provider.authenticate()
    _select(provider, "Archive")
    assert _all_uids(provider) == list(range(top - count + 1, top + 1))
    assert _has_warning(provider) is warned
    assert len(provider._get_folder_uids("Archive")) == count


@pytest.mark.parametrize("warning", [b"NO", b"No", b"BAD", b"BAd", b"Bad", b"OK [CORRUPTION]"])
def test_a_warning_with_the_contents_is_noticed(server_for, authority, provider_for, warning):
    server = server_for(_certificate("localhost", authority))
    server.answer = lambda command: {
        b"UID FETCH 5 (RFC822.SIZE BODY.PEEK[])": (
            b"* 1 FETCH (UID 5 RFC822.SIZE 4 BODY[] {4}\r\nbody)\r\n* %s Not everything\r\nTAG OK done\r\n" % warning
        ),
        b"UID FETCH 5 (BODY.PEEK[]<4.1>)": b"* 1 FETCH (UID 5 BODY[]<4> {1}\r\nx)\r\nTAG OK done\r\n",
    }.get(command)
    provider = provider_for(server)
    provider.authenticate()
    assert provider.download_messages_batch(["First:5"]) == {"First:5": (None, [], CUT_SHORT)}
    with pytest.raises(RuntimeError, match=CUT_SHORT):
        provider.download_message("First:5")


def test_a_warning_with_a_refused_request_does_not_count_for_the_next_one(server_for, authority, provider_for):
    server = server_for(_certificate("localhost", authority))
    server.answer = {b"UID FETCH 5 (FLAGS)": b"* No cannot read\r\nTAG BAD refused\r\n"}.get
    provider = provider_for(server)
    provider.authenticate()
    provider._conn.select("First", readonly=True)
    with pytest.raises(imaplib.IMAP4.error, match="refused"):
        provider._conn.uid("fetch", "5", "(FLAGS)")
    provider._conn.list()
    assert "NO" not in provider._conn.untagged_responses


def test_a_refused_request_leaves_nothing_in_the_next_answer(server_for, authority, provider_for, monkeypatch):
    monkeypatch.setattr("ownmail.providers.imap.FETCH_BODY_BATCH_SIZE", 1)
    server = server_for(_certificate("localhost", authority))
    contents = b"* 1 FETCH (UID %d FLAGS () RFC822.SIZE %d BODY[] {4}\r\nbody)\r\nTAG OK done\r\n"
    server.answer = {
        b'LIST "" *': b'* LIST () "/" Archive\r\nTAG OK done\r\n',
        b'EXAMINE "Archive"': b"* 2 EXISTS\r\n* OK [UIDVALIDITY 10] ok\r\nTAG OK [READ-ONLY] done\r\n",
        b"UID SEARCH UID 5": b"* SEARCH 5\r\nTAG OK done\r\n",
        b"UID SEARCH UID 6": b"* SEARCH 6\r\nTAG OK done\r\n",
        b"UID FETCH 5 (UID FLAGS RFC822.SIZE BODY.PEEK[])": contents % (5, 9),
        b"UID FETCH 6 (UID FLAGS RFC822.SIZE BODY.PEEK[])": contents % (6, 4),
        b"UID FETCH 5 (BODY.PEEK[]<4.1>)": b'* 1 FETCH (UID 5 BODY[]<4> "")\r\nTAG NO refused\r\n',
    }.get
    provider = provider_for(server)
    provider.authenticate()
    ids = [_message_id("Archive", "10", uid) for uid in (5, 6)]
    messages = read_messages(provider, ids)
    assert [(messages[key].raw, bool(messages[key].raw_doubt)) for key in ids] == [(b"body", True), (b"body", False)]


def test_read_only_folder_leaves_the_connection_open(server_for, authority, provider_for):
    server = server_for(_certificate("localhost", authority))
    server.answer = lambda command: b"TAG OK [READ-ONLY] done\r\n" if command.startswith(b"SELECT") else None
    provider = provider_for(server)
    provider.authenticate()
    with pytest.raises(imaplib.IMAP4.readonly):
        provider._conn.select('"Archive"', readonly=False)
    assert provider._conn.list()[0] == "OK"
