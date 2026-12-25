---
id: TASK-210
title: Index the alternative text of images
status: To Do
assignee: []
created_date: '2026-12-25 23:57'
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
- [ ] #1 A word that occurs only in the alt text of an image in the body finds its message
- [ ] #2 Alt text does not join the words next to it
- [ ] #3 Alt text inside hidden elements follows the rule for other hidden text
<!-- AC:END -->
