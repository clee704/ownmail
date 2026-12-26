---
id: TASK-207
title: Search inside attachments
status: In Progress
assignee: []
created_date: '2026-12-25 23:57'
updated_date: '2026-12-26 07:11'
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
- [ ] #2 With option 1 or 2, a word that occurs only inside a supported attachment finds its message
- [ ] #3 A damaged, encrypted, oversized or slow attachment is skipped and reported, and the message is still indexed
- [ ] #4 Index growth and rebuild time are measured and recorded in the notes
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The maintainer chose option 1 on 2026-12-25: text, HTML and Office Open XML files with the standard library, and PDF through a new optional dependency. The dependency needs a pull request. HWP files stay unsupported. Start after TASK-210, which edits the same parser code.
<!-- SECTION:NOTES:END -->
