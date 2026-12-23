---
id: TASK-199
title: Keep the search index and config private to their owner
status: Done
assignee: []
created_date: '2026-12-23 22:10'
updated_date: '2026-12-23 22:10'
labels:
  - bug
  - security
dependencies: []
priority: medium
ordinal: 172000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The index, its -wal and -shm files, config.yaml and new archive directories took their mode from the umask, so other accounts on the same computer could usually read them. The index holds the text of every message.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A new index, its side files, a new config.yaml and new archive directories are readable by their owner only
- [x] #2 A command that opens an existing index for writing makes it private
- [x] #3 Read-only commands change no mode, and a mode that cannot be changed is not an error
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The mode of an existing archive directory is not changed, because the user may share it on purpose.
<!-- SECTION:NOTES:END -->
