---
id: TASK-202
title: "Install the sanitizer's packages from a lock file"
status: Done
assignee: []
created_date: '2026-12-23 22:10'
updated_date: '2026-12-23 22:10'
labels:
  - bug
  - security
dependencies: []
priority: medium
ordinal: 175000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Setup installed the newest versions in the package.json ranges and ran their install scripts, so a bad release of any transitive package would have run on the user's computer.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 package-lock.json is tracked and is part of the wheel
- [x] #2 Setup installs exactly the locked versions and runs no install scripts
- [x] #3 A failed or stopped install keeps the packages that were there
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
npm works in a staging directory that replaces node_modules only after it finishes, which removed the marker for unfinished installs. `ownmail serve` still accepts installed versions within the package.json ranges, so an existing install keeps working until the next `ownmail setup --web`.
<!-- SECTION:NOTES:END -->
