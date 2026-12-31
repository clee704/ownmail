"""Select pytest files for a local change or pre-push range. Run from the repository root."""

import argparse
import os
import re
import subprocess
from pathlib import Path

FULL = ("full", ["pytest", "--cov=ownmail", "-q", "-n", "auto", "--dist", "loadfile"])
SMOKE = {"tests/test_parser.py", "tests/test_config.py"}
# Leave shared infrastructure, storage, account access and security boundaries on the full gate.
IMPACT = {
    "ownmail/query.py": "query filter_groups exact_quotes joined_words boolean_search search_recall search_timezone search_json active_search conversations search_text",
    "ownmail/search_text.py": "search_text exact_quotes joined_words search_recall active_search boolean_search spelling",
    "ownmail/spelling.py": "spelling exact_quotes joined_words search_recall search_text",
    "ownmail/active_search.py": "active_search exact_quotes active_web active_cache conversations search_recall spelling owned_lookup",
    "ownmail/conversations.py": "conversations conversation_lists active_search search_recall",
    "ownmail/parser.py": "body_charset legacy_charset raw_header_bytes unknown_charset attachment_text fixtures integration message_render hostile_mail",
    "ownmail/legacy_charset.py": "legacy_charset body_charset windows1252 undeclared_korean_utf8 undeclared_western",
    "ownmail/charsets.py": "legacy_charset body_charset windows1252 unknown_charset encoding_audit",
    "ownmail/terminal.py": "terminal cli download_progress",
    "ownmail/download_progress.py": "download_progress download_progress_integration download_cli download_ui",
    "ownmail/static/style.css": "ui_shell list_density list_selection reader_navigation reader_scroll reader_spacing download_ui label_editor",
    "ownmail/static/app-shell.js": "ui_shell home_screen_recovery loading_navigation sender_navigation",
    "ownmail/static/email-reader.js": "reader_navigation reader_scroll reader_privacy image_blocking message_actions",
    "ownmail/static/result-state.js": "message_actions loading_navigation reader_navigation conversation_lists home_screen_recovery",
    "ownmail/static/downloads.js": "download_ui web_downloads csrf_browser",
    "ownmail/static/conversations.js": "conversation_lists list_selection loading_navigation list_refresh",
    "ownmail/static/list-refresh.js": "list_refresh conversation_lists csrf_browser",
    "ownmail/static/label-editor.js": "label_editor label_routes csrf_browser message_actions",
    "ownmail/static/message-actions.js": "message_actions reader_navigation csrf_browser conversation_lists list_refresh",
    "ownmail/static/message-print.js": "message_print_isolation message_frame_isolation",
    "ownmail/static/email-contrast.js": "email_contrast reader_body_style reader_fonts",
    "ownmail/static/email-fit.js": "message_frame_sizing reader_scroll reader_spacing",
    "ownmail/static/app-preferences.js": "list_density ui_shell home_screen_recovery",
    "ownmail/templates/_email_list.html": "web list_density list_selection conversation_lists sender_navigation list_refresh",
    "ownmail/templates/_message_row.html": "web list_density list_selection conversation_lists sender_navigation list_refresh",
    "ownmail/templates/_list_selection.html": "list_selection conversation_lists message_actions list_refresh",
    "ownmail/templates/_search_field.html": "ui_shell loading_navigation sender_navigation web",
    "ownmail/templates/search.html": "web ui_shell loading_navigation conversation_lists list_selection spelling list_refresh",
    "ownmail/templates/help.html": "web ui_shell database",
    "ownmail/templates/pdf.html": "pdf_export pdf_export_cli message_print_isolation",
    # A test runs the search examples of the README.
    "README.md": "database",
}


def git_paths(*args: str) -> set[str]:
    """Preserve spaces and newlines in Git paths."""
    data = subprocess.check_output(["git", *args, "-z", "--"])
    return set(os.fsdecode(data).split("\0")) - {""}


def changes(base: str | None, tip: str) -> set[str]:
    """Keep opposite edits in different layers from cancelling each other."""
    diff = ("diff", "--name-only", "--no-renames")
    paths = git_paths(*diff, base, tip) if base else set()
    paths.update(git_paths(*diff, "--cached", tip))
    paths.update(git_paths(*diff))
    paths.update(git_paths("ls-files", "--others", "--exclude-standard"))
    return paths


def shared_helpers(tests: set[str]) -> bool:
    """Some test modules export fixtures or helpers used throughout the suite."""
    for test in tests:
        # Ignore file paths in example commands, but include relative and multiline imports.
        pattern = rf"(^|[^[:alnum:]_/]){Path(test).stem}([^[:alnum:]_]|$)"
        result = subprocess.run(["git", "grep", "--untracked", "-qE", pattern, "--", "tests/test_*.py", f":!{test}"])
        if result.returncode != 1:
            return True
    return False


def focused(tier: str, tests: set[str]) -> tuple[str, list[str]]:
    """Use the parallel file selection supported by shared workers."""
    return tier, ["pytest", "-q", "-n", "3", "--dist", "loadfile", *sorted(tests)]


def select_tests(paths: set[str]) -> tuple[str, list[str]]:
    """Use the full suite if any change falls outside the tested mapping."""
    tests = set()
    sources = set()
    for path in paths:
        if path in IMPACT:
            sources.add(path)
        elif path.startswith(("docs/", "backlog/")) or ("/" not in path and path.endswith(".md")):
            continue
        elif re.fullmatch(r"tests/test_\w+\.py", path) and path != "tests/test_scan_outgoing.py":
            tests.add(path)
        else:
            return FULL
        if not Path(path).is_file() or Path(path).is_symlink():
            return FULL
    if not sources and not tests:
        return "no test changes", []
    if len(sources) > 2 or len(tests) > 5 or (tests and shared_helpers(tests)):
        return FULL
    if sources:
        tests.update(SMOKE)
        for path in sources:
            tests.update(f"tests/test_{name}.py" for name in IMPACT[path].split())
    return focused("impact" if sources else "focused", tests)


def plan(args: argparse.Namespace) -> tuple[str, list[str]]:
    """Missing push refs include fresh repositories and explicit all-files checks."""
    if args.full:
        return FULL
    if args.smoke:
        return focused("smoke", SMOKE)
    base, tip = args.since, "HEAD"
    if args.hook:
        base = os.environ.get("PRE_COMMIT_FROM_REF")
        tip = os.environ.get("PRE_COMMIT_TO_REF")
        if not base or not tip or os.environ.get("PRE_COMMIT_REMOTE_BRANCH", "").startswith("refs/tags/"):
            return FULL
    try:
        return select_tests(changes(base, tip))
    except (subprocess.CalledProcessError, OSError) as error:
        print(f"Cannot determine affected tests ({error}). Running full coverage.")
        return FULL


def main() -> int:
    """Print the selected tier and propagate any test failure."""
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--hook", action="store_true", help="use the pre-commit push range")
    mode.add_argument("--since", help="include committed changes since this revision")
    mode.add_argument("--smoke", action="store_true", help="test parsing and configuration")
    mode.add_argument("--full", action="store_true", help="run the coverage gate")
    parser.add_argument("--dry-run", action="store_true", help="print the command without running it")
    args = parser.parse_args()
    tier, command = plan(args)
    print(f"{tier} {' '.join(command)}".rstrip(), flush=True)
    return subprocess.call(command) if command and not args.dry_run else 0


if __name__ == "__main__":
    raise SystemExit(main())
