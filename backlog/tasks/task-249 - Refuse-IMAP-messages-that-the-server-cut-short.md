---
id: TASK-249
title: Refuse IMAP messages that the server cut short
status: Done
assignee: []
created_date: '2027-01-01 02:45'
updated_date: '2027-01-01 04:18'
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

**Proof:** if the size is missing or differs, or a warning came with the contents, one more FETCH asks for the byte after the contents. Exactly one byte at that position of that message proves the cut. Any other answer, also a refusal, proves nothing. The extra request is made only for such a message.

**Real servers, read-only:** on three IMAP servers, one of them Gmail, every archived message that is still there has exactly the size that the server reports. Wrong sizes were not seen. All three answer a request for a byte after the end with an empty string, and for the last byte with that byte.

**What stays open:** a server that reports the length of the first part as the size, without a warning, is not noticed. docs/archive.md says so. A cut copy that was saved before this change stays as it is, because archived messages are not updated from the server. Cleanup reads the message again before each move and keeps it on the server: as an error if the server cuts it again, and on hold if the cut is not proven or the server now sends the whole message. prepare-cleanup can still report such a copy as ready if it already has a proof from an earlier version, because it does not read it again.

**Order of the attributes:** the parser for full messages now also reads attributes after the contents, since a size can come there. This settles criterion 2 of TASK-247.

**Lost connection:** if the connection ends during the extra request, an ordinary download keeps the messages of the batch that needed no such request, and gets the others again on the next run. Active mail loses the unfinished batch, as with any other request, and the next run gets it again.

**Contradictions:** if the answer with the contents has two different sizes, the size counts as missing. If the server sends the size in an answer of its own, Active mail, cleanup and prepare-cleanup compare it for that message, and an ordinary download ignores it. If a server sends a message twice in one answer, the copy with the right size is saved.

**Reviews:** three reviews found that warnings named No or BAD were missed, that the answer to the extra request was not checked for the message and the number of bytes, that data from a refused request could disturb the next answer, and that a doubtful copy of a moved message could be ignored. All are fixed and tested. An answer that gives the UID only after the contents is filed in TASK-247 for ordinary downloads.

**Left as is:** these answers were found in the last review. Each needs a server that contradicts itself or a flag with the name of a protocol field, and none was seen.

- A size in an answer of its own is missed if the server writes FETCH there in mixed letters.
- If a server sends a message twice in one answer, the download of a single message takes the first copy.
- A flag named RFC822.SIZE or UID, followed by a flag that is a number, can hide that a download was cut short. Cleanup still compares the message again.
<!-- SECTION:NOTES:END -->
