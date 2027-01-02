"""Bounded JSON search and read documents shared by the CLI and the MCP tools."""

import sqlite3
import sys
from contextlib import redirect_stdout
from pathlib import Path

from ownmail.config import get_archive_root, load_config, search_timezone, validate_config
from ownmail.file_access import UnsafeConfigError
from ownmail.query import parse_query
from ownmail.search_json import search_error_json, search_results_json, validate_search_pagination
from ownmail.search_limit import SearchStopped
from ownmail.search_readonly import SearchUnavailable, open_search_archive


def read_config(config_path: Path | None, archive_root: Path | None) -> tuple[Path, dict]:
    """Validate configuration for JSON readers without initializing local data."""
    from ownmail.cli import DEFAULT_ARCHIVE_DIR, SCRIPT_DIR

    try:
        if config_path is not None and not config_path.is_file():
            raise SearchUnavailable("Requested configuration file is unavailable")
        config = load_config(config_path, SCRIPT_DIR)
        errors = validate_config(config)
        if errors:
            raise SearchUnavailable("Invalid configuration: " + "; ".join(errors))
        return archive_root or get_archive_root(config, DEFAULT_ARCHIVE_DIR), config
    except SearchUnavailable:
        raise
    except UnsafeConfigError as error:
        print(error, file=sys.stderr)  # It names a path, which an MCP client must not see
        raise SearchUnavailable("Another user can change the configuration file") from error
    except Exception as error:
        raise SearchUnavailable("Configuration could not be read") from error


def _read_selected(get_config, message_id, body_limit, read) -> tuple[int, str]:
    """Validate a selected ID and body limit, then run read(archive, body_limit) on the read-only view."""
    from ownmail.read_json import MessageParseError, validate_body_limit

    try:
        body_limit = int(body_limit)
        validate_body_limit(body_limit)
    except (TypeError, ValueError) as error:
        return 1, search_error_json("invalid_limit", str(error))
    if not message_id:
        return 1, search_error_json("invalid_id", "Message ID must not be empty")
    try:
        with redirect_stdout(sys.stderr):
            root, config = get_config()
            with open_search_archive(root, config) as archive:
                return 0, read(archive, body_limit)
    except LookupError as error:
        return 1, search_error_json("not_found", str(error))
    except MessageParseError as error:
        return 1, search_error_json("parse_failed", str(error))
    except (SearchUnavailable, OSError, ValueError, sqlite3.Error) as error:
        return 1, search_error_json("unavailable", str(error))
    except KeyboardInterrupt:
        return 130, search_error_json("read_failed", "Read interrupted")
    except Exception as error:
        return 1, search_error_json("read_failed", str(error))


def read_document(get_config, message_id, body_limit) -> tuple[int, str]:
    """Read one selected local message; return an exit status and one JSON document."""
    from ownmail.read_json import read_message_json

    def read(archive, body_limit):
        return read_message_json(archive, message_id, body_limit=body_limit)

    return _read_selected(get_config, message_id, body_limit, read)


def thread_document(get_config, message_id, limit, offset, body_limit) -> tuple[int, str]:
    """Read one page of a selected message's thread; return an exit status and one JSON document."""
    from ownmail.read_json import read_thread_json

    try:
        limit, offset = int(limit), int(offset)
        validate_search_pagination(limit, offset)
    except (TypeError, ValueError) as error:
        return 1, search_error_json("invalid_pagination", str(error))

    def read(archive, body_limit):
        return read_thread_json(archive, message_id, limit=limit, offset=offset, body_limit=body_limit)

    return _read_selected(get_config, message_id, body_limit, read)


def search_document(get_config, query, limit, offset, sort="relevance") -> tuple[int, str]:
    """Search existing read-only indexes; return an exit status and one JSON document."""
    try:
        limit, offset = int(limit), int(offset)
        validate_search_pagination(limit, offset)
    except (TypeError, ValueError) as error:
        return 1, search_error_json("invalid_pagination", str(error))
    parsed = parse_query(query)
    if parsed.has_error():
        return 1, search_error_json("invalid_query", parsed.error)
    try:
        with redirect_stdout(sys.stderr):
            root, config = get_config()
            with open_search_archive(root, config) as archive:
                rows = archive.search(query, limit=limit + 1, offset=offset, sort=sort, tz=search_timezone(config))
                cache = archive.active_cache()
                outdated = archive.db.has_outdated_index() or (cache is not None and cache.db.has_outdated_index())
                return 0, search_results_json(
                    rows, archive.active_infos(), limit=limit, offset=offset, index_outdated=outdated
                )
    except ValueError as error:
        return 1, search_error_json("invalid_query", str(error))
    except SearchStopped as error:
        return 1, search_error_json("search_stopped", str(error))
    except (SearchUnavailable, OSError, sqlite3.Error) as error:
        return 1, search_error_json("unavailable", str(error))
    except KeyboardInterrupt:
        return 130, search_error_json("search_failed", "Search interrupted")
    except Exception as error:
        return 1, search_error_json("search_failed", str(error))
