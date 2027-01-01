---
id: TASK-249
title: Refuse IMAP messages that the server cut short
status: To Do
assignee: []
created_date: '2027-01-01 02:45'
labels:
  - imap
  - cleanup
dependencies: []
priority: high
type: bug
ordinal: 219000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in the reviews of TASK-246; it existed before it. An IMAP server can answer the FETCH of a full message with only its first part, and give the length of that part. ownmail checks that the answer has the length that it gives, and does not compare it with the size of the message, RFC822.SIZE. It also ignores a warning that comes with the answer.

If the server does this in the same way each time, the download saves the first part as the message, and cleanup reads the same part, finds it equal and moves the whole message to Trash. The rest is then lost when the server empties Trash. Reproduced with an in-memory server; it was not seen on a real one.

To settle before building it: some servers are known to give a wrong RFC822.SIZE, for example because they count line ends differently. Check real servers first. If sizes differ there for complete messages, a difference can only hold a message or cause a second check, and must not stop its download.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Cleanup does not move a message if the server gives it a larger size than the contents that were compared, or sends a warning with them
- [ ] #2 A download reports a message that was cut short, and the next run tries it again
- [ ] #3 A complete message on a server that gives wrong sizes is still saved
<!-- AC:END -->
