---
id: TASK-217
title: Index only the visible text of HTML mail with an XML declaration
status: Done
assignee: []
created_date: '2026-12-26 09:17'
updated_date: '2026-12-27 00:27'
labels:
  - search
  - parser
dependencies: []
priority: medium
ordinal: 188000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
lxml refuses a decoded HTML string that starts with an XML encoding declaration, such as XHTML mail. The regex fallback then indexes text that is not shown, such as the page title and noscript content. Reproduced: the same body gives 'bodyword' without the declaration and 'TITLEWORD NOSCRIPTWORD bodyword' with it. Existing mail benefits only after an index rebuild.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A body with an XML encoding declaration gives the same text as the same body without it
- [x] #2 A test covers the declaration with a charset that differs from the header
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
- lxml refuses a decoded string only if the XML declaration stands at its very start, so `parse_html` in parser.py puts a space before it. Message bodies, attached HTML files and the snippet cleanup of the web interface use it.
- `parse_html` also removes a leading UTF-8 byte order mark and the white space around it. The mark made the page title count as body text.
- `parse_html` returns the html element of the page. The shorter form that lxml offers can return a hidden element itself as the root, so a page with only a style, script or noscript element was indexed with its contents.
- The reader and the PDF export give lxml only sanitized HTML, and DOMPurify drops the declaration, so they had no defect.
- INDEX_FORMAT is 5, so one `ownmail rebuild` reads existing mail again. Formats 3 and 4 keep exact quotes until then.
- The regex fallback stays for HTML in which lxml finds no document. Its tests now make the lxml call fail, because the declaration no longer reaches it.

- `parse_html` drops the declaration too, because a byte order mark can follow it.
- `ownmail rebuild` leaves the Active cache alone. Its index is renewed when the cache is next opened, which README.md and docs/archive.md now say.
<!-- SECTION:NOTES:END -->
