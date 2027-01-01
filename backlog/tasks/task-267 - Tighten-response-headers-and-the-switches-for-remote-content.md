---
id: TASK-267
title: Tighten response headers and the switches for remote content
status: To Do
assignee: []
created_date: '2027-01-01 17:48'
labels:
  - security
  - web
dependencies: []
priority: low
type: bug
ordinal: 235000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in the security audit of 2027-01-01 (web F4, F5, F6, F7, F8; content F6, F8). Defense in depth; no injection was found.

- The DMARC result of a trusted sender is read from the first `Authentication-Results` header, whichever server wrote it (`ownmail/web.py:115`). This is documented. A source that adds no header of its own leaves the header of the sender first (suspected for real sources).
- `?images=load` alone picks the remote-content policy (`ownmail/web.py:1210-1212`, `ownmail/web.py:1351`), so a link can load a message with its remote content (suspected; it needs the ID of the message).
- Without sign-in, `no-store` is missing on raw, print, attachment and download responses. `ownmail/web_sign_in.py:95-99` adds it only with sign-in on.
- List, Trash and Settings pages have no script policy; only message pages send `script-src 'self'` (`ownmail/web.py:65`). Template escaping is the single barrier there.
- The CSRF cookie has no `__Host-` prefix (`ownmail/web_csrf.py:156`), so a sibling subdomain could set it. The exact origin check still blocks the request.
- No response sets `X-DNS-Prefetch-Control`. On a reader served over plain HTTP, a browser may resolve link hosts before a click (suspected).
- `autoplay` survives sanitizing, and the blocking policy allows `data:` for media (`ownmail/web.py:66`).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A DMARC pass counts only from a header of a server that the owner configured for the source, or the task notes say why the first header stays
- [ ] #2 `?images=load` loads remote content only for a same-origin request from the reader, and sanitized media has no `autoplay`
- [ ] #3 Every response that is not a static asset carries `Cache-Control: no-store` and `X-DNS-Prefetch-Control: off`, with and without sign-in
- [ ] #4 List, Trash and Settings pages send `script-src 'self'` and have no inline script
- [ ] #5 With sign-in on, the CSRF cookie has the `__Host-` prefix
<!-- AC:END -->
