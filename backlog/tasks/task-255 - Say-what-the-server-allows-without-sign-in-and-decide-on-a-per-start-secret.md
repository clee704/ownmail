---
id: TASK-255
title: 'Say what the server allows without sign-in, and decide on a per-start secret'
status: Done
assignee: []
created_date: '2027-01-01 17:47'
updated_date: '2027-01-02 05:28'
labels:
  - security
  - web
  - docs
dependencies: []
priority: medium
type: docs
ordinal: 223000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in the security audit of 2027-01-01 (web F1, F6, F9). Sign-in is off by default, and no gate is registered without it (`ownmail/web.py:828-831`). Every local account and process that can reach the port then reads mail. It can also change the archive: `GET /csrf-token` gives a token to any caller (`ownmail/web_csrf.py:163-164`), and a client without a browser sets the `Origin` header itself. A test client on a mock archive had trash and delete requests accepted.

The documentation says otherwise in two places. `README.md:662` says `chmod 700` keeps other users of the computer out, which does not hold while `ownmail serve` runs. `README.md:690-693` and `docs/setup.md:301` say that scripts and clients without a browser cannot make changes.

Also without sign-in, a page on another site can send GET requests to the reader. It cannot read the answers; a timing difference between searches was not measured. Message pages can stay in the browser cache; TASK-267 adds the header.

Decision for the maintainer: add a secret for each start of the server (a token in the address that `serve` prints, exchanged for an HttpOnly cookie, as Jupyter does), serve on a Unix socket, or only correct the text.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 README and the setup guide say that, without sign-in, every local account and process can read and change the archive while the server runs
- [x] #2 The sentences at `README.md:662`, `README.md:690-693` and `docs/setup.md:301` claim no more than the code enforces
- [x] #3 The task notes record the decision on a per-start secret, and a task exists for it if the answer is to build it
- [x] #4 Without sign-in, a request marked `Sec-Fetch-Site: cross-site` that is not a top-level navigation is refused
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Decision of the maintainer, 2027-01-01: correct the text only. There is no secret per start and no Unix socket, so no further task exists. Passkey sign-in is the way to keep local accounts and programs out.

Without sign-in, a request marked Sec-Fetch-Site: cross-site passes only when Sec-Fetch-Mode is navigate and Sec-Fetch-Dest is document. Requests without these headers pass as before. With sign-in, such requests carry no session cookie and the gate already refuses them.

Checked in Chromium and WebKit: the message frame, its inline image and stylesheet, an image attachment in its tab, attachment downloads, the print page, the manifest, and a link from another site. WebKit marks a reload of an attachment tab as cross-site, because the tab has an opaque origin; it is a top-level navigation and passes. A 40 MB PDF opened in the PDF viewer of Chrome made no further requests. Saving an image from the context menu of its own tab, a link from a mail program and the installed Home Screen app were not run; the last two are top-level navigations.
<!-- SECTION:NOTES:END -->
