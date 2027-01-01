---
id: TASK-249
title: Refuse IMAP messages that the server cut short
status: Done
assignee: []
created_date: '2027-01-01 02:45'
updated_date: '2027-01-01 04:00'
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
- [x] #1 Cleanup does not move a message if the server gives it a larger size than the contents that were compared, or sends a warning with them
- [x] #2 A download reports a message that was cut short, and the next run tries it again
- [x] #3 A complete message on a server that gives wrong sizes is still saved
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
**The rule:** a download saves everything that is not proven to be cut short. Cleanup and prepare-cleanup accept only what has the reported size and came without a warning.

**Proof:** if the size is missing or differs, one more FETCH asks for the byte after the contents. A byte proves the cut. Any other answer, also a refusal, proves nothing. The extra request is made only for such a message.

**Real servers, read-only:** on three IMAP servers, one of them Gmail, every archived message that is still there has exactly the size that the server reports. Wrong sizes were not seen. All three answer a request for a byte after the end with an empty string, and for the last byte with that byte.

**What stays open:** a server that reports the length of the first part as the size, without a warning, is not noticed. docs/archive.md says so. Messages that were saved before this change are checked when cleanup or prepare-cleanup reads them: a cut copy is reported as an error and stays as it is, because archived messages are not updated from the server.

**Order of the attributes:** the parser for full messages now also reads attributes after the contents, since a size can come there. This settles criterion 2 of TASK-247.
<!-- SECTION:NOTES:END -->
