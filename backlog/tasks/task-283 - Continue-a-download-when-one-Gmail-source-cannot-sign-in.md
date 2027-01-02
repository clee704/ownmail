---
id: TASK-283
title: Continue a download when one Gmail source cannot sign in
status: To Do
assignee: []
created_date: '2027-01-02 06:30'
labels:
  - gmail
  - download
dependencies: []
priority: low
ordinal: 251000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in TASK-262 by reading the code; not reproduced. ownmail download goes through all sources in one run. If an IMAP source cannot sign in, it reports an error and goes on with the next source. If the sign-in of a Gmail API source fails, the error ends the whole run, so the sources after it are not downloaded.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A Gmail source that cannot sign in counts as an error, and the sources after it are still downloaded
- [ ] #2 The exit code and the download status on the web page show the failed source
<!-- AC:END -->
