---
id: TASK-234
title: Keep a sidecar that cannot be read
status: Done
assignee: []
created_date: '2026-12-30 22:38'
updated_date: '2027-01-02 04:48'
labels:
  - storage
dependencies: []
priority: medium
type: bug
ordinal: 204000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
sidecar.read_metadata returns None both for a missing sidecar and for one that cannot be read, for example without read permission, after an I/O error, or with damaged JSON. rebuild --sidecars-only, relabel and update-labels then take the sidecar as missing and write a new one from the index or the server. Labels that the user added, the capture record and a prepare-cleanup confirmation are lost without a message.

Reproduced with a synthetic archive: a sidecar with one label and no read permission had an empty label list after rebuild --sidecars-only. EmailArchive._local_label_metadata already tells the two cases apart.

Found in the TASK-232 review.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A sidecar that exists but cannot be read or parsed stays unchanged in rebuild, relabel and update-labels
- [x] #2 Each such message is reported and the run continues
- [x] #3 A missing sidecar is still created
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
sidecar.load_metadata and load_labels raise UnreadableSidecar for a sidecar that exists but cannot be read or parsed, and return None only for a missing one. rebuild, rebuild --sidecars-only, relabel and update-labels use them: they report the message, leave its sidecar unchanged, and continue. A full rebuild still indexes such a message and keeps its indexed labels. The other commands leave its indexed labels unchanged too.

read_metadata and read_labels still return None in both cases, for callers that never write the same sidecar back. Tests: tests/test_sidecar_writers.py.
<!-- SECTION:NOTES:END -->
