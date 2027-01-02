---
id: TASK-281
title: Read the Active cache on Windows
status: To Do
assignee: []
created_date: '2027-01-02 06:02'
labels:
  - bug
dependencies: []
priority: low
ordinal: 249000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
ActiveCache._read_file opens its files with os.O_NOFOLLOW, which Windows does not have, so reading the Active cache raises AttributeError there. credential_file.py already has open flags that leave out what the system lacks. Read in the code and not run on Windows. Found in TASK-233, which had the same mistake in cleanup_verify.py.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The Active cache can be read when os has no O_NOFOLLOW
- [ ] #2 A link is still refused on macOS and Linux
<!-- AC:END -->
