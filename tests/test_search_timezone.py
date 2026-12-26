"""before: and after: start at midnight in the configured time zone, or else in the computer's."""

import json
import mailbox
import time
from zoneinfo import ZoneInfo

import pytest

from ownmail import cli, json_reads
from ownmail.archive import EmailArchive
from ownmail.export import export_mbox
from ownmail.query import parse_query
from tests.conftest import create_test_app
from tests.test_mcp_server import call, store_dated

NEW_YORK = "America/New_York"
TOKYO = "Asia/Tokyo"


@pytest.fixture
def computer_zone(monkeypatch):
    """Return a function that sets the time zone of this process until the test ends."""
    with monkeypatch.context() as patch:

        def set_zone(name):
            patch.setenv("TZ", name)
            time.tzset()

        yield set_zone
    time.tzset()


def search_web(archive, query, capsys, monkeypatch):
    zone = archive.config.get("web", {}).get("timezone")
    page = create_test_app(archive, conversations=True, display_timezone=zone).test_client().get(f"/search?q={query}")
    assert page.status_code == 200
    return "Report near" in page.text


def search_cli(archive, query, capsys, monkeypatch):
    capsys.readouterr()
    cli.cmd_search(archive, query)
    return "Report near" in capsys.readouterr().out


def search_mcp(archive, query, capsys, monkeypatch):
    monkeypatch.setattr(json_reads, "load_config", lambda *_: archive.config)
    is_error, text = call(archive.archive_dir, "search_messages", {"query": query})
    assert not is_error
    return [row["id"] for row in json.loads(text)["results"]] == ["near"]


def search_export(archive, query, capsys, monkeypatch):
    output = archive.archive_dir.parent / f"{query.partition(':')[0]}.mbox"
    export_mbox(archive, output, query)
    return len(mailbox.mbox(output)) == 1


@pytest.mark.parametrize("search", [search_web, search_cli, search_mcp, search_export])
@pytest.mark.parametrize(
    ("computer", "setting"),
    [("local", None), ("local", "Not/AZone"), ("UTC", "local")],
    ids=["no setting", "invalid setting", "setting"],
)
@pytest.mark.parametrize(
    ("zone", "utc_date", "iso_date", "in_old_year"),
    [
        pytest.param(NEW_YORK, "Thu, 1 Jan 2026 03:00:00 +0000", "2026-01-01T03:00:00+00:00", True, id="behind UTC"),
        pytest.param(TOKYO, "Wed, 31 Dec 2025 16:00:00 +0000", "2025-12-31T16:00:00+00:00", False, id="ahead of UTC"),
    ],
)
def test_message_near_midnight_is_found_on_its_local_date(
    tmp_path, monkeypatch, capsys, computer_zone, search, computer, setting, zone, utc_date, iso_date, in_old_year
):
    computer_zone(zone if computer == "local" else computer)
    config = {"web": {"timezone": zone if setting == "local" else setting}} if setting else {}
    archive = EmailArchive(tmp_path / "archive", config)
    store_dated(archive, "near", utc_date, iso_date, "body")
    assert search(archive, "before:2026-01-01", capsys, monkeypatch) is in_old_year
    assert search(archive, "after:2026-01-01", capsys, monkeypatch) is not in_old_year


@pytest.mark.parametrize("configured", [True, False], ids=["setting", "computer"])
@pytest.mark.parametrize(
    ("zone", "date", "start"),
    [
        pytest.param(NEW_YORK, "2026-03-08", "2026-03-08T05:00:00", id="day daylight saving starts"),
        pytest.param(NEW_YORK, "2026-03-09", "2026-03-09T04:00:00", id="day after it starts"),
        pytest.param(NEW_YORK, "2026-11-01", "2026-11-01T04:00:00", id="day daylight saving ends"),
        pytest.param(NEW_YORK, "2026-11-02", "2026-11-02T05:00:00", id="day after it ends"),
        pytest.param("America/Sao_Paulo", "2018-11-04", "2018-11-04T03:00:00", id="midnight skipped"),
        pytest.param("America/Havana", "2024-11-03", "2024-11-03T04:00:00", id="midnight repeated"),
    ],
)
def test_midnight_uses_the_offset_of_the_searched_date(computer_zone, zone, date, start, configured):
    computer_zone("UTC" if configured else zone)
    tz = ZoneInfo(zone) if configured else None
    assert parse_query(f"after:{date} before:{date}", tz=tz).params == [start, start]


@pytest.mark.parametrize("suffix", ["", "+00:00"])
def test_message_at_exactly_midnight_belongs_to_the_new_day(tmp_path, suffix):
    """The archive stores dates with an offset, and the Active cache without one."""
    archive = EmailArchive(tmp_path / "archive")
    store_dated(archive, "near", "Thu, 1 Jan 2026 00:00:00 -0500", f"2026-01-01T05:00:00{suffix}", "body")
    tz = ZoneInfo(NEW_YORK)
    assert [row[0] for row in archive.search("after:2026-01-01", tz=tz)] == ["near"]
    assert archive.search("before:2026-01-01", tz=tz) == []
