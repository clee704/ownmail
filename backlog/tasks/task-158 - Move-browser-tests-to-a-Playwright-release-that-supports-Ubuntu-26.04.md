---
id: TASK-158
title: Move browser tests to a Playwright release that supports Ubuntu 26.04
status: Done
assignee: []
created_date: '2026-11-28 05:40'
updated_date: '2026-12-22 12:20'
labels: []
dependencies: []
priority: low
ordinal: 127000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
GitHub's ubuntu-latest image moved to Ubuntu 26.04. The sanitizer's Playwright devDependency is pinned to 1.58.0, which refuses to install Chromium's system dependencies there ("Playwright does not support chromium on ubuntu26.04-x64"), so the 3.12 job stopped before pytest. Pinning the test job to ubuntu-24.04 restores it as a stopgap. Playwright 1.65.1 lists ubuntu26.04 as a supported host. Raise the devDependency to a release that supports it, run the browser suites (Chromium, and WebKit where CONTRIBUTING.md describes it) and the real-renderer PDF tests against its browser, and run the test job on ubuntu-latest. Check whether the AppArmor sysctl step still applies on 26.04.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The sanitizer's Playwright devDependency names a release that installs Chromium on Ubuntu 26.04
- [x] #2 The required browser tests pass on that release
- [x] #3 CI's test job runs on ubuntu-latest
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Confirm that the current Playwright release supports Ubuntu 26.04 in its source. 2. Raise the devDependency and install it without changing the runtime sanitizer packages. 3. Run the browser suites on Chromium and WebKit and the real-renderer PDF tests. 4. Move the test job to ubuntu-latest and read the CI run.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Raised Playwright to 1.66.1, the current release. Its nativeDeps.ts has an ubuntu26.04-x64 entry, which 1.58.0 lacks. npm install changed only Playwright and its own packages; the runtime sanitizer packages kept their versions.

Local results with browser tests required: the browser suites, the real-renderer PDF tests and the sanitizer tests passed on Chromium 161. The same suites except the sanitizer tests passed on WebKit 27.2 with one skip.

CI run 51054922943 passed on ubuntu-latest, image ubuntu-26.04, for Python 3.10, 3.11 and 3.12. The 3.12 job installed Chromium's system dependencies and required the browser tests.

The AppArmor step still applies: that run read kernel.apparmor_restrict_unprivileged_userns = 1 before the step cleared it. The step stays, and the temporary read was removed.
<!-- SECTION:NOTES:END -->
