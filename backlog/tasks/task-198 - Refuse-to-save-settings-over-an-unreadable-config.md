---
id: TASK-198
title: Refuse to save settings over an unreadable config
status: Done
assignee: []
created_date: '2026-12-23 22:10'
updated_date: '2026-12-23 22:10'
labels:
  - bug
dependencies: []
priority: medium
ordinal: 171000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
When config.yaml could not be read, Settings replaced it with only the web section, which lost the sources. It also reported success when the write failed.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Saving with an unreadable config leaves the file and the running settings unchanged and says that nothing was saved
- [x] #2 A failed write is reported and does not change the running settings
- [x] #3 The submitted values stay in the form after a failure
- [x] #4 A config with an empty web section starts the web interface and can be saved
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The Settings form and the trusted sender buttons write the file through one helper, which reports a failed write.
<!-- SECTION:NOTES:END -->
