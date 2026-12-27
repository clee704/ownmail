#!/usr/bin/env python3
"""Scan content that is about to be published for secrets and personal data.

Runs Gitleaks with .gitleaks.toml on what Git tracks and never on ignored files.
Findings name the rule and the location; the matched value is not printed.

Usage:
    python scripts/scan_outgoing.py --tree              # tracked files, as staged
    python scripts/scan_outgoing.py --staged            # pre-commit hook
    python scripts/scan_outgoing.py --message FILE      # commit-msg hook
    python scripts/scan_outgoing.py --range OLD..NEW    # commits and messages
    python scripts/scan_outgoing.py --push              # pre-push hook
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

CONFIG = Path(__file__).resolve().parent.parent / ".gitleaks.toml"
FOUND = 3


def git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, encoding="utf-8", errors="replace").stdout


def gitleaks(*args: str, cwd: str | None = None) -> list[str]:
    """Run one Gitleaks scan and return a line per finding without its value."""
    options = ["--config", str(CONFIG), "--redact", "--ignore-gitleaks-allow", "--no-banner", "--log-level", "error"]
    report = ["--exit-code", str(FOUND), "--report-format", "json", "--report-path", "-"]
    result = subprocess.run(["gitleaks", *args, *options, *report], cwd=cwd, stdout=subprocess.PIPE)
    if result.returncode not in (0, FOUND):
        raise SystemExit(f"gitleaks failed with status {result.returncode}")
    lines = []
    for item in json.loads(result.stdout):
        commit = f" (commit {item['Commit'][:12]})" if item["Commit"] else ""
        lines.append(f"{item['File']}:{item['StartLine']}: {item['RuleID']}{commit}")
    return lines


def scan_messages(messages: dict[str, str]) -> list[str]:
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp, "commit-message")
        folder.mkdir()
        for name, text in messages.items():
            # Without a final newline, Gitleaks compares the last line together with the
            # lines before it, and the trailer allowance does not match.
            (folder / name).write_text(text + "\n", encoding="utf-8")
        return gitleaks("dir", ".", cwd=tmp)


def scan_range(rev_range: str) -> list[str]:
    commits = git("rev-list", rev_range, "--").split()
    messages = {commit: git("show", "-s", "--format=%B", commit) for commit in commits}
    # -m also shows what a merge commit itself changed.
    return gitleaks("git", f"--log-opts=-m {rev_range}") + scan_messages(messages)


def scan_tree() -> list[str]:
    with tempfile.TemporaryDirectory() as tmp:
        git("checkout-index", "--all", f"--prefix={tmp}/")
        return gitleaks("dir", ".", cwd=tmp)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--tree", action="store_true")
    group.add_argument("--staged", action="store_true")
    group.add_argument("--message", metavar="FILE")
    group.add_argument("--range", dest="rev_range", metavar="OLD..NEW")
    group.add_argument("--push", action="store_true")
    args = parser.parse_args(argv)

    if args.staged:
        findings = gitleaks("git", "--staged")
    elif args.message:
        findings = scan_messages({"new": Path(args.message).read_text(encoding="utf-8", errors="replace")})
    elif args.rev_range:
        findings = scan_range(args.rev_range)
    elif args.push and "PRE_COMMIT_FROM_REF" in os.environ:
        findings = scan_range(f"{os.environ['PRE_COMMIT_FROM_REF']}..{os.environ['PRE_COMMIT_TO_REF']}")
    else:
        # pre-commit passes no refs for a run by hand or for a first push.
        findings = scan_tree()

    for finding in findings:
        print(finding, file=sys.stderr)
    if findings:
        print("Remove these values, or see 'Secret and personal data checks' in CONTRIBUTING.md.", file=sys.stderr)
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
