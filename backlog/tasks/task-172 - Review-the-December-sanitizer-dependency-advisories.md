---
id: TASK-172
title: Review the December sanitizer dependency advisories
status: Done
assignee: []
created_date: '2026-12-22 12:20'
updated_date: '2026-12-22 13:10'
labels:
  - security
dependencies: []
priority: medium
ordinal: 145000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
npm audit on ownmail/sanitizer lists high-severity advisories for DOMPurify up to 3.4.18, parse5 7.0.0 to 8.1.0 (through jsdom 26), source-map-js up to 1.2.1 and ws up to 8.22.2. Found while working on TASK-158, which left the runtime packages alone.

From the advisory titles, the DOMPurify issues need options the worker does not set (IN_PLACE, SAFE_FOR_TEMPLATES or an XHTML parser type). The parse5 denial of service (GHSA-wp8c-jm64-5g84) may be reachable, because the worker parses message HTML with jsdom. npm offers only a new jsdom major version for it. Neither point has been tested.

Assess reachability as TASK-67 did, then raise the floors that need it.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Each advisory is recorded with its reachability from the sanitizer worker
- [x] #2 Reachable advisories are fixed, and sanitizer output is compared before and after
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Read each advisory at its source and compare it with how worker.js calls the package.
2. Confirm the parse5 case with a bounded local check of the worker and of the message decoding path.
3. In a temporary copy, install the candidate versions, compare sanitizer output with the current versions on fixtures, test strings and synthetic messages, and run the sanitizer and browser tests.
4. Raise the floors in package.json, keeping every Node.js LTS line that is still supported.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Advisories were read in the GitHub Advisory Database on 2026-12-22 and judged against worker.js (string input and output, WHOLE_DOCUMENT, array ADD_TAGS and ADD_ATTR, two hooks, jsdom without scripts or resource loading, PostCSS with map: false).

Reachable:

- GHSA-wp8c-jm64-5g84, parse5 7.0.0 to 8.1.0, fixed in 8.1.1. Two consecutive low surrogates throw a RangeError in the parser. A UTF-7 or unicode_escape body can carry them; HTML character references and UTF-8 cannot. DOMPurify catches the error and returns an empty string, so the message was blank. The worker kept running and answered the next request, so there was no denial of service.

Not reachable:

- GHSA-c6gr-qvv4-5v3f, DOMPurify up to 3.4.16, fixed in 3.4.17: needs PARSER_MEDIA_TYPE application/xhtml+xml. The worker also forbids svg.
- GHSA-cg2g-xh64-v4q7, DOMPurify 3.4.4 to 3.4.16, fixed in 3.4.17: needs SAFE_FOR_TEMPLATES and a DOM result.
- GHSA-mrv2-3pqr-j5jr, DOMPurify up to 3.4.16, fixed in 3.4.17: needs IN_PLACE. The link hook removes only its own node.
- GHSA-qm7q-q8h9-jg8q, DOMPurify before 3.4.18, fixed in 3.4.18: needs SAFE_FOR_TEMPLATES and a template engine that compiles the output.
- GHSA-hrxw-jjj6-2g2j, DOMPurify before 3.5.0, fixed in 3.5.0: same conditions.
- GHSA-68fv-2mgg-jv7q, source-map-js 1.0.0 to 1.2.1, fixed in 1.2.2: PostCSS builds a source-map consumer only for a previous map, and every parse call passes map: false.
- GHSA-37g9-w4hg-h9qr, ws 8.0.0 to 8.22.x, fixed in 8.23.0: needs an open WebSocket. The worker runs no scripts and opens none.

package.json now requires DOMPurify ^3.5.2, jsdom ^27.4.0 and PostCSS ^8.5.35. A fresh install resolves parse5 8.1.1, ws 8.23.4 and source-map-js 1.3.0, and npm audit reports nothing. No jsdom 26 release accepts parse5 8. jsdom 27.4.0 supports Node.js 20.19, 22.12, 24 and later, so every supported LTS line still works; the sanitizer gave the same output on 20.20, 22.24, 24.24 and 26.5 when tried with jsdom 29, and its tests pass with jsdom 27.4 on 20.20 and 26.5. jsdom 29 gave the same output as 27.4 but breaks the browser test helpers. jsdom 31 drops older Node.js releases and is filed as TASK-176.

Output was compared on 2185 unique inputs: every HTML string that the test suite sanitizes, including the fixtures, and 1636 synthetic messages. 2168 were identical in HTML and flags. The others:

- 13 differ only in < and > inside attribute values, which parse5 8 writes as &lt; and &gt;, as the current HTML standard requires.
- 3 are stylesheets with a trusted font @import whose unquoted URL contains /*, followed by an untrusted import. The whole stylesheet was dropped before. Now the trusted import stays and the untrusted one is removed. DOMPurify and PostCSS alone cause this; jsdom does not.
- 1 changes only the padding flag: background: white none repeat scroll 0 0 is now read as a white background, so the message keeps its own canvas.

test_keeps_text_around_two_low_surrogates fails with the old packages and passes with the new ones. Full suite with required browser tests in a temporary copy: 5891 passed, 14 expected failures. Sanitizing takes longer: a synthetic newsletter went from about 70 to 130 ms, and one ten times larger from about 0.45 to 0.93 s.

An existing checkout must run ownmail setup --web and restart ownmail serve. Until then the sanitizer refuses to start and the test suite fails there.
<!-- SECTION:NOTES:END -->
