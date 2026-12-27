---
id: TASK-217
title: Index only the visible text of HTML mail with an XML declaration
status: Done
assignee: []
created_date: '2026-12-26 09:17'
updated_date: '2026-12-27 00:53'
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
- `parse_html` replaces each byte order mark of the page with a space, because the search index also separates words there. Before the first tag, a mark made the page title count as body text. Titles are also hidden by their own tag, because any other text before them has the same effect. The snippet cleanup does not hide them, because plain text can mention a `<title>` tag.
- `parse_html` empties the hidden elements and leaves them in the tree, for the index and for the snippet cleanup. Removing many of them makes lxml read the text in quadratic time. The earlier way copied the text after a hidden element, which lxml refuses if it holds a control character such as a form feed. The hidden text was then indexed.
- `parse_html` returns the html element of the page. The shorter form that lxml offers can return a hidden element itself as the root, so a page with only a style, script or noscript element was indexed with its contents.
- The reader and the PDF export give lxml only sanitized HTML, and DOMPurify drops the declaration, so they had no defect.
- INDEX_FORMAT is 5, so one `ownmail rebuild` reads existing mail again. Formats 3 and 4 keep exact quotes until then.
- The regex fallback stays for HTML in which lxml finds no document. Its tests now make the lxml call fail, because the declaration no longer reaches it.
- `ownmail rebuild` leaves the Active cache alone. Its index is renewed when the cache is next opened, which README.md and docs/archive.md now say.
<!-- SECTION:NOTES:END -->
