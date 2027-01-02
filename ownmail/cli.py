"""Command-line interface for ownmail."""

import argparse
import sys
import time
from contextlib import closing, nullcontext
from pathlib import Path

from keyring.errors import NoKeyringError

from ownmail import __version__, roles
from ownmail.archive import EmailArchive
from ownmail.config import (
    get_archive_root,
    get_db_dir,
    get_source_by_name,
    get_sources,
    load_config,
    search_timezone,
    validate_config,
    validate_credential_store,
)
from ownmail.credential_file import STORE_ERRORS, use_credential_file
from ownmail.database import is_locked
from ownmail.download_lock import DownloadInProgress, DownloadLock
from ownmail.download_progress import DownloadProgress
from ownmail.file_access import UnsafeConfigError
from ownmail.keychain import KeychainStorage, PasswordNotForServer, host_name
from ownmail.live import LiveLookupError
from ownmail.providers.base import ConnectionLost
from ownmail.providers.gmail import GmailProvider
from ownmail.providers.imap import DEFAULT_PORT, GMAIL_IMAP_HOST, connect, disconnect, discover_role_folders
from ownmail.query import parse_query
from ownmail.search_limit import SearchStopped
from ownmail.terminal import printable

# Default locations
SCRIPT_DIR = Path(__file__).parent.absolute()
DEFAULT_ARCHIVE_DIR = SCRIPT_DIR.parent / "archive"

# Template for new config.yaml with commented options
_CONFIG_TEMPLATE = """\
# ownmail configuration
# See README.md for all options.

{archive_root}
# Store the database separately from the archive (optional).
# Useful when archiving to a slow/external drive but wanting fast search.
# db_dir: /path/to/fast/local/storage

sources:
{sources}

# Web UI settings (used by 'ownmail serve')
# web:
#   port: 8080              # Default: 8080
#   allowed_hosts:           # Names and addresses browsers use (default: loopback only)
#     - 192.0.2.10
#   allowed_origins:         # Browser origins behind an HTTPS proxy (a page's own origin is always accepted)
#     - https://mail.example
#   page_size: 50            # Emails per search page (default: 50)
#   block_images: true       # Block remote content by default (default: true)
#   trusted_senders:         # Load remote content from these senders after a DMARC pass
#     - sender@example.com
"""


def cmd_setup(
    keychain: KeychainStorage,
    config: dict,
    config_path: Path | None,
    source_name: str = None,
    method: str | None = None,
) -> None:
    """Set up email source credentials.

    Supports two methods:
    - imap (default): App Password via IMAP. Simple setup, works with Gmail and others.
    - oauth: Gmail API with OAuth. More complex setup, but scoped to read-only.
    """
    print("\n" + "=" * 50)
    print("ownmail - Setup")
    print("=" * 50 + "\n")

    # If --method not specified, ask user
    if not method:
        print("Choose a setup method:\n")
        print("  [1] IMAP with App Password (recommended)")
        print("      Works with Gmail, Outlook, Fastmail, and any IMAP server.")
        print("      For Gmail: generate an App Password in your Google Account.")
        print()
        print("  [2] Gmail API with OAuth")
        print("      Faster (batch downloads), read-only scope, native Gmail labels.")
        print("      Requires creating a Google Cloud project (~15 min one-time setup).")
        print()

        choice = input("Your choice [1]: ").strip()
        if choice == "2":
            method = "oauth"
        else:
            method = "imap"

    if method == "imap":
        _setup_imap(keychain, config, config_path, source_name)
    else:
        _setup_oauth(keychain, config, config_path, source_name)


def cmd_setup_web() -> bool:
    """Install or refresh the web interface's sanitizer dependencies, then check that it starts.

    ownmail serve never runs npm, so this is the step that provisions them.
    """
    from ownmail.sanitizer import HtmlSanitizer

    print("\nSetting up the web interface's HTML sanitizer...")
    sanitizer = HtmlSanitizer()
    try:
        sanitizer.start(install=True)
        if not sanitizer.available:
            print("❌ The HTML sanitizer is not ready, so ownmail serve may refuse to start.")
            for line in sanitizer.error.splitlines():
                print(f"   {line}")
            return False
    finally:
        sanitizer.stop()
    print("✓ HTML sanitizer ready for ownmail serve")
    return True


def _update_or_create_config(
    config: dict,
    config_path: Path | None,
    source_name: str,
    source_snippet: str,
) -> None:
    """Update existing config or create a new one with the source.

    Args:
        config: Current loaded config dict
        config_path: Path to existing config file, or None
        source_name: Name of the source being added
        source_snippet: YAML snippet for the source (indented, starts with '  - name:')
    """
    from ownmail.yaml_util import load_yaml, save_yaml

    existing_source = get_source_by_name(config, source_name)

    if existing_source:
        print(f"\n✓ Source '{source_name}' already exists in config.")
        return

    if config_path and config_path.exists():
        # Load config with ruamel.yaml to preserve formatting/comments
        data = load_yaml(config_path)
        if "sources" not in data:
            data["sources"] = []

        # Parse the source snippet into a dict
        from io import StringIO

        parsed = load_yaml(StringIO(f"sources:\n{source_snippet}"))
        new_source = parsed["sources"][0]

        data["sources"].append(new_source)

        print(f"\n  Adding source to {config_path}...")
        save_yaml(data, config_path)
        print(f"✓ Added source '{source_name}' to {config_path}")
    else:
        # Create new config file — ask for archive root
        default_archive = Path.cwd() / "archive"
        archive_input = input(f"\nWhere to store emails [{default_archive}]: ").strip()
        if archive_input:
            archive_path = Path(archive_input).resolve()
        else:
            archive_path = default_archive.resolve()

        archive_root_line = f"archive_root: {archive_path}"

        new_path = config_path or (Path.cwd() / "config.yaml")
        content = _CONFIG_TEMPLATE.format(
            archive_root=archive_root_line,
            sources=source_snippet,
        )
        new_path.touch(mode=0o600)  # It names accounts and the archive's location
        new_path.write_text(content)
        print(f"\n✓ Created {new_path}")


_FILTER_SNIPPET = """\
    # Downloads use incremental archiving and exclude_roles filters by default.
    # Enable a separate Active cache for inbox, drafts, and unconfirmed mail:
    # active_downloads: true
    # Trash and spam stay excluded. See config.example.yaml for scope options.
"""


def _report_skipped_folders(excluded_folders: list[str]) -> None:
    """Show which of this server's folders the default filter skips.

    Informational, not configuration. The names are worth showing because
    every server spells them differently and the role matching is invisible
    when it works — but naming them in ``exclude_folders`` would be the wrong
    lesson, since the roles are excluded whether or not they appear there.
    """
    if excluded_folders:
        print("\n  Skipped by default: " + printable(", ".join(excluded_folders)))


def _setup_imap(
    keychain: KeychainStorage,
    config: dict,
    config_path: Path | None,
    source_name: str = None,
) -> None:
    """Set up IMAP with App Password."""
    print("─" * 50)
    print("IMAP Setup")
    print("─" * 50 + "\n")

    # Get email address
    account_email = input("Email address: ").strip()
    if not account_email:
        print("❌ Error: Email address required")
        sys.exit(1)

    configured = [
        source
        for source in get_sources(config)
        if source.get("type") == "imap" and source.get("account") == account_email
    ]
    hosts = [host_name(source.get("host", GMAIL_IMAP_HOST)) for source in configured]

    # Detect Gmail
    is_gmail = account_email.endswith(("@gmail.com", "@googlemail.com"))
    if is_gmail and any(host != GMAIL_IMAP_HOST for host in hosts):
        print(f"\n  The configuration names {printable(', '.join(hosts))} for this account.")
        is_gmail = False

    if is_gmail:
        host = GMAIL_IMAP_HOST
        print(f"\n  Detected Gmail — using {host}")
        print()
        print("  To create a Gmail App Password:")
        print("  1. Go to https://myaccount.google.com/apppasswords")
        print("     (2-Step Verification must be enabled first)")
        print("  2. Enter a name (e.g., 'ownmail') and click Create")
        print("  3. Copy the 16-character password shown")
        print()
        print("  If you see 'The setting you are looking for is not available':")
        print("  → Enable 2-Step Verification first, then try again")
        print("  → For Google Workspace accounts, your admin may have disabled")
        print("    App Passwords — use 'ownmail setup --method oauth' instead")
        print()
    else:
        host = input("IMAP server hostname: ").strip()
        if not host:
            print("❌ Error: IMAP hostname required")
            sys.exit(1)
        print()

    # A password is saved for one port too, so use the one that downloads use
    matches = {
        str(source.get("port", DEFAULT_PORT)): source
        for source, name in zip(configured, hosts, strict=True)
        if name == host_name(host)
    }
    existing = next(iter(matches.values()), {})
    if len(matches) > 1:
        existing = matches.get(input(f"IMAP port ({' or '.join(matches)}): ").strip())
        if existing is None:
            print("❌ Error: Enter one of these ports")
            sys.exit(1)
    port = existing.get("port", DEFAULT_PORT)

    # Get password
    import getpass

    password = getpass.getpass("App Password (hidden): ").strip()
    if not password:
        print("❌ Error: Password required")
        sys.exit(1)

    # Test connection
    print("\nTesting connection...", end="", flush=True)
    import imaplib

    excluded_folders = []
    conn = None
    try:
        conn = connect(host, port)
        conn.login(account_email, password)
        # Ask the server which folders carry the excluded roles while we're
        # connected — the SPECIAL-USE flags aren't available any other time.
        excluded_folders = discover_role_folders(conn, roles.DEFAULT_EXCLUDE_ROLES)
        print(" ✓ Connected successfully!")
        _report_skipped_folders(excluded_folders)
    except imaplib.IMAP4.error as e:
        error_msg = str(e)
        print(" ✗ Failed!")
        if is_gmail:
            print("\n  Possible causes:")
            print("  • App Password is incorrect (check for typos, remove spaces)")
            print("  • 2-Step Verification is not enabled")
            print("  • IMAP is disabled in Gmail settings (Settings → See all settings → Forwarding and POP/IMAP)")
        else:
            print(f"\n  Error: {printable(error_msg, multiline=True)}")
        sys.exit(1)
    except Exception as e:
        print(f" ✗ Failed: {printable(e, multiline=True)}")
        sys.exit(1)
    finally:
        if conn:
            disconnect(conn)

    # Save password to keychain
    keychain.save_imap_password(account_email, password, host, port)
    print(f"✓ Password saved for {account_email} on {host}")

    # Get source name
    if not source_name:
        default_name = existing.get("name", account_email)
        source_name = input(f"\nSource name [{default_name}]: ").strip() or default_name

    # Generate config snippet
    port_line = f"    port: {port}\n" if port != DEFAULT_PORT else ""
    source_snippet = f"""\
  - name: {source_name}
    type: imap
    host: {host}
{port_line}    account: {account_email}
{_FILTER_SNIPPET}"""

    _update_or_create_config(config, config_path, source_name, source_snippet)

    print("\n✓ Setup complete!")
    print(f"  Run 'ownmail download --source {source_name}' to start downloading.")


def _setup_oauth(
    keychain: KeychainStorage,
    config: dict,
    config_path: Path | None,
    source_name: str = None,
) -> None:
    """Set up Gmail API with OAuth (advanced)."""
    print("─" * 50)
    print("Gmail API + OAuth Setup")
    print("─" * 50 + "\n")

    print("This method uses the Gmail API with OAuth, which provides:")
    print("  • Read-only scope (narrower than App Password)")
    print("  • Faster batch downloads via Gmail API")
    print("  • Native Gmail labels (not just folder mapping)")
    print()
    print("Requirements:")
    print("  1. A Google Cloud project with the Gmail API enabled")
    print("  2. OAuth 2.0 desktop credentials (JSON file)")
    print()
    print("Steps to create credentials:")
    print("  1. Go to https://console.cloud.google.com/")
    print("  2. Create a new project (or select existing)")
    print("  3. APIs & Services → Library → search 'Gmail API' → Enable")
    print("  4. APIs & Services → Credentials → Create Credentials → OAuth client ID")
    print("  5. Application type: Desktop app → Create")
    print("  6. Download the JSON file")
    print()

    # Check if client credentials already exist
    has_client_creds = keychain.has_client_credentials("gmail")

    if not has_client_creds:
        # Ask user how to provide credentials
        try:
            file_path = input("Path to credentials JSON file (or press Enter to paste): ").strip()
        except EOFError:
            print("\n❌ Error: No input received")
            sys.exit(1)

        if file_path:
            creds_path = Path(file_path)
            if not creds_path.exists():
                print(f"❌ Error: File not found: {creds_path}")
                sys.exit(1)

            with open(creds_path) as f:
                credentials_json = f.read()

            print(f"  You can now delete: {creds_path}")
        else:
            print("\nPaste your OAuth client credentials JSON below.")
            print("(The JSON from step 6 above)")
            print("\nPaste the entire JSON content, then press Enter twice:\n")

            lines = []
            empty_count = 0
            while empty_count < 2:
                try:
                    line = input()
                    if line == "":
                        empty_count += 1
                    else:
                        empty_count = 0
                        lines.append(line)
                except EOFError:
                    break

            if not lines:
                print("❌ Error: No input received")
                sys.exit(1)

            credentials_json = "\n".join(lines)

        try:
            keychain.save_client_credentials("gmail", credentials_json)
        except ValueError as e:
            print(f"❌ Error: {e}")
            sys.exit(1)

        print("✓ OAuth client credentials saved")
        print()

    # Now set up an account
    print("Add a Gmail account to download:\n")

    account_email = input("Gmail address: ").strip()
    if not account_email:
        print("❌ Error: Email address required")
        sys.exit(1)

    if not source_name:
        default_name = account_email
        source_name = input(f"Source name [{default_name}]: ").strip() or default_name

    existing_token = keychain.load_gmail_token(account_email)
    if existing_token:
        print(f"\n✓ OAuth token already exists for {account_email}")
    else:
        print(f"\nAuthenticating {account_email}...")
        print("A browser window will open for you to authorize access.\n")

        from ownmail.providers.gmail import GmailProvider

        provider = GmailProvider(account=account_email, keychain=keychain)
        provider.authenticate()

    source_snippet = f"""\
  - name: {source_name}
    type: gmail_api
    account: {account_email}
    include_labels: true
{_FILTER_SNIPPET}"""

    _update_or_create_config(config, config_path, source_name, source_snippet)

    print("\n✓ Setup complete!")
    print(f"  Run 'ownmail download --source {source_name}' to start downloading.")


def cmd_download(
    archive: EmailArchive,
    config: dict,
    source_name: str | None = None,
    since: str | None = None,
    until: str | None = None,
    verbose: bool = False,
    progress: DownloadProgress | None = None,
) -> bool:
    """Run download for one or all sources.

    Args:
        archive: EmailArchive instance
        config: Configuration dictionary
        source_name: Specific source to download (None = all)
        since: Only download emails after this date (YYYY-MM-DD)
        until: Only download emails before this date (YYYY-MM-DD)
        verbose: Show detailed progress output
        progress: Optional reporter for web download status

    Returns:
        Whether all requested sources finished without errors or interruption.
    """
    print("\n" + "=" * 50)
    print("ownmail - Download")
    print("=" * 50 + "\n")

    sources = get_sources(config)
    keychain = archive.keychain

    if not sources:
        # No sources configured - use legacy single-account mode
        print("No sources configured in config.yaml.")
        print("Run 'ownmail setup' first, then add sources to config.yaml")
        if progress:
            progress.fail("setup")
        sys.exit(1)

    # Filter to specific source if requested
    if source_name:
        source = get_source_by_name(config, source_name)
        if not source:
            print(f"❌ Error: Source '{source_name}' not found in config")
            if progress:
                progress.fail("setup")
            sys.exit(1)
        sources = [source]

    # Auto-expire old trash
    try:
        expired = archive.auto_expire_trash(days=30)
        if expired > 0:
            print(f"🗑️ Auto-expired {expired} email(s) from trash\n", flush=True)
    except Exception as error:  # Don't prevent the download
        print(f"⚠️ Could not finish deleting expired mail from trash: {printable(error)}\n", flush=True)

    total_downloaded = 0
    total_errors = 0
    interrupted = False
    skipped_source = False
    progress_options = {"progress": progress} if progress else {}

    try:
        for source in sources:
            name = source["name"]
            source_type = source["type"]
            account = source["account"]
            if progress:
                progress.set_phase("starting", name)

            print(f"Source: {name} ({account})")

            if source_type == "gmail_api":
                # Create provider
                if verbose:
                    print("[verbose] Creating Gmail provider...", flush=True)
                provider = GmailProvider(
                    account=account,
                    keychain=keychain,
                    include_labels=source.get("include_labels", True),
                    source_name=name,
                    exclude_roles=source.get("exclude_roles"),
                    active_exclude_labels=source.get("active_exclude_labels"),
                )

                # Authenticate
                if verbose:
                    print("[verbose] Authenticating...", flush=True)
                if progress:
                    progress.set_phase("authenticating")
                provider.authenticate()

                # Get email count (fast query)
                if verbose:
                    print("[verbose] Getting email count...", flush=True)
                email_count = archive.db.get_email_count(account)
                print(f"Archive location: {archive.archive_dir}", flush=True)
                print(f"Previously downloaded: {email_count:,} emails", flush=True)

                # Show date filter if specified
                if since or until:
                    date_range = []
                    if since:
                        date_range.append(f"from {since}")
                    if until:
                        date_range.append(f"until {until}")
                    print(f"Date filter: {' '.join(date_range)}", flush=True)

                # Run download
                if verbose:
                    print("[verbose] Starting download...", flush=True)
                result = archive.backup(
                    provider,
                    since=since,
                    until=until,
                    verbose=verbose,
                    active_downloads=source.get("active_downloads", False),
                    **progress_options,
                )

                # Print summary
                total = archive.db.get_email_count(account)
                print("\n" + "-" * 50)
                if result["interrupted"]:
                    print("Download Paused!")
                    print(f"  Downloaded: {result['success_count']} emails")
                    print("\n  Run 'download' again to resume.")
                else:
                    print("Download Complete!")
                    print(f"  Downloaded: {result['success_count']} emails")
                if result["error_count"] > 0:
                    print(f"  Errors: {result['error_count']}")
                print(f"  Total archived: {total:,} emails")
                print("-" * 50 + "\n")

            elif source_type == "imap":
                from ownmail.providers.imap import MAX_MESSAGE_MB, ImapProvider

                host = source.get("host", "imap.gmail.com")
                port = source.get("port", 993)
                exclude_folders = source.get("exclude_folders")

                provider = ImapProvider(
                    account=account,
                    keychain=keychain,
                    host=host,
                    port=port,
                    exclude_folders=exclude_folders,
                    source_name=name,
                    exclude_roles=source.get("exclude_roles"),
                    active_exclude_folders=source.get("active_exclude_folders"),
                    max_message_mb=source.get("max_message_mb", MAX_MESSAGE_MB),
                )

                if progress:
                    progress.set_phase("authenticating")
                try:
                    provider.authenticate()

                    email_count = archive.db.get_email_count(account)
                    print(f"Archive location: {archive.archive_dir}", flush=True)
                    print(f"Previously downloaded: {email_count:,} emails", flush=True)

                    if since or until:
                        date_range = []
                        if since:
                            date_range.append(f"from {since}")
                        if until:
                            date_range.append(f"until {until}")
                        print(f"Date filter: {' '.join(date_range)}", flush=True)

                    result = archive.backup(
                        provider,
                        since=since,
                        until=until,
                        verbose=verbose,
                        active_downloads=source.get("active_downloads", False),
                        **progress_options,
                    )
                except (ConnectionLost, PasswordNotForServer) as e:
                    print(f"❌ Error: {printable(e)}\n")
                    total_errors += 1
                    if progress:
                        if source.get("active_downloads"):
                            progress.set_active_complete(False)
                        progress.fail_exception(e, errors=1)
                    continue
                finally:
                    provider.close()

                total = archive.db.get_email_count(account)
                print("\n" + "-" * 50)
                if result["interrupted"]:
                    print("Download Paused!")
                    print(f"  Downloaded: {result['success_count']} emails")
                    print("\n  Run 'download' again to resume.")
                else:
                    print("Download Complete!")
                    print(f"  Downloaded: {result['success_count']} emails")
                if result["error_count"] > 0:
                    print(f"  Errors: {result['error_count']}")
                print(f"  Total archived: {total:,} emails")
                print("-" * 50 + "\n")

            else:
                print(f"  Unknown source type: {source_type}")
                skipped_source = True
                if progress:
                    progress.fail("setup")
                continue

            total_downloaded += result["success_count"]
            total_errors += result["error_count"]
            interrupted = interrupted or result["interrupted"]
            if progress:
                if result["interrupted"]:
                    progress.fail("interrupted")
                progress.flush()
            if result["interrupted"]:
                break
    finally:
        archive.refresh_threads()

    print("\n" + "=" * 50)
    print("Overall Download Summary")
    print(f"  Downloaded: {total_downloaded:,} emails")
    print(f"  Errors: {total_errors:,}")
    print(f"  Total archived: {archive.db.get_email_count():,} emails")
    if interrupted:
        print("\n  Download interrupted.")
        print("  Run 'download' again to resume.")
    print("=" * 50 + "\n")
    return total_errors == 0 and not interrupted and not skipped_source and not (progress and progress.errors)


def cmd_authorize_cleanup(config: dict, source_name: str) -> bool:
    """Request separate Gmail cleanup consent for an existing source."""
    source = get_source_by_name(config, source_name)
    if source is None:
        print(f"Error: Source '{source_name}' not found in config")
        return False
    if source.get("type") != "gmail_api":
        print("Error: Cleanup authorization requires a configured Gmail API source.")
        if source.get("type") == "imap":
            print(f"  An IMAP source needs allow_cleanup: true in the config: '{source_name}'")
        return False
    print(f"Cleanup authorization: {source['name']} ({source['account']})", flush=True)
    print(
        "This requests permission to read and modify Gmail mail and send messages. "
        "Ownmail uses cleanup access to verify and move eligible server copies to Trash.",
        flush=True,
    )
    try:
        provider = GmailProvider(account=source["account"], keychain=KeychainStorage(), source_name=source["name"])
        provider.authorize_cleanup()
    except LiveLookupError as error:
        print(f"Error: {printable(error, multiline=True)}")
        return False
    except STORE_ERRORS:
        raise
    except Exception:
        print("Error: Cleanup authorization failed. Check the connection and retry authorize-cleanup.")
        return False
    print(f"Cleanup authorization saved for source '{source_name}'.")
    return True


def _connect_imap_for_cleanup(source: dict, *, apply: bool):
    """Sign in to an IMAP source that cleanup supports; print the reason on failure."""
    from ownmail.providers.imap import ImapProvider

    allowed = source.get("allow_cleanup") is True
    if apply and not allowed:
        print(f"Error: To let cleanup move mail of source '{source['name']}', set allow_cleanup: true in the config.")
        return None
    # exclude_folders only marks messages here. Cleanup still sees every folder, because one that
    # downloads skip can hold a linked message.
    provider = ImapProvider(
        account=source["account"],
        keychain=KeychainStorage(),
        host=source["host"],
        port=source.get("port", 993),
        source_name=source["name"],
        exclude_folders=source.get("exclude_folders"),
        allow_cleanup=apply and allowed,
    )
    try:
        provider.authenticate()
        provider.verify_cleanup_account()
    except STORE_ERRORS:
        provider.close()
        raise
    except Exception as error:
        provider.close()
        known = isinstance(error, (LiveLookupError, ConnectionLost, RuntimeError))
        print(f"Error: {printable(error, multiline=True) if known else 'The IMAP server could not be checked.'}")
        return None
    return provider


def _connect_for_cleanup(source: dict, *, apply: bool = False):
    """Sign in without opening cleanup consent; print the reason on failure."""
    if source["type"] == "imap":
        return _connect_imap_for_cleanup(source, apply=apply)
    try:
        provider = GmailProvider(
            account=source["account"],
            keychain=KeychainStorage(),
            include_labels=source.get("include_labels", True),
            source_name=source["name"],
            exclude_roles=source.get("exclude_roles"),
        )
        if apply:
            provider.authenticate_cleanup()
        else:
            provider.authenticate()
    except LiveLookupError as error:
        print(f"Error: {printable(error, multiline=True)}")
        return None
    except STORE_ERRORS:
        raise
    except Exception:
        print("Error: Cleanup authentication failed. Check the connection and stored authorization, then retry.")
        return None
    return provider


def cmd_prepare_cleanup(archive_root: Path, config: dict, source_name: str) -> bool:
    """Confirm older owned copies against the server without changing messages, labels or the index."""
    source = get_source_by_name(config, source_name)
    if source is None:
        print(f"Error: Source '{source_name}' not found in config")
        return False
    if not archive_root.is_dir():
        print(f"Error: Archive directory does not exist: {archive_root}")
        return False

    from ownmail.cleanup_prepare import prepare_cleanup

    print(f"\nPrepare cleanup: {source['name']} ({source['account']})", flush=True)
    # Labels that new captures leave out must still not be lost with the server copy
    provider = _connect_for_cleanup({**source, "include_labels": True})
    if provider is None:
        return False
    print("(Press Ctrl-C to stop - progress is saved, you can resume anytime)", flush=True)
    last_progress = time.monotonic()

    def report(email_id, status, reason, summary):
        nonlocal last_progress
        if reason:
            print(f"  {status}: {email_id or 'archive'}: {printable(reason)}", flush=True)
        if time.monotonic() - last_progress >= 10:
            last_progress = time.monotonic()
            print(f"  Checked {summary['checked']}, confirmed {summary['confirmed']}...", flush=True)

    with closing(provider):
        result = prepare_cleanup(
            archive_root,
            source,
            provider,
            report=report,
            db_path=(get_db_dir(config) or archive_root.resolve()) / "ownmail.db",
        )
    print("\nPrepare cleanup summary:")
    print(f"  Checked: {result['checked']}")
    print(f"  Confirmed now: {result['confirmed']}")
    print(f"  Already confirmed: {result['ready']}")
    print(f"  Held: {result['held']}")
    print(f"  Errors: {result['errors']}")
    if result["interrupted"] or result["errors"]:
        print("Run prepare-cleanup again to check the remaining messages.")
    return not result["errors"] and not result["interrupted"]


def cmd_cleanup(archive_root: Path, config: dict, source_name: str, *, apply: bool = False) -> bool:
    """Preview or apply server cleanup without initializing the archive."""
    source = get_source_by_name(config, source_name)
    if source is None:
        print(f"Error: Source '{source_name}' not found in config")
        return False
    if not archive_root.is_dir():
        print(f"Error: Archive directory does not exist: {archive_root}")
        return False

    from ownmail.cleanup import run_cleanup

    mode = "apply" if apply else "preview"
    print(f"\nCleanup {mode}: {source['name']} ({source['account']})", flush=True)
    provider = _connect_for_cleanup(source, apply=apply)
    if provider is None:
        return False

    def report(event):
        detail = f": {event['reason']}" if event.get("reason") else ""
        target = event["email_id"] or "archive"
        print(
            f"  {event['status']}: {target}{printable(detail)}; checked {event.get('checked_at') or 'unknown'}",
            flush=True,
        )

    with closing(provider):
        result = run_cleanup(
            archive_root,
            source,
            provider,
            apply=apply,
            report=report,
            db_path=(get_db_dir(config) or archive_root.resolve()) / "ownmail.db",
        )
    print(f"\nCleanup {mode} summary:")
    print(f"  Checked: {result['checked']}")
    print(f"  Eligible: {result['eligible']}")
    print(f"  Held: {result['held']}")
    print(f"  Moved to server Trash: {result['trashed']}")
    print(f"  Errors: {result['errors']}")
    if result["interrupted"]:
        print("Cleanup interrupted. Run cleanup again to recheck remaining candidates.")
    elif result["errors"]:
        print("Run cleanup again to retry after resolving the reported errors.")
    return not result["errors"] and not result["interrupted"]


def cmd_export(archive: EmailArchive, output: Path, query: str = "", export_format: str = "mbox") -> bool:
    """Export matching owned messages to a new mbox file or PDF directory."""
    try:
        if export_format == "pdf":
            from ownmail.pdf_export import export_pdf

            exported, skipped, undated = export_pdf(archive, output, query)
        else:
            from ownmail.export import export_mbox

            exported, skipped, undated = export_mbox(archive, output, query)
    except (OSError, ValueError) as error:
        print(f"Export failed: {printable(error, multiline=True)}")
        return False
    print(f"Exported {exported} message(s) to {output}")
    if undated:
        print(f"Left out {undated} message(s) without a date")
    if skipped:
        print(f"Skipped {len(skipped)} unreadable message(s):")
        for email_id, reason in skipped:
            print(f"  {email_id}: {printable(reason)}")
    return not skipped


def _print_outdated_index_notice(archive: EmailArchive) -> None:
    if archive.db.has_outdated_index():
        print(
            "Note: an older version of ownmail wrote the search index, so some searches miss mail. "
            "Run 'ownmail rebuild' to index all mail again.\n"
        )


def cmd_search(archive: EmailArchive, query: str, limit: int = 50) -> None:
    """Search cached Active and archived messages."""
    print(f"\nSearching for: {query}\n")

    # A parse error comes back from search() as zero rows, which looks like
    # "nothing matched" rather than "that query is malformed".
    parsed = parse_query(query)
    if parsed.has_error():
        print(f"Invalid search: {parsed.error}")
        return
    _print_outdated_index_notice(archive)

    try:
        results = archive.search(query, limit=limit, tz=search_timezone(archive.config))
    except SearchStopped as e:
        print(e)
        return

    if not results:
        print("No results found.")
        return

    print(f"Found {len(results)} results:\n")

    active_info = archive.active_infos()
    for msg_id, filename, subject, sender, date_str, snippet, _has_attachments in results:
        print(f"  {printable(date_str or '(no date)')}")
        if info := active_info.get(msg_id):
            state = "Archived; Active server copy" if info["archived"] else "Active (server-owned)"
            freshness = "" if info["complete"] else "; refresh incomplete, server state unconfirmed"
            print(f"  {state}; last checked: {info.get('checked_at') or 'unknown'}{freshness}")
        print(f"  From: {printable(sender)}")
        print(f"  Subject: {printable(subject)}")
        print(f"  {printable(snippet)}")
        print(f"  File: {printable(filename)}")
        print()


def cmd_read_json(args) -> int:
    """Read one selected local message as JSON, with no initializer or provider."""
    from ownmail.json_reads import read_config, read_document

    status, document = read_document(
        lambda: read_config(args.config, args.archive_root), args.message_id, args.body_limit
    )
    print(document)
    return status


def cmd_search_json(args) -> int:
    """Return one bounded JSON result/error document without opening writable data."""
    from ownmail.json_reads import read_config, search_document

    status, document = search_document(
        lambda: read_config(args.config, args.archive_root), args.query, args.limit, args.offset
    )
    print(document)
    return status


def cmd_stats(archive: EmailArchive, config: dict, source_name: str | None = None) -> None:
    """Show archive statistics."""
    print("\n" + "=" * 50)
    print("ownmail - Statistics")
    print("=" * 50 + "\n")

    print(f"Archive location: {archive.archive_dir}")

    # Show per-source stats
    sources = get_sources(config)
    if sources:
        for source in sources:
            name = source["name"]
            account = source["account"]
            stats = archive.db.get_stats(account)
            print(f"\n{name} ({account}):")
            print(f"  Total emails: {stats['total_emails']}")
            if stats["oldest_backup"]:
                print(f"  Oldest backup: {stats['oldest_backup']}")
            if stats["newest_backup"]:
                print(f"  Newest backup: {stats['newest_backup']}")
    else:
        stats = archive.db.get_stats()
        print(f"Total emails: {stats['total_emails']}")
        print(f"Indexed for search: {stats['indexed_emails']}")

    trash_count = archive.db.get_trash_count()
    if trash_count > 0:
        print(f"\nTrash: {trash_count} email(s)")


def cmd_sources_list(config: dict) -> None:
    """List configured sources."""
    sources = get_sources(config)

    if not sources:
        print("\nNo sources configured.")
        print("Run 'ownmail setup' and add sources to config.yaml")
        return

    print("\nConfigured sources:")
    for source in sources:
        name = source.get("name", "(unnamed)")
        source_type = source.get("type", "?")
        account = source.get("account", "?")
        print(f"  - {name}: {source_type} ({account})")


def cmd_trash(archive: EmailArchive, empty: bool = False, expire: bool = False) -> None:
    """View or manage trashed emails."""
    if empty:
        count = archive.empty_trash(expired_only=False)
        print(f"🗑️ Permanently deleted {count} email(s) from trash")
        return

    if expire:
        count = archive.auto_expire_trash(days=30)
        print(f"🗑️ Expired {count} email(s) from trash (>30 days)")
        return

    # List trashed emails
    rows = archive.db.get_trashed_emails(limit=50)
    trash_count = archive.db.get_trash_count()

    if not rows:
        print("\nTrash is empty")
        return

    print(f"\nTrash ({trash_count} email(s)):")
    print("-" * 70)
    for row in rows:
        email_id, filename, subject, sender, date_str, snippet, trashed_at, original_filename, has_attachments = row
        subject = subject or "(No subject)"
        sender = sender or "(Unknown)"
        print(f"  {trashed_at[:10]}  {printable(sender[:25]):<25}  {printable(subject[:40])}")

    if trash_count > 50:
        print(f"\n  ... and {trash_count - 50} more")
    print("\nUse --empty to permanently delete all, or --expire to delete >30 days old")


def cmd_reset_sync(archive: EmailArchive, config: dict, source_name: str | None = None) -> None:
    """Reset sync state to force a full re-sync.

    Args:
        archive: EmailArchive instance
        config: Configuration dictionary
        source_name: Specific source to reset (None = all)
    """
    print("\n" + "=" * 50)
    print("ownmail - Reset Sync State")
    print("=" * 50 + "\n")

    sources = get_sources(config)

    if source_name:
        source = get_source_by_name(config, source_name)
        if not source:
            print(f"❌ Error: Source '{source_name}' not found in config")
            sys.exit(1)
        sources = [source]

    if not sources:
        print("No sources configured.")
        return

    for source in sources:
        account = source["account"]
        source_type = source.get("type", "gmail_api")
        sync_key = "sync_state" if source_type == "imap" else "history_id"
        if source_type == "imap":
            archive.keep_uid_validity(account)
        archive.db.delete_sync_state(account, sync_key)
        print(f"✓ Reset sync state for {account}")

    print("Next download will do a full sync (checking all messages).")
    print("Already downloaded emails will be skipped.")


def _web_sign_in(args, web_config: dict, archive_root: Path, config: dict):
    """Return the web interface's sign-in, or None where neither the option nor the config names a host."""
    if args.sign_in_host is None and "sign_in_host" not in web_config:
        return None
    try:
        from ownmail.web_sign_in import SignIn
    except ModuleNotFoundError as error:
        if (error.name or "").partition(".")[0] not in {"waitress", "webauthn"}:
            raise
        print("Sign-in needs an optional extra: pip install 'ownmail[sign-in]'", file=sys.stderr)
        sys.exit(1)
    from ownmail.mcp_passkeys import PasskeyStore

    host = web_config.get("sign_in_host") if args.sign_in_host is None else args.sign_in_host
    try:
        # An empty setting is an error, because serving without sign-in would open the archive.
        return SignIn(host if isinstance(host, str) else "", PasskeyStore(archive_root, config))
    except ValueError as error:
        print(f"Invalid sign-in host. {error}", file=sys.stderr)
        sys.exit(1)


def main():
    """Main entry point."""
    parser = argparse.ArgumentParser(
        prog="ownmail",
        description="ownmail - Own your mail. Download and search your emails locally.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=f"""
Version: {__version__}

Examples:
  %(prog)s setup                           First-time credential setup
  %(prog)s setup --web                     Install or refresh web interface dependencies
  %(prog)s download                        Download new emails
  %(prog)s download --source gmail_personal  Download specific source
  %(prog)s search "invoice from:amazon"   Search emails
  %(prog)s stats                           Show statistics
  %(prog)s sources list                    List configured sources
  %(prog)s import ~/exports/tuta           Import externally-sourced .eml files
  %(prog)s scan                            Register untracked .eml files in the archive
        """,
    )

    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )

    parser.add_argument(
        "--config",
        type=Path,
        help="Path to config file (default: ./config.yaml)",
    )

    parser.add_argument(
        "--archive-root",
        type=Path,
        dest="archive_root",
        help=argparse.SUPPRESS,
    )

    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Show detailed progress output",
    )

    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    # Helper: add global options to a subparser so they work in any position
    def _add_global_opts(sub):
        sub.add_argument("-v", "--verbose", action="store_true", default=argparse.SUPPRESS, help=argparse.SUPPRESS)

    # setup command
    setup_parser = subparsers.add_parser(
        "setup",
        help="Set up email source credentials and web interface dependencies",
        description=(
            "Set up credentials for downloading emails. Supports IMAP with App Passwords (recommended) "
            "or Gmail API with OAuth. Then install or refresh the web interface's HTML sanitizer "
            "dependencies through npm; ownmail serve never installs them."
        ),
    )
    setup_mode = setup_parser.add_mutually_exclusive_group()
    setup_mode.add_argument(
        "--method",
        choices=["imap", "oauth"],
        help="Setup method: 'imap' (App Password, default) or 'oauth' (Gmail API)",
    )
    setup_mode.add_argument(
        "--web",
        action="store_true",
        help="Only install or refresh the web interface's sanitizer dependencies, without credential setup",
    )
    _add_global_opts(setup_parser)

    # download command
    download_parser = subparsers.add_parser(
        "download",
        help="Download new emails",
        description="Download new emails and index them for search.",
    )
    download_parser.add_argument("--source", type=str, help="Source name to operate on (default: all sources)")
    download_parser.add_argument("--progress-file", type=Path, help=argparse.SUPPRESS)
    download_parser.add_argument(
        "--since",
        type=str,
        help="Only download emails after this date (YYYY-MM-DD)",
    )
    download_parser.add_argument(
        "--until",
        type=str,
        help="Only download emails before this date (YYYY-MM-DD)",
    )
    _add_global_opts(download_parser)

    authorize_cleanup_parser = subparsers.add_parser(
        "authorize-cleanup",
        help="Authorize separate Gmail cleanup access",
        description=(
            "Open explicit Gmail consent for a configured Gmail API source. The gmail.modify scope "
            "permits mailbox changes and sending; ownmail uses this access for verified server Trash moves. "
            "The cleanup credential is stored separately from read-only download access."
        ),
    )
    authorize_cleanup_parser.add_argument("--source", required=True, help="Configured Gmail API source name")
    _add_global_opts(authorize_cleanup_parser)

    prepare_cleanup_parser = subparsers.add_parser(
        "prepare-cleanup",
        help="Confirm older copies for server cleanup",
        description=(
            "Read archived messages that have no record of a complete capture from the server again. "
            "When the contents match and no label is missing locally, record that beside the archived "
            "message so that cleanup can consider it. This changes no message, label or server "
            "mail; for the Gmail API it uses the read-only login."
        ),
    )
    prepare_cleanup_parser.add_argument("--source", required=True, help="Configured source name")
    _add_global_opts(prepare_cleanup_parser)

    cleanup_parser = subparsers.add_parser(
        "cleanup",
        help="Preview optional server cleanup",
        description=(
            "Check archived copies and current server activity. Preview is the default; "
            "--apply moves eligible messages to server Trash. For the Gmail API it uses the separate "
            "credential from authorize-cleanup and never opens consent automatically; an IMAP "
            "source needs allow_cleanup: true in the config."
        ),
    )
    cleanup_parser.add_argument("--source", required=True, help="Configured source name to check")
    cleanup_parser.add_argument("--apply", action="store_true", help="Move verified eligible messages to server Trash")
    _add_global_opts(cleanup_parser)

    # search command
    search_parser = subparsers.add_parser(
        "search",
        help="Search archived emails",
        description="Full-text search across all downloaded emails.",
    )
    search_parser.add_argument("query", help="Search query")
    search_parser.add_argument("--limit", default=50, help="Maximum results (JSON: 1–500, default: 50)")
    search_parser.add_argument("--json", action="store_true", help="Emit bounded JSON using existing read-only indexes")
    search_parser.add_argument("--offset", default=0, help="JSON result offset (nonnegative, default: 0)")
    _add_global_opts(search_parser)

    read_parser = subparsers.add_parser(
        "read",
        help="Read a local message by search ID as bounded JSON",
        description="Decode an archived or cached Active message without modifying local data or contacting servers.",
    )
    read_parser.add_argument("message_id", help="Exact ID returned by JSON search")
    read_parser.add_argument(
        "--body-limit", default=20000, help="Maximum body text characters (1–100000, default: 20000)"
    )
    _add_global_opts(read_parser)

    render_parser = subparsers.add_parser("render", help="Render a standalone EML as HTML without opening an archive")
    render_parser.add_argument("file", type=Path, nargs="?", help="Original EML file (defaults to stdin)")
    render_parser.add_argument("--load-images", action="store_true", help="Allow the browser to load remote images")
    render_parser.add_argument("--image-toggle-url", help="Query URL for the viewer's Load or Block images link")

    # export command
    export_parser = subparsers.add_parser(
        "export",
        help="Export archived messages as mbox or PDF",
        description=(
            "Export owned archive messages using existing search syntax and its Trash/date exclusions. "
            "Active-only cached messages are excluded. Mbox preserves original headers and attachments. "
            "PDF creates one document per message in a new directory, with an attachment inventory. "
            "PDF requires an available optional Playwright/Chromium renderer; no tooling is installed automatically. "
            "Existing output files, directories and symlinks are never overwritten."
        ),
    )
    export_parser.add_argument(
        "--format", choices=["mbox", "pdf"], default="mbox", help="Export format (default: mbox)"
    )
    export_parser.add_argument(
        "--output", type=Path, required=True, help="New mbox file or PDF directory; its parent directory must exist"
    )
    export_parser.add_argument(
        "--query",
        default="",
        help="Existing search query; use --query=-term for leading negation (default: all ordinary archive matches)",
    )
    _add_global_opts(export_parser)

    # stats command
    stats_parser = subparsers.add_parser(
        "stats",
        help="Show archive statistics",
    )
    stats_parser.add_argument("--source", type=str, help="Source name to show stats for (default: all sources)")
    _add_global_opts(stats_parser)

    # rebuild command
    rebuild_parser = subparsers.add_parser(
        "rebuild",
        help="Rebuild the search index and populate metadata",
        description="Rebuild the full-text search index from email files.",
    )
    rebuild_parser.add_argument("--file", type=Path, help="Index only this specific .eml file")
    rebuild_parser.add_argument(
        "--pattern", type=str, help="Index only files whose path matches this pattern (e.g., '2024/09/*')"
    )
    rebuild_parser.add_argument("--force", "-f", action="store_true", help="Rebuild all, even if indexed")
    rebuild_parser.add_argument("--debug", action="store_true", help="Show timing debug info")
    rebuild_parser.add_argument(
        "--index-only", action="store_true", help="Only rebuild the search index (skip date population)"
    )
    rebuild_parser.add_argument("--date-only", action="store_true", help="Only populate email dates (skip indexing)")
    rebuild_parser.add_argument(
        "--sidecars-only",
        action="store_true",
        help="Only reconcile label sidecar files with the DB (sidecar wins on divergence)",
    )
    rebuild_parser.add_argument(
        "--threads-only",
        action="store_true",
        help="Only backfill thread grouping inputs from email files and regroup; honors --file and --pattern. "
        "An interrupted run resumes when run again, except that --force starts over on every run",
    )
    _add_global_opts(rebuild_parser)

    # verify command
    verify_parser = subparsers.add_parser(
        "verify",
        help="Verify archive integrity (files, hashes, database)",
        description="Check file integrity, detect orphans, and validate database health.",
    )
    verify_parser.add_argument(
        "--fix",
        action="store_true",
        help="Fix issues: update moved paths, remove stale entries, and delete duplicate mail files",
    )
    _add_global_opts(verify_parser)

    # sync-check command
    sync_check_parser = subparsers.add_parser(
        "sync-check",
        help="Compare local archive with server to find missing emails",
        description="Compare your local archive with what's on the server. Shows emails that exist on the server but haven't been downloaded yet, and local emails that were deleted from the server.",
    )
    sync_check_parser.add_argument("--source", type=str, help="Source name to check (default: all sources)")
    _add_global_opts(sync_check_parser)

    # reset-sync command
    reset_sync_parser = subparsers.add_parser(
        "reset-sync",
        help="Reset sync state to force full re-download",
        description="Clear the sync state for all sources, forcing the next download to do a full sync.",
    )
    reset_sync_parser.add_argument("--source", type=str, help="Source name to reset (default: all sources)")
    _add_global_opts(reset_sync_parser)

    # update-labels command
    update_labels_parser = subparsers.add_parser(
        "update-labels",
        help="Backfill labels for archived emails that have none",
        description=(
            "Backfill labels for already-downloaded emails that have none. "
            "Emails that already carry labels are left alone, and an existing "
            "label sidecar is restored rather than overwritten — after capture, "
            "the archive's labels are authoritative, not the server's."
        ),
    )
    update_labels_parser.add_argument("--source", type=str, help="Source name to update (default: all sources)")
    _add_global_opts(update_labels_parser)

    # relabel command
    relabel_parser = subparsers.add_parser(
        "relabel",
        help="Re-derive IMAP folder labels for messages already archived",
        description=(
            "Rescan an IMAP source's folders and repair the labels on messages already "
            "in the archive, without re-downloading anything. Fixes archives whose "
            "cross-folder membership was flattened to a single folder at capture. "
            "Reports what it would change; writes nothing without --apply."
        ),
    )
    relabel_parser.add_argument("--source", type=str, help="Source name to relabel (default: every IMAP source)")
    relabel_parser.add_argument(
        "--strategy",
        choices=["union", "server"],
        default="union",
        help=(
            "union (default): add folders the archive is missing, never remove — "
            "cannot overwrite the archive's own labels. "
            "server: make labels exactly what the server reports now, dropping any it "
            "no longer has, including ones added locally. "
            "It keeps the labels of folders that it could not check."
        ),
    )
    relabel_parser.add_argument("--apply", action="store_true", help="Write the changes (default: report only)")
    _add_global_opts(relabel_parser)

    # reconcile command
    reconcile_parser = subparsers.add_parser(
        "reconcile",
        help="Find archived mail the current download filter would now reject",
        description=(
            "Sweep the archive against each source's configured download filter and "
            "report the mail it would no longer admit — mail archived before ownmail "
            "could recognize a trash folder, or before you added a folder to "
            "'exclude_folders'. Mail with only an old Inbox or Drafts label is counted "
            "and never moved, and mail with a real label stays too. Reports only; --apply moves "
            "the mail under 'Would move' to ownmail's bin, where you can restore it for 30 days."
        ),
    )
    reconcile_parser.add_argument(
        "--apply", action="store_true", help="Move the reported emails to ownmail's bin (default: report only)"
    )
    _add_global_opts(reconcile_parser)

    # list-unknown command
    unknown_parser = subparsers.add_parser(
        "list-unknown",
        help="List emails with unparseable dates",
        description="Show emails that couldn't have their date extracted.",
    )
    _add_global_opts(unknown_parser)

    # serve command
    serve_parser = subparsers.add_parser(
        "serve",
        help="Start web interface",
        description="Start a local web server to browse and search emails.",
    )
    serve_parser.add_argument("--archive-dir", type=Path, help=argparse.SUPPRESS)
    serve_parser.add_argument("--host", type=str, default="127.0.0.1", help="Host to bind to (default: 127.0.0.1)")
    serve_parser.add_argument("--port", type=int, default=8080, help="Port to listen on (default: 8080)")
    serve_parser.add_argument(
        "--allowed-host",
        action="append",
        metavar="HOST",
        help="Accept requests addressed to this host name or address; repeat for more. "
        "Replaces web.allowed_hosts (default: localhost, 127.0.0.1 and [::1])",
    )
    serve_parser.add_argument(
        "--allowed-origin",
        action="append",
        metavar="ORIGIN",
        help="Also accept changes from pages at this origin, such as https://mail.example behind an HTTPS proxy; "
        "repeat for more. Replaces web.allowed_origins (a page's own origin is always accepted)",
    )
    serve_parser.add_argument(
        "--sign-in-host",
        metavar="HOST",
        help="Require a passkey and accept browsers only at this HTTPS name, such as mail.example, through a proxy on "
        "this computer (needs ownmail[sign-in]). Overrides web.sign_in_host",
    )
    serve_parser.add_argument("--debug", action="store_true", help="Enable debug mode")
    serve_parser.add_argument(
        "--reload", action="store_true", help="Reload on Python source changes without enabling the debugger"
    )
    serve_parser.add_argument("--block-images", action="store_true", help=argparse.SUPPRESS)
    serve_parser.add_argument("--no-browser", action="store_true", help="Don't open a browser window automatically")
    _add_global_opts(serve_parser)

    mcp_parser = subparsers.add_parser(
        "mcp", help="Read-only MCP server for AI clients (needs ownmail[mcp])", description="Serve read-only MCP tools."
    )
    mcp_sub = mcp_parser.add_subparsers(dest="mcp_command")
    mcp_serve_parser = mcp_sub.add_parser("serve", help="Serve /mcp over Streamable HTTP")
    mcp_serve_parser.add_argument(
        "--host", default="127.0.0.1", help="Host to bind to; only loopback without --public-url (default: 127.0.0.1)"
    )
    mcp_serve_parser.add_argument("--port", type=int, default=8081, help="Port to listen on (default: 8081)")
    mcp_serve_parser.add_argument(
        "--public-url",
        metavar="URL",
        help="Require OAuth and accept clients at this HTTPS address, such as https://mail.example",
    )
    _add_global_opts(mcp_serve_parser)
    approve = mcp_sub.add_parser("approve", help="Confirm the code on the approval page, before the passkey step")
    approve.add_argument("code", help="Code from the page, such as ABCD-EFGH-IJKL")
    mcp_sub.add_parser("clients", help="List approved clients with their IDs, approval time and last use")
    revoke = mcp_sub.add_parser("revoke", help="End the access of one client, or of every client without an ID")
    revoke.add_argument("id", nargs="?", type=int, help="ID from ownmail mcp clients (default: every client)")
    # The web interface and the MCP server share one store, so either command manages every passkey.
    for parent in (subparsers, mcp_sub):
        passkey_parser = parent.add_parser(
            "passkey", help="Manage passkeys for the web interface and the MCP server on this computer"
        )
        passkeys = passkey_parser.add_subparsers(dest="passkey_command", required=True)
        enroll = passkeys.add_parser("enroll", help="Show a single-use link in the terminal")
        enroll.add_argument("--host", required=True, help="HTTPS hostname and optional port, such as mail.example")
        enroll.add_argument("--label", required=True, help="Name for the passkey")
        passkeys.add_parser("list", help="List enrolled passkeys")
        remove = passkeys.add_parser("remove", help="Remove a passkey by ID, which ends its web sessions")
        remove.add_argument("id", type=int)
        reset = passkeys.add_parser("reset", help="Remove all passkeys, enrollment links and web sessions")
        reset.add_argument("--yes", action="store_true", help="Confirm removal")

    # sources command
    sources_parser = subparsers.add_parser(
        "sources",
        help="Manage email sources",
    )
    sources_sub = sources_parser.add_subparsers(dest="sources_cmd")
    sources_sub.add_parser("list", help="List configured sources")
    _add_global_opts(sources_parser)

    trash_parser = subparsers.add_parser(
        "trash",
        help="View and manage trashed emails",
    )
    trash_parser.add_argument("--empty", action="store_true", help="Empty all trash")
    trash_parser.add_argument("--expire", action="store_true", help="Delete only expired trash (>30 days)")
    _add_global_opts(trash_parser)

    # import command
    import_parser = subparsers.add_parser(
        "import",
        help="Import external .eml files into the archive",
        description="Recursively import .eml files (e.g. exports from Tuta, Thunderbird) into the archive.",
    )
    import_parser.add_argument("path", type=Path, help="File or directory of .eml files to import")
    import_parser.add_argument(
        "--account", type=str, help="Associate imported emails with this account (default: From header of each email)"
    )
    import_parser.add_argument(
        "--move", action="store_true", help="Delete source files after a successful import (default: copy)"
    )
    import_parser.add_argument("--dry-run", action="store_true", help="Show what would be imported without doing it")
    _add_global_opts(import_parser)

    # scan command
    scan_parser = subparsers.add_parser(
        "scan",
        help="Register untracked .eml files already in the archive dir",
        description="Detect .eml files present in the archive directory but not tracked in the database, and register them in place.",
    )
    scan_parser.add_argument(
        "--account", type=str, help="Associate registered emails with this account (default: From header of each email)"
    )
    scan_parser.add_argument("--dry-run", action="store_true", help="Show what would be registered without doing it")
    _add_global_opts(scan_parser)

    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        sys.exit(1)

    if args.command == "read":
        status = cmd_read_json(args)
        if status:
            sys.exit(status)
        return

    if args.command == "passkey" or (
        args.command == "mcp" and args.mcp_command in ("passkey", "approve", "clients", "revoke")
    ):
        from ownmail.mcp_passkeys import run_store_command

        status = run_store_command(args)
        if status:
            sys.exit(status)
        return

    if args.command == "mcp":
        try:
            from ownmail import mcp_server
        except ModuleNotFoundError as error:
            if (error.name or "").partition(".")[0] not in {"mcp", "webauthn"}:
                raise
            print("The MCP server needs an optional extra: pip install 'ownmail[mcp]'", file=sys.stderr)
            sys.exit(1)
        if args.mcp_command == "serve":
            status = mcp_server.serve(args.host, args.port, args.config, args.archive_root, args.public_url)
        else:
            mcp_parser.print_help()
            sys.exit(1)
        if status:
            sys.exit(status)
        return

    if args.command == "render":
        from ownmail.message_render import render_eml

        try:
            raw = args.file.read_bytes() if args.file else sys.stdin.buffer.read()
            document = render_eml(raw, load_images=args.load_images, image_toggle_url=args.image_toggle_url)
            sys.stdout.buffer.write(document.encode("utf-8"))
        except (OSError, ValueError) as error:
            print(f"Could not render message: {printable(error, multiline=True)}", file=sys.stderr)
            sys.exit(1)
        return

    if args.command == "search":
        if args.json:
            status = cmd_search_json(args)
            if status:
                sys.exit(status)
            return
        try:
            args.limit = int(args.limit)
        except ValueError:
            parser.error("argument --limit: expected an integer")
        if args.offset != 0:
            parser.error("--offset requires --json")

    progress = DownloadProgress(args.progress_file) if args.command == "download" and args.progress_file else None
    operation = "config"
    try:
        if args.command == "setup" and args.web:
            operation = None
            if not cmd_setup_web():
                sys.exit(1)
            return

        # Load config
        config = load_config(args.config, SCRIPT_DIR)

        # Setup may still complete the rest of the config
        errors = validate_credential_store(config) if args.command == "setup" else validate_config(config)
        if errors:
            print("❌ Configuration errors:")
            for error in errors:
                print(f"   - {error}")
            if progress:
                progress.fail("config")
            sys.exit(1)

        if config.get("credential_store") == "file":
            use_credential_file()

        # Determine config file path for potential updates
        config_path = args.config.resolve() if args.config else None
        if not config_path:
            # Check default locations
            cwd_config = Path.cwd() / "config.yaml"
            if cwd_config.exists():
                config_path = cwd_config
            elif (SCRIPT_DIR / "config.yaml").exists():
                config_path = SCRIPT_DIR / "config.yaml"

        # Determine archive_root
        if args.archive_root:
            archive_root = args.archive_root
        else:
            archive_root = get_archive_root(config, DEFAULT_ARCHIVE_DIR)

        operation = None
        if args.command == "setup":
            keychain = KeychainStorage()
            keychain.check_available()
            cmd_setup(keychain, config, config_path, method=getattr(args, "method", None))
            if not cmd_setup_web():
                sys.exit(1)

        elif args.command == "sources":
            if args.sources_cmd == "list":
                cmd_sources_list(config)
            else:
                sources_parser.print_help()

        elif args.command == "authorize-cleanup":
            if not cmd_authorize_cleanup(config, args.source):
                sys.exit(1)

        elif args.command == "prepare-cleanup":
            if not cmd_prepare_cleanup(archive_root, config, args.source):
                sys.exit(1)

        elif args.command == "cleanup":
            if not cmd_cleanup(archive_root, config, args.source, apply=args.apply):
                sys.exit(1)

        elif args.command == "download":
            operation = "archive"
            archive_root.mkdir(
                mode=0o700, parents=True, exist_ok=True
            )  # The lock would create it with the default mode
            with DownloadLock(archive_root):
                archive = EmailArchive(archive_root, config)
                operation = None
                progress_options = {"progress": progress} if progress else {}
                if not cmd_download(
                    archive, config, args.source, args.since, args.until, args.verbose, **progress_options
                ):
                    sys.exit(1)

        elif args.command == "scan":
            from ownmail.commands import cmd_scan

            archive_root.mkdir(mode=0o700, parents=True, exist_ok=True)  # As for a download
            # A download can replace the entry that scan just made, or save its message twice
            with nullcontext() if args.dry_run else DownloadLock(archive_root):
                cmd_scan(EmailArchive(archive_root, config), args.account, args.dry_run)

        else:
            archive = EmailArchive(archive_root, config)

            if args.command == "search":
                cmd_search(archive, args.query, limit=args.limit)
            elif args.command == "export":
                if not cmd_export(archive, args.output, args.query, export_format=args.format):
                    sys.exit(1)
            elif args.command == "stats":
                cmd_stats(archive, config, args.source)
            elif args.command == "rebuild":
                from ownmail.commands import cmd_rebuild

                only = None
                if args.date_only:
                    only = "dates"
                elif args.index_only:
                    only = "index"
                elif args.sidecars_only:
                    only = "sidecars"
                elif args.threads_only:
                    only = "threads"
                cmd_rebuild(archive, args.file, args.pattern, args.force, args.debug, only)
            elif args.command == "verify":
                from ownmail.commands import cmd_verify

                # A download can replace the copy that --fix is about to keep
                with DownloadLock(archive_root) if args.fix else nullcontext():
                    cmd_verify(archive, args.fix, args.verbose)
            elif args.command == "sync-check":
                from ownmail.commands import cmd_sync_check

                cmd_sync_check(archive, args.source, args.verbose)
            elif args.command == "reset-sync":
                cmd_reset_sync(archive, config, args.source)
            elif args.command == "update-labels":
                from ownmail.commands import cmd_update_labels

                cmd_update_labels(archive, args.source)
            elif args.command == "relabel":
                from ownmail.commands import cmd_relabel

                cmd_relabel(archive, args.source, args.strategy, args.apply)
            elif args.command == "reconcile":
                from ownmail.commands import cmd_reconcile

                cmd_reconcile(archive, args.apply, args.verbose)
            elif args.command == "list-unknown":
                from ownmail.commands import cmd_list_unknown

                cmd_list_unknown(archive, args.verbose)
            elif args.command == "trash":
                cmd_trash(archive, args.empty, args.expire)
            elif args.command == "import":
                from ownmail.commands import cmd_import

                cmd_import(archive, args.path, args.account, args.move, args.dry_run)
            elif args.command == "serve":
                from ownmail.web import run_server
                from ownmail.web_downloads import web_section

                # serve can use its own archive-dir or fall back to global
                serve_archive_root = args.archive_dir if args.archive_dir else archive_root
                serve_archive = EmailArchive(serve_archive_root, config)
                # Get web config from config.yaml, CLI args override
                web_config = web_section(config)
                block_images = args.block_images or web_config.get("block_images", True)
                page_size = web_config.get("page_size", 20)
                trusted_senders = web_config.get("trusted_senders", [])
                date_format = web_config.get("date_format")  # e.g., "%Y-%m-%d" or "%m/%d"
                detail_date_format = web_config.get("detail_date_format")
                auto_scale = web_config.get("auto_scale", True)
                conversations = web_config.get("conversations", True)
                brand_name = web_config.get("brand_name", "ownmail")
                display_timezone = web_config.get("timezone")
                allowed_hosts = args.allowed_host or web_config.get("allowed_hosts")
                allowed_origins = args.allowed_origin or web_config.get("allowed_origins")
                sign_in = _web_sign_in(args, web_config, serve_archive_root, config)
                _print_outdated_index_notice(serve_archive)
                run_server(
                    serve_archive,
                    args.host,
                    args.port,
                    args.debug,
                    args.verbose,
                    block_images,
                    page_size,
                    trusted_senders,
                    config_path,
                    date_format,
                    auto_scale,
                    brand_name,
                    display_timezone,
                    detail_date_format,
                    open_browser=not args.no_browser,
                    reload=args.reload,
                    allowed_hosts=allowed_hosts,
                    allowed_origins=allowed_origins,
                    conversations=conversations,
                    sign_in=sign_in,
                )

    except NoKeyringError as e:
        if progress:
            progress.fail_exception(e, context=operation)
        print("\n❌ Error: This system has no keychain where ownmail can store credentials.")
        print("   To store them in an encrypted file, add 'credential_store: file' to config.yaml.")
        print("   See 'Servers without a keychain' in docs/setup.md.")
        sys.exit(1)
    except UnsafeConfigError as e:
        if progress:
            progress.fail("config")
        print(f"❌ Error: {printable(e)}")
        sys.exit(1)
    except DownloadInProgress as e:
        if progress:
            progress.fail("busy")
        print(f"\n{e}")
        sys.exit(75)
    except KeyboardInterrupt:
        if progress:
            progress.fail("interrupted")
        print("\n\nOperation interrupted by user.")
        sys.exit(1)
    except SystemExit as e:
        if progress and e.code and not progress.failure_reason:
            progress.fail("failed")
        raise
    except Exception as e:
        if operation == "config" and progress is None:
            raise
        if progress:
            progress.fail_exception(e, context=operation)
        if is_locked(e):
            print("\n❌ Error: Another command is writing to the archive database.")
            print("   Run this command again when the other one has finished.")
        else:
            print(f"\n❌ Error: {printable(e, multiline=True)}")
        if args.verbose:
            raise
        sys.exit(1)
    finally:
        if progress:
            progress.finish()


if __name__ == "__main__":
    main()
