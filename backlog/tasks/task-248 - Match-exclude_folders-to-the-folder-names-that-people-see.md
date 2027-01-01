---
id: TASK-248
title: Match exclude_folders to the folder names that people see
status: To Do
assignee: []
created_date: '2027-01-01 02:20'
labels:
  - imap
  - config
dependencies: []
priority: medium
type: bug
ordinal: 218000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in the reviews of TASK-246; it existed before it. `exclude_folders` is compared with the folder name as IMAP sends it, in modified UTF-7.

- A folder named `R&D` is sent as `R&-D`. An entry `R&D` never matches, so the folder is downloaded although it was excluded. Names with letters outside ASCII have the same problem. TASK-239 fixed the same cause for folder roles.
- An entry that YAML reads as a number, such as `2024`, passes the check of the configuration and never matches.

Cleanup uses the same setting to decide whether a moved message may be confirmed and moved to Trash, so a missed entry has more effect there than in a download.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 An entry matches the folder by the name that mail programs show, in downloads, prepare-cleanup and cleanup
- [ ] #2 Entries that use the encoded name continue to work
- [ ] #3 An entry that is not text is either matched as text or refused with a message that names it
<!-- AC:END -->
