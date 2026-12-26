---
id: TASK-210
title: Index the alternative text of images
status: Done
assignee: []
created_date: '2026-12-25 23:57'
updated_date: '2026-12-26 07:15'
labels:
  - search
dependencies: []
priority: medium
ordinal: 183000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Text in the alt attribute of an image is not indexed. Some newsletters put headings in images, so words that a reader sees on screen cannot be found. Gmail finds these messages. Found on 2026-12-25 by running the same searches in ownmail, Gmail and Apple Mail on one real archive.

This changes indexed text, so existing mail benefits only after a full rebuild. Land it with other index changes before one rebuild.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A word that occurs only in the alt text of an image in the body finds its message
- [x] #2 Alt text does not join the words next to it
- [x] #3 Alt text inside hidden elements follows the rule for other hidden text
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Alt text goes into the search index only. Snippets, and the message text that JSON output and MCP return, leave it out: a logo or icon label would often come first in a preview. A message made only of images therefore still has an empty snippet.

Alt text sits where the image is, with a space on each side, so words next to the image are also separated and phrases read in order. An empty or blank alt changes nothing, so a tracking pixel does not split a word. An image that its own style hides is indexed, as other text hidden by style is; images in script, style, head and noscript are not.

The index already holds both the plain and the HTML part. Alt text from the HTML part is therefore indexed beside a plain part. When the plain part already holds the HTML text, only the alt text is added, so the body is not stored twice.

Only img elements count. Browsers do not show the alt text of image-map areas, and the parser gives image inputs no special treatment. When lxml rejects the HTML, for example after an XML declaration with an encoding, a pattern reads quoted alt values; unquoted ones are missed there. That path also indexes title and noscript text, as it did before.

Existing mail gains alt text only after a full index rebuild. No schema or index version changed.
<!-- SECTION:NOTES:END -->
