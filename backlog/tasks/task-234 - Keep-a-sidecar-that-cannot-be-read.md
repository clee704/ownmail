---
id: TASK-234
title: Keep a sidecar that cannot be read
status: To Do
assignee: []
created_date: '2026-12-30 22:38'
labels:
  - storage
dependencies: []
priority: medium
type: bug
ordinal: 204000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
sidecar.read_metadata returns None both for a missing sidecar and for one that cannot be read, for example without read permission, after an I/O error, or with damaged JSON. rebuild --only sidecars, relabel and update-labels then take the sidecar as missing and write a new one from the index or the server. Labels that the user added, the capture record and a prepare-cleanup confirmation are lost without a message.

Reproduced with a synthetic archive: a sidecar with one label and no read permission had an empty label list after rebuild --only sidecars. EmailArchive._local_label_metadata already tells the two cases apart.

Found in the TASK-232 review.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A sidecar that exists but cannot be read or parsed stays unchanged in rebuild, relabel and update-labels
- [ ] #2 Each such message is reported and the run continues
- [ ] #3 A missing sidecar is still created
<!-- AC:END -->
