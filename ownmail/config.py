"""Configuration loading and validation."""

import json
import unicodedata
from collections.abc import Collection
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from ownmail import roles
from ownmail.live import LiveLookupError
from ownmail.providers.imap import GMAIL_IMAP_HOST

# Optional YAML support
try:
    from ownmail.yaml_util import load_yaml

    HAS_YAML = True
except ImportError:
    HAS_YAML = False

DEFAULT_CONFIG_FILENAME = "config.yaml"


def load_config(config_path: Path | None = None, script_dir: Path = None) -> dict[str, Any]:
    """Load configuration from YAML file.

    Search order:
    1. Explicit --config path
    2. ./config.yaml (current working directory)
    3. Script directory config.yaml

    Args:
        config_path: Explicit path to config file
        script_dir: Script directory for fallback search

    Returns:
        Configuration dictionary (empty if no config found)
    """
    search_paths = []

    if config_path:
        search_paths.append(config_path)
    else:
        # Check current working directory first
        search_paths.append(Path.cwd() / DEFAULT_CONFIG_FILENAME)
        # Then script directory
        if script_dir:
            search_paths.append(script_dir / DEFAULT_CONFIG_FILENAME)

    for path in search_paths:
        if path.exists():
            if not HAS_YAML:
                print(f"Found config file {path} but ruamel.yaml is not installed.")
                print("Install with: pip install ruamel.yaml")
                print("Continuing without config file...\n")
                return {}

            config = load_yaml(path)
            print(f"Loaded config from: {path}")
            return config

    return {}


def get_archive_root(config: dict[str, Any], default: Path = None) -> Path:
    """Get archive root directory from config.

    Args:
        config: Configuration dictionary
        default: Default if not specified in config

    Returns:
        Archive root directory path
    """
    # Support both new "archive_root" and legacy "archive_dir"
    if "archive_root" in config:
        return Path(config["archive_root"])
    if "archive_dir" in config:
        return Path(config["archive_dir"])
    return default or Path.cwd() / "archive"


def get_db_dir(config: dict[str, Any]) -> Path | None:
    """Get optional database directory from config.

    When set, the database is stored in this directory instead of archive_root.
    Useful for keeping the database on fast local storage while archiving
    emails to a network or external drive.

    Args:
        config: Configuration dictionary

    Returns:
        Database directory path, or None to use archive_root (default)
    """
    db_dir = config.get("db_dir")
    if db_dir:
        return Path(db_dir)
    return None


def resolve_timezone(name: str | None) -> ZoneInfo | None:
    """Return the time zone with this name, or None (the computer's local zone) if it is empty or invalid."""
    if not name:
        return None
    try:
        return ZoneInfo(name)
    except Exception:
        return None


def search_timezone(config: dict[str, Any]) -> ZoneInfo | None:
    """Return the time zone of dates in searches: the one in which the web reader shows dates."""
    return resolve_timezone((config.get("web") or {}).get("timezone"))


def get_sources(config: dict[str, Any]) -> list[dict[str, Any]]:
    """Get list of source configurations.

    Args:
        config: Full configuration dictionary

    Returns:
        List of source configuration dictionaries
    """
    return config.get("sources", [])


def get_source_by_name(config: dict[str, Any], name: str) -> dict[str, Any] | None:
    """Get a specific source by name.

    Args:
        config: Full configuration dictionary
        name: Source name (e.g., 'gmail_personal')

    Returns:
        Source configuration, or None if not found
    """
    for source in get_sources(config):
        if str(source.get("name")) == str(name):  # YAML reads a name like 2024 as a number
            return source
    return None


def get_source_by_account(config: dict[str, Any], account: str) -> dict[str, Any] | None:
    """Get a specific source by account email.

    Args:
        config: Full configuration dictionary
        account: Email address

    Returns:
        Source configuration, or None if not found
    """
    for source in get_sources(config):
        if source.get("account") == account:
            return source
    return None


def gmail_accounts(config: dict[str, Any]) -> frozenset[str]:
    """Accounts whose stored labels use Gmail's vocabulary.

    Gmail over IMAP counts too: it names system folders under ``[Gmail]/``
    just as the API names them by ID. See ``roles.role_for_label``.

    Args:
        config: Full configuration dictionary

    Returns:
        Account addresses of Gmail API sources and IMAP sources on Gmail's host
    """
    return frozenset(
        source["account"]
        for source in get_sources(config)
        if source.get("account")
        and (
            source.get("type") == "gmail_api"
            or (source.get("type") == "imap" and source.get("host") == GMAIL_IMAP_HOST)
        )
    )


def parse_secret_ref(secret_ref: str) -> dict[str, str]:
    """Parse a secret reference string.

    Formats:
        keychain:<key_name>  -> {"type": "keychain", "key": "<key_name>"}

    Args:
        secret_ref: Secret reference string (e.g., "keychain:gmail_personal_token")

    Returns:
        Dictionary with type and key
    """
    if ":" not in secret_ref:
        raise ValueError("Invalid secret_ref format: expected <type>:<key>")

    ref_type, ref_key = secret_ref.split(":", 1)

    if ref_type == "keychain":
        return {"type": "keychain", "key": ref_key}
    else:
        raise ValueError("Unsupported secret_ref type: expected keychain:<key>")


def active_scope_signature(source_type: str, exclusions: Collection[str] | None) -> str:
    """Identify the provider and exact exclusions used for a live refresh."""
    kind = "gmail_api" if source_type == "gmail" else source_type
    return json.dumps([kind, sorted(set(exclusions or ()))], separators=(",", ":"))


def active_entry_status(config: dict[str, Any], entry: dict) -> str | None:
    """Return why cached mail is outside current Active configuration, if any."""
    source = get_source_by_name(config, entry["source_name"])
    if source is None or source.get("account") != entry["account"]:
        return "This Active source is no longer configured"
    if source.get("active_downloads") is not True:
        return "Active downloads are disabled for this source"
    kind = source.get("type")
    if kind not in ("gmail_api", "imap") or _validate_active_scope(source["name"], source):
        return "Active scope configuration is invalid"
    key = "active_exclude_labels" if kind == "gmail_api" else "active_exclude_folders"
    excluded = set(source.get(key, []))
    if not excluded:
        return None
    scope = set(entry.get("active_scope", entry["labels"]))
    if kind == "imap" and not entry.get("active_scope"):
        from ownmail.providers.live_imap import _locator

        scope.update(entry["labels"])
        try:
            folder, _, _ = _locator(entry["provider_id"])
        except (ValueError, TypeError, LiveLookupError):
            return "Active mail scope could not be verified"
        scope.add(folder)
    if scope & excluded:
        return "This message is excluded from Active downloads"
    return None


CREDENTIAL_STORES = ("keychain", "file")


def validate_credential_store(config: dict[str, Any]) -> list[str]:
    if config.get("credential_store", "keychain") in CREDENTIAL_STORES:
        return []
    return [f"credential_store must be one of: {', '.join(CREDENTIAL_STORES)}"]


def mcp_redirect_hosts(config: dict[str, Any]) -> frozenset[str] | None:
    """Return the hosts to which an MCP client may send the owner back, or None for any host.

    Raises ValueError for a setting that is not a list of host names, so that a mistake never allows every host.
    """
    from ownmail.web_hosts import LOOPBACK_HOSTS, normalize_host

    settings = config.get("mcp")
    if settings is None:
        return None
    if not isinstance(settings, dict):
        raise ValueError("mcp must be a group of settings")
    if "redirect_hosts" not in settings:
        return None
    entries = settings["redirect_hosts"]
    hosts = [isinstance(entry, str) and normalize_host(entry) for entry in entries] if isinstance(entries, list) else []
    if not hosts or not all(hosts):
        raise ValueError("mcp.redirect_hosts must be a nonempty list of host names, such as claude.ai")
    # Without a port, an entry means port 443, but on a loopback name it means every port.
    return frozenset(host if host.rpartition(":")[0] in LOOPBACK_HOSTS else host.removesuffix(":443") for host in hosts)


def validate_config(config: dict[str, Any]) -> list[str]:
    """Validate configuration and return list of errors.

    Args:
        config: Configuration dictionary

    Returns:
        List of error messages (empty if valid)
    """
    errors = []

    if "active_cache_dir" in config and (
        not isinstance(config["active_cache_dir"], str) or not config["active_cache_dir"].strip()
    ):
        errors.append("active_cache_dir must be a nonempty directory path")

    errors += validate_credential_store(config)

    try:
        mcp_redirect_hosts(config)
    except ValueError as e:
        errors.append(str(e))

    # Validate sources
    sources = get_sources(config)
    seen_names = set()

    for i, source in enumerate(sources):
        # Required fields
        if "name" not in source:
            errors.append(f"Source {i + 1}: missing 'name' field")
            continue

        name = source["name"]
        if name in seen_names:
            errors.append(f"Duplicate source name: {name}")
        seen_names.add(name)

        if "type" not in source:
            errors.append(f"Source '{name}': missing 'type' field")

        source_type = source.get("type", "")
        if source_type not in ("gmail_api", "imap"):
            errors.append(f"Source '{name}': unknown type '{source_type}'")

        if "account" not in source:
            errors.append(f"Source '{name}': missing 'account' field")

        # Auth validation
        auth = source.get("auth", {})
        if "secret_ref" not in auth:
            errors.append(f"Source '{name}': missing 'auth.secret_ref'")
        else:
            try:
                parse_secret_ref(auth["secret_ref"])
            except ValueError as e:
                errors.append(f"Source '{name}': {e}")

        errors.extend(_validate_exclude_roles(name, source))
        errors.extend(_validate_exclude_folders(name, source))
        if "active_downloads" in source and type(source["active_downloads"]) is not bool:
            errors.append(f"Source '{name}': active_downloads must be true or false")
        if "allow_cleanup" in source:
            if source_type != "imap":
                errors.append(f"Source '{name}': allow_cleanup is only supported for imap; use authorize-cleanup")
            elif type(source["allow_cleanup"]) is not bool:
                errors.append(f"Source '{name}': allow_cleanup must be true or false")
        if "max_message_mb" in source:
            limit = source["max_message_mb"]
            if source_type != "imap":
                errors.append(f"Source '{name}': max_message_mb is only supported for imap")
            elif isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
                errors.append(f"Source '{name}': max_message_mb must be a whole number of at least 1")
        errors.extend(_validate_active_scope(name, source))
        if "exclude_labels" in source:
            labels = source["exclude_labels"]
            if not isinstance(labels, list) or any(not isinstance(label, str) or not label.strip() for label in labels):
                errors.append(f"Source '{name}': exclude_labels must be a list of nonempty names")

        # IMAP requires host
        if source_type == "imap":
            if "host" not in source:
                errors.append(f"Source '{name}': IMAP requires 'host' field")

    return errors


def _validate_active_scope(name: str, source: dict[str, Any]) -> list[str]:
    errors = []
    for key, kind in (("active_exclude_folders", "imap"), ("active_exclude_labels", "gmail_api")):
        if key not in source:
            continue
        if source.get("type") != kind:
            errors.append(f"Source '{name}': {key} is only supported for {kind}")
        values = source[key]
        if not isinstance(values, list) or any(not isinstance(value, str) or not value.strip() for value in values):
            errors.append(f"Source '{name}': {key} must be a list of nonempty names")
            continue
        if any(any(unicodedata.category(character) == "Cc" for character in value) for value in values):
            errors.append(f"Source '{name}': {key} cannot contain control characters")
        if kind == "gmail_api" and any('"' in value or "\\" in value for value in values):
            errors.append(f"Source '{name}': {key} cannot contain quotes or backslashes")
    return errors


def _validate_exclude_folders(name: str, source: dict[str, Any]) -> list[str]:
    """Refuse an entry that YAML changed, because it would name no folder and the folder would not be excluded."""
    entries = source.get("exclude_folders")
    if entries is None:
        return []
    if not isinstance(entries, list):
        return [f"Source '{name}': exclude_folders must be a list of folder names"]
    errors = []
    for number, entry in enumerate(entries, 1):
        # A plain int has the text that was written. 0123 and 1_000 have types of their own in ruamel.yaml.
        if isinstance(entry, str) or type(entry) is int:
            continue
        errors.append(
            f"Source '{name}': exclude_folders entry {number} is not text: YAML reads it as {entry}. "
            "Put the folder name in quotes"
        )
    return errors


def _validate_exclude_roles(name: str, source: dict[str, Any]) -> list[str]:
    """Check a source's ``exclude_roles`` against the roles it may name.

    Every rejection is spelled out rather than reported as "unknown value",
    because the three ways to get this wrong need three different answers.
    Listing ``trash`` in particular has to say that it is already excluded —
    silently accepting it would leave the reader believing that removing it
    again would let trash into the archive.
    """
    configured = source.get("exclude_roles")
    if configured is None:
        return []

    if not isinstance(configured, list):
        return [f"Source '{name}': 'exclude_roles' must be a list of role names"]

    errors = []
    for role in configured:
        if role in roles.CONFIGURABLE_EXCLUDE_ROLES:
            continue
        if role in roles.FIXED_EXCLUDE_ROLES:
            errors.append(
                f"Source '{name}': '{role}' is always excluded and cannot be configured — "
                f"remove it from 'exclude_roles'"
            )
        else:
            allowed = ", ".join(sorted(roles.CONFIGURABLE_EXCLUDE_ROLES))
            errors.append(f"Source '{name}': '{role}' is not an excludable role (choose from: {allowed})")
    return errors
