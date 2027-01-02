---
id: TASK-282
title: Open the archive only after the lock in verify --fix
status: To Do
assignee: []
created_date: '2027-01-02 06:15'
labels: []
dependencies: []
priority: low
ordinal: 250000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
ownmail verify --fix constructs EmailArchive before it takes the download lock. The constructor creates or migrates the database, so this can happen while a download runs. scan had the same order until TASK-233.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 verify --fix takes the lock before it opens the archive
- [ ] #2 A test shows that a refused verify --fix leaves the database as it was
<!-- AC:END -->
