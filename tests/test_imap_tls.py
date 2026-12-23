"""Tests for the IMAP connection against a local TLS server."""

import datetime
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
from ownmail.providers.imap import ImapProvider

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
    """An IMAP server that records each command and can answer a fetch late."""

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
        self.late_folder = None
        self.answer_late = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self):
        try:
            connection, _ = self._listener.accept()
            connection.settimeout(10)
            with self._context.wrap_socket(connection, server_side=True) as tls:
                tls.sendall(b"* OK ready\r\n")
                folder = b""
                for line in tls.makefile("rb"):
                    self.received.append(line)
                    tag, command, *rest = line.split()
                    if command == b"CAPABILITY":
                        tls.sendall(b"* CAPABILITY IMAP4rev1\r\n")
                    elif command == b"EXAMINE":
                        folder = rest[0].strip(b'"')
                        tls.sendall(b"* 1 EXISTS\r\n")
                    elif command == b"UID":
                        if folder == self.late_folder:
                            self.answer_late.wait(10)
                        body = b"Subject: from " + folder + b"\r\n\r\n"
                        tls.sendall(b"* 1 FETCH (UID 5 BODY[] {%d}\r\n%s)\r\n" % (len(body), body))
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
    monkeypatch.setattr("ownmail.cli.connect.__defaults__", (server.port,))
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


def test_a_late_answer_is_not_taken_for_another_message(server_for, authority, provider_for, monkeypatch):
    monkeypatch.setattr("ownmail.providers.imap.CONNECTION_TIMEOUT", 1)
    server = server_for(_certificate("localhost", authority))
    server.late_folder = b"First"
    provider = provider_for(server)
    provider.authenticate()

    _, _, error = provider.download_messages_batch(["First:5"])["First:5"]
    assert "timed out" in error
    server.answer_late.set()
    with pytest.raises((provider._conn.abort, OSError)):
        provider.download_messages_batch(["Second:5"])
