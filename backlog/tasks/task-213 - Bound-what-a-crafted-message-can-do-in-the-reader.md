---
id: TASK-213
title: Bound what a crafted message can do in the reader
status: Done
assignee: []
created_date: '2026-12-25 16:30'
updated_date: '2026-12-25 16:30'
labels:
  - bug
  - security
dependencies: []
priority: high
ordinal: 187000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A review of the reader found four things a sender could do. A small plain text message with deep quotes became a page of many megabytes. A forged message from a trusted address loaded remote images unless the receiving server had recorded a DMARC failure, so a missing or inconclusive result was enough. On the Print page, a styled drop-down list or a video's own controls could open over the trusted sender and subject. A relative image address made the reader request its own pages, even with remote content blocked.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The page for a plain text message grows in proportion to the message, and all of its text stays readable
- [x] #2 Remote content of a trusted sender loads by itself only when the receiving server recorded a DMARC pass for the domain of the From address
- [x] #3 The reader says why a trusted sender's content is blocked, and the user can load it by hand
- [x] #4 No control in a message can cover the trusted text on the Print page
- [x] #5 Images, media, fonts, and styles in a message never load from the reader through a relative address
- [x] #6 Every response tells the browser not to guess content types, and an attachment name cannot hide its extension with direction controls
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Quote levels stop at 20. After two million characters of styled HTML, the rest of a plain text message is only escaped and shown in one block, so nothing is lost. The list of attachments has no limit: its cost grows in proportion to the message, and a limit would hide attachments.

The DMARC result comes from the first `Authentication-Results` header, because each server adds its own above the headers that arrived. The header is read before Python decodes it, since a sender can hide a result in an encoded word. A quote inside a comment makes the result count as missing. Some servers copy a quoted address there as it is, and text inside the quotes could then end the comment and add a result, or hide the real one. If a server records no DMARC result and copies a sender's parentheses into a comment without a quote or an escape, a forged result still counts, because the header is then well formed. A quoted `header.from` counts as missing too. RFC 8601 allows one, and such a message waits for a click.

A message without a recorded pass now needs a click. That covers mail older than DMARC, mail whose header has a quoted address in a comment, and iCloud mail in which a BIMI result has a header of its own above the DMARC one. A server that adds no header leaves the sender's first, so `docs/setup.md` names that case. A header over 100,000 characters counts as having no result, because reading megabytes of one held up the page.

On the Print page the message is `inert`, so no click or key reaches it. Browsers open some things above the rest of a page, such as a video's menu or a list of suggestions, and a sender chooses part of their text. The page exists only to be printed, and it is not inert while the browser prints, so a saved PDF keeps its links and headings.

The document from `render_eml` has the same header and stays clickable. There, `appearance: base-select` would let a sender style the picker of a `<select>`, which opens above the header. A `<select>` is therefore replaced by the text of its options, one per line, in the reader too. A check mark shows which option a browser would have selected, and a list with `hidden`, or with `display: none` or `visibility: hidden` in its own style, stays hidden. One hidden in another way, such as by a class, is shown: copying the class could also copy a fixed height, and the lines would overlap. The options become ordinary elements, because WebKit does not show an option's label outside a list.

A relative address in an image, a media element, or CSS is replaced by a `data:` URL without an image. An `image-set()` that contains a function such as `var()` is dropped, because the function could supply a relative address. An address that names the reader's own host in full still reaches it, because the sanitizer does not know that host. Such a request only reads a page, and its result is not visible to the sender.
<!-- SECTION:NOTES:END -->
