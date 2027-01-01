"""Browsers keep scripts and stylesheets until an update changes them."""

import re

import pytest
from lxml import html

from ownmail.archive import EmailArchive
from tests.conftest import create_test_app


@pytest.fixture
def archive(tmp_path):
    archive = EmailArchive(tmp_path / "archive")
    (archive.archive_dir / "one.eml").write_bytes(b"Subject: One\nContent-Type: text/html\n\n<p>Text</p>")
    with archive.db._connect() as conn:
        conn.execute(
            "INSERT INTO emails (email_id, provider_id, filename, content_hash) VALUES ('one', '1', 'one.eml', 'x')"
        )
    return archive


@pytest.fixture
def app(archive, tmp_path):
    app = create_test_app(archive)
    app.static_folder = str(tmp_path)
    (tmp_path / "style.css").write_text("first")
    return app


def style_url(app):
    with app.test_request_context():
        return app.url_for("static", filename="style.css")


def test_file_is_kept_until_its_content_changes(app, tmp_path):
    client = app.test_client()
    old = style_url(app)
    assert re.fullmatch(r"/static/style\.css\?v=[0-9a-f]{12}", old)
    response = client.get(old)
    assert response.data == b"first"
    assert response.headers["Cache-Control"] == "public, max-age=31536000, immutable"

    (tmp_path / "style.css").write_text("second")
    new = style_url(app)
    assert new != old
    assert client.get(new).data == b"second"
    # A page opened before the update must not keep the new file under the old address.
    assert client.get(old).headers["Cache-Control"] == "no-cache"

    (tmp_path / "style.css").write_text("first")
    assert style_url(app) == old


@pytest.mark.parametrize("url", ["/static/style.css", "/static/style.css?v=", "/static/style.css?v=2"])
def test_other_addresses_are_checked_on_each_use(app, url):
    response = app.test_client().get(url)
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-cache"


def test_missing_file_is_not_kept(app):
    response = app.test_client().get("/static/missing.css?v=2")
    assert response.status_code == 404
    assert "immutable" not in response.headers.get("Cache-Control", "")


@pytest.mark.parametrize("path", ["/search", "/email/one", "/print/one", "/settings", "/trash", "/help"])
def test_pages_name_the_version_of_each_file(archive, path):
    client = create_test_app(archive).test_client()
    response = client.get(path)
    assert response.status_code == 200
    page = html.fromstring(response.data)
    files = page.xpath('//script/@src | //link[@rel="stylesheet"]/@href')
    for srcdoc in page.xpath("//iframe/@srcdoc"):
        files += html.fromstring(srcdoc).xpath('//link[@rel="stylesheet"]/@href')
    assert files
    for file in files:
        assert "immutable" in client.get(file).headers["Cache-Control"], file
