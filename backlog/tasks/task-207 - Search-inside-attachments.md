---
id: TASK-207
title: Search inside attachments
status: In Progress
assignee: []
created_date: '2026-12-25 23:57'
updated_date: '2026-12-26 08:18'
labels:
  - search
dependencies: []
priority: medium
ordinal: 180000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
ownmail indexes attachment names only. Gmail and Apple Mail also match words inside attached files, and this was the most common reason that ownmail missed a message Gmail found. The files were PDF, Word, HWP and HTML attachments. Found on 2026-12-25 by running the same searches in ownmail, Gmail and Apple Mail on one real archive.

TASK-161 recorded this as an intended difference because reading contents needs format-specific code. It needs the maintainer's decision:

1. Text, HTML and Office Open XML files with the standard library, and PDF through a new optional dependency. Recommended: PDF was the most common type among the misses.
2. The same without PDF. No new dependency, but most of the misses stay.
3. Keep the difference.

Options 1 and 2 enlarge the index and need a full rebuild. Attachments are untrusted input, so extraction needs size and time limits.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The maintainer has chosen an option, and the choice is recorded here
- [x] #2 With option 1 or 2, a word that occurs only inside a supported attachment finds its message
- [x] #3 A damaged, encrypted, oversized or slow attachment is skipped and reported, and the message is still indexed
- [x] #4 Index growth and rebuild time are measured and recorded in the notes
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The maintainer chose option 1 on 2026-12-25: text, HTML and Office Open XML files with the standard library, and PDF through a new optional dependency. The dependency needs a pull request. HWP files stay unsupported. Start after TASK-210, which edits the same parser code.

Where the text goes: the `body` column of the full-text index, so a plain search word finds it. `attachment:` still matches file names only. No schema change. `ownmail read` leaves the contents out. So do snippets, except, as before this task, for attached plain text files, a message that is only a text file, and an attached HTML page that stands in for a missing body. `INDEX_FORMAT` is unchanged because search values are normalised as before; mail indexed earlier needs `ownmail rebuild --force`.

Which commands read contents: download, import, scan, rebuild (whole archive and one file) and live capture into the archive. The Active cache does not, because it rebuilds its index each time it is opened and would read every attachment again. Its messages become searchable by contents once archived. The deprecated `GmailArchiveCompat` class does not read contents either.

Formats: a file that starts as a PDF is read as one. A file declared as text or HTML is otherwise read as that, even if it mentions a PDF header near its start. For other files the contents, the type and the file name decide. A zip file that only looks like an Office file inside is left out without a report unless its type or name declares it as one. HTML, Office and PDF files are read in a separate process, which can be stopped when a file uses too much time or memory. Reading needs macOS or Linux. Numbers in spreadsheet cells are left out to keep the index small; text cells and text results of formulas are included. External references and macros are never followed or run, and Office XML with a DOCTYPE is refused.

Limits:
- One attachment: 32 MiB of data, 500,000 characters, 60 seconds of elapsed time.
- One Office file: 10,000 members and 128 MiB unpacked. One PDF: 2,000 pages.
- One message: 2,000,000 characters and 10 seconds of processor time, with a hard stop 5 seconds later.
- Reader process: 1 GiB of memory, and a new process after 500 attachments.
- Attached `text/plain` files are read by the parser in full, as before this task, so these limits do not cover them. The same holds for a message that consists only of a text file, and for an HTML page that stands in for a missing body.

Reporting: each command ends with the number of attachments not read or read only in part, and the reason for each: damaged, encrypted, too large or too slow. It lists 10, or all with `ownmail rebuild --debug`. Text read before a limit was reached is kept. PDF files met without the extra are reported once, with the command that installs it.

Failures of the reader process: a file that ends the process costs only its own remaining text. The next file gets a new process. The message is charged the processor time used, at least 0.5 seconds, so at most 20 files of one message can each end a process. Only a file that runs out of time uses up the message's time. If the process ends before it starts on a file, the file is tried once more. If that fails too, the rest of the message is reported as not read, and the next message tries again.

PDF library: `pypdf[crypto]>=7.4.2,<8` as the optional extra `pdf-search`. It is pure Python, BSD-3-Clause, and supports Python 3.10 and later. `[crypto]` opens PDF files that are encrypted with an empty password; it adds only `cryptography`, which ownmail already requires. The name `pdf-search` keeps it apart from PDF export.

Encodings: the declared charset with the same fallbacks as message text, plus UTF-16 and UTF-32 with a byte order mark, which comes before any declaration. A declared UTF-16 or UTF-32 charset needs no mark if the data has zero bytes. Without them the declaration is more likely wrong, and the older check for readable text decides. Message bodies follow the same rules.

Locking: earlier batch work is committed before the first attachment of a message is read, so other commands do not wait for the database during a slow file. If that commit fails, the command stops with the error, as it does for its other commits, and a download does not move its sync state.

Measurement: a synthetic archive of 3,000 messages, 178 MB, with 246 PDF, 90 Word, 46 Excel, 35 PowerPoint and 47 HTML files and 309 photos. Three full rebuilds with contents and three without, alternating:
- Index database: 6.2 MB without and 8.8 MB with contents (+42%).
- Processor time: about 7.1 s without and 11.2 s with (+58%).
- Elapsed time: 19 to 27 s without and 38 to 43 s with. The machine was heavily loaded, so elapsed time is only a rough guide. An earlier run with 2,000 messages took 9 s without and 13 s with.
- Real mail with many PDF pages will take longer: other PDF files, mostly graphics, took about 80 ms per page.

Not verified: the memory limit on Linux, where CI runs the test for it.

Ctrl-C while an attachment is read: download, import, scan and rebuild give up that message at once, and the next run takes it again. Finishing it first could take the whole time limit, about 50 seconds on a loaded machine, and rebuild had no way to force an end. If the command itself is killed, the reader process notices that and ends within seconds; before, it could go on for up to a minute. Checked with real processes and signals on a synthetic archive: the database stayed intact, the interrupted message was not registered or not marked as indexed, and a second run completed the rest.
<!-- SECTION:NOTES:END -->
