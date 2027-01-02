---
id: TASK-267
title: Tighten response headers and the switches for remote content
status: Done
assignee: []
created_date: '2027-01-01 17:48'
updated_date: '2027-01-02 05:42'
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
- [x] #1 A DMARC pass counts only from a header of a server that the owner configured for the source, or the task notes say why the first header stays
- [x] #2 `?images=load` loads remote content only for a same-origin request from the reader, and sanitized media has no `autoplay`
- [x] #3 Every response that is not a static asset carries `Cache-Control: no-store` and `X-DNS-Prefetch-Control: off`, with and without sign-in
- [x] #4 List, Trash and Settings pages send `script-src 'self'` and have no inline script
- [x] #5 With sign-in on, the CSRF cookie has the `__Host-` prefix
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The first `Authentication-Results` header stays. Its result decides one thing: whether remote content of a sender that the owner already trusts loads by itself, in the reader and on the Print page. The behavior is documented, and a required server name would turn it off for everyone until they configure it.

`?images=load` counts only when the Referer names the reader. `Sec-Fetch-Site` cannot tell a link inside a message from the button of the reader, because both are same-origin; the links in a message carry `rel=noreferrer`. From elsewhere, the message opens with remote content blocked as usual and with the button. A browser or proxy that removes the Referer cannot load remote content with the button.

`_protect_response` in `web.py` is the one place for the headers. Only the `static` and `favicon` endpoints are exempt, so the manifest is `no-store` too. Every response without its own policy now sends `script-src 'self'`; the passkey page keeps its inline script with a nonce policy.

With sign-in on, the earlier cookie name is ignored, because accepting it would defeat the prefix. A page opened after the upgrade gets the new cookie, and the scripts of an open page recover through `/csrf-token`. A Settings form that was open during any restart still answers "This page expired", as before.
<!-- SECTION:NOTES:END -->
