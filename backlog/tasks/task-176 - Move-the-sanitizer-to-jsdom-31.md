---
id: TASK-176
title: Move the sanitizer to jsdom 31
status: Done
assignee: []
created_date: '2026-12-22 13:10'
updated_date: '2026-12-22 13:49'
labels:
  - parser
dependencies: []
priority: low
ordinal: 149000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
jsdom 26, 27.4 and 29 place text written directly inside a table after that table. The HTML standard and jsdom 31 place it before the table, so a malformed message can show such text in the wrong order. Found while comparing sanitizer output for TASK-172.

jsdom 31 also sanitized large synthetic messages about four times faster than jsdom 27.

What it needs: jsdom 31 requires Node.js 22.22.2, 24.15 or 26, while CI runs Node.js 20 and the README accepts any supported LTS release. jsdom 28 removed ResourceLoader, which the browser shell and home screen recovery tests use.

Recommendation: raise CI to a supported Node.js release, state the minimum versions in the README and docs/setup.md, port the test helpers, then compare sanitizer output as TASK-172 did.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Text placed directly inside a table keeps the order that browsers show
- [x] #2 The README states the minimum Node.js versions and CI runs one of them
- [x] #3 Sanitizer output is compared before and after, and each difference is explained
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Record the sanitizer input of the test suite, then keep a copy of the current packages.
2. Add failing tests for the order of text inside a table and for the message shown when Node.js is too old.
3. Require jsdom 31, port the test helpers, and state the minimum Node.js versions in the README, docs/setup.md, CI and the startup error.
4. Compare output and speed between the two package sets on the recorded and synthetic input, and try the oldest supported Node.js releases.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Support, checked 2026-12-22: jsdom 30.0.0 to 31.3.0 declare Node.js ^22.22.2, ^24.15.0 or >=26.0.0 in the npm registry. The Node.js release schedule ends 20 on 2026-04-30, 22 on 2027-04-30, 24 on 2028-04-30 and 26 on 2029-04-30, so only releases past their end of life are dropped (20, 21, 23 and 25). jsdom 31 cannot load on 20.20.2.

package.json requires jsdom ^31.3.0; the direct packages are otherwise unchanged and npm audit reports nothing. worker.js refuses other Node.js releases before it loads jsdom, and the startup error names the version found, the versions that work and the next step. A test compares that rule with the engines field of the installed jsdom. The README and docs/setup.md state the versions. CI is set to Node.js 22, but it has not run yet because this work was not pushed. The browser shell and reader tests use requestInterceptor instead of ResourceLoader; every request that is not a checked-in script gets an empty response.

Output was compared on 7174 unique inputs: 552 strings that the test suite sanitizes, including the fixtures, and 6622 synthetic ones with malformed nesting, tables, foreign content, stylesheets and known sanitizer bypasses. 6273 were identical in HTML and flags. The other 901 contain the same tags, attributes and characters in another order, and no flag changed. All 901 come from one cause: jsdom 27 put text found directly inside a table after it, and jsdom 31 puts it before. For 815 of them the tree that jsdom 31 builds equals the one Chromium builds; for jsdom 27 that is true of none. In 66 of the other 86 the input has a select element, whose content Chromium now parses differently. Against parse5 run directly, 888 match; the other 13 contain noscript, which parse5 reads with scripting on. No output of either version contained a forbidden element, event handler, form override or javascript: URL when Chromium parsed it. Node.js 22.22.2, 24.15.0 and 26.5 gave the same output.

Median time per message, before and after: a 23 kB newsletter 78 and 36 ms, one ten times larger 526 and 229 ms. A one-line message takes up to about 1 ms longer (6.5 to 7.3 and 7.6 to 7.7 ms).

The tests that use the sanitizer, jsdom or a browser pass on 22.22.2. Full suite with required browser tests on 26.5: 6034 passed, 14 expected failures.

An existing checkout needs a supported Node.js release, then ownmail setup --web and a restart of ownmail serve. Until then the sanitizer refuses to start.
<!-- SECTION:NOTES:END -->
