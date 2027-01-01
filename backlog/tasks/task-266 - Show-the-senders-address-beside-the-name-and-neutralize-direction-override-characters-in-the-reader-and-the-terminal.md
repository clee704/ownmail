---
id: TASK-266
title: >-
  Show the sender's address beside the name, and neutralize direction-override
  characters in the reader and the terminal
status: To Do
assignee: []
created_date: '2027-01-01 17:48'
labels:
  - security
  - web
dependencies: []
priority: low
type: bug
ordinal: 234000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in the security audit of 2027-01-01 (content F5; storage S13, S14). Display only; it helps a sender to pose as someone else.

- The byline shows the display name alone when there is one (`ownmail/templates/email.html:50`). The address is in a tooltip and in the collapsed details. A sender who puts a trusted address in the display name is shown as that address.
- `_sanitize_header` removes only CR and LF (`ownmail/parser.py:456`). Direction-override characters in a name or a subject reach the page, and in the details row an override is not closed before the real address (`ownmail/templates/email.html:57`). Attachment names already have these characters removed. The effect was not checked in a browser.
- `printable` covers C0, DEL and C1 (`ownmail/terminal.py:7-8`). U+202A to U+202E, U+2066 to U+2069, U+2028 and U+2029 pass, so a subject can reorder the text on its line in the terminal.
- The FTS5 error line (`ownmail/database.py:1204`) and the verbose sync state (`ownmail/archive.py:517`) are printed without `printable`.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The byline shows the address beside the display name whenever the two differ
- [ ] #2 A direction-override character in a sender name or a subject cannot change how the text outside that field is drawn in the reader
- [ ] #3 `printable` neutralizes U+202A to U+202E, U+2066 to U+2069, U+2028 and U+2029
- [ ] #4 The FTS5 error line and the verbose sync state pass through `printable`
<!-- AC:END -->
