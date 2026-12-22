---
id: TASK-154
title: Add secret and PII checks before publication
status: Done
assignee: []
created_date: '2026-10-23 07:11'
updated_date: '2026-12-22 12:39'
labels:
  - security
dependencies: []
priority: medium
ordinal: 123000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
GitHub secret scanning and push protection are enabled, but local hooks and CI have no credential or general PII scanner. Add repository checks that catch secrets and operator-specific personal data before publication. Keep documented synthetic fixtures and public project attribution usable.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Local hooks and CI scan outgoing content for supported credential patterns and targeted PII patterns, including personal home paths and account details.
- [x] #2 Scanner diagnostics identify locations with sensitive values redacted; any allowlist is narrow, documented, and preserves detection outside its intended fixture.
- [x] #3 Synthetic positive and negative cases prove the checks reject prohibited content and accept reserved example data and intended public project attribution.
- [x] #4 Document the checks, their limits, prerequisites, and commands for scanning tracked content and an outgoing commit range without reading ignored archives or configuration.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Run Gitleaks with its default rules plus a small repository rule set for home paths, addresses and account details, through pre-commit so one pinned version serves local hooks and CI.
2. Add a wrapper that scans the staged diff, a commit message, a commit range with its messages, or the tracked tree, and prints only the rule and location.
3. Keep fixture allowances tied to exact values and paths. Prove both directions with synthetic cases.
4. Run it on the tree and the full public history, then document the commands and limits.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Gitleaks 8.30.1 runs through pre-commit on the staged change, the commit message and the outgoing commits with their messages. The CI lint job runs the same hooks on the tracked tree and the pushed or pull request range, and runs the scan tests. CI run 51057229713 passed with them.

scripts/scan_outgoing.py prints the rule, file, line and commit of a finding and never the value. Inline gitleaks:allow comments are ignored. The fixture addresses in .gitleaks.toml are exact values or narrow patterns limited to tests/ and to the product files that show examples. Project attribution needs no allowance in pyproject.toml or LICENSE, because no rule matches names; commit messages may carry only Co-Authored-By trailers with the project or a GitHub noreply address.

Synthetic cases cover each rule and each allowance. In a scratch copy, printing values, skipping messages, widening the fixture paths, loosening the trailer rule, honoring inline comments and ignoring a scanner failure each made a test fail.

Results: the tracked tree is clean. The full history (879 commits) has 53 findings, all placeholder addresses in old versions of files or in one old message. No secret or personal data was found.

Limits are listed in CONTRIBUTING.md. The main ones: free-form personal data and commit author fields are not checked, and CI reports only after the push.
<!-- SECTION:NOTES:END -->
