---
id: TASK-266
title: >-
  Show the sender's address beside the name, and neutralize direction-override
  characters in the reader and the terminal
status: Done
assignee: []
created_date: '2027-01-01 17:48'
updated_date: '2027-01-02 04:49'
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
- [x] #1 The byline shows the address beside the display name whenever the two differ
- [x] #2 A direction-override character in a sender name or a subject cannot change how the text outside that field is drawn in the reader
- [x] #3 `printable` neutralizes U+202A to U+202E, U+2066 to U+2069, U+2028 and U+2029
- [x] #4 The FTS5 error line and the verbose sync state pass through `printable`
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The pages remove U+202A to U+202E and U+2066 to U+2069 when they show a sender, recipient or subject. The parser and the search index keep them. Isolation alone is not enough: with <bdi> only, a name that holds U+2069 and then U+202E still reordered the text after it in Chromium. Isolation also does nothing for the page title. U+200E, U+200F and right-to-left text stay.

The message page also puts each name and address in <bdi>, so a right-to-left name does not reorder an address that starts with a digit. Print, PDF export and the standalone render strip the same characters in render_message_document. render_eml_content still returns the original header text.

The byline shows the address in smaller muted text after the name, and a long address wraps. It is left out when the name is the same address, ignoring case. List rows still show the name alone.

printable turns U+2028 and U+2029 into a space, or into U+FFFD in multiline text. Direction controls become U+FFFD.

Browser tests in Chromium check the drawn character order in the list, an open conversation and the message details at desktop and phone width, and on the print page. They fail against the old code. Registering the template filter creates the Jinja environment early, so run_server now sets auto_reload on that environment.
<!-- SECTION:NOTES:END -->
