---
id: TASK-159.3
title: OAuth authorization server and public serving for the MCP server
status: Done
assignee: []
created_date: '2026-12-11 05:46'
updated_date: '2026-12-23 19:41'
labels: []
dependencies:
  - TASK-159.2
parent_task_id: TASK-159
ordinal: 131000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Implement the SDK OAuth provider with passkey consent, hashed rotating tokens, the bearer gate on /mcp, --public-url, ownmail mcp revoke, and setup docs for HTTPS exposure and adding the connector. See doc-12.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Discovery, DCR, PKCE S256, token and refresh rotation work against the SDK client
- [x] #2 Every /mcp request without a valid token gets 401 with resource_metadata
- [x] #3 revoke ends all tokens and clients
- [x] #4 Setup docs cover HTTPS exposure, the connector, and the untrusted-content warning
- [x] #5 Maintainer connected a real Claude custom connector end to end
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
Review base: aef5321.

1. Signed browser-held state replaces the shared ceremony table, so requests from strangers cannot evict the owner's ceremony. Pending approvals use the same mechanism.
2. Extend the auth store (user_version 2) with clients, grants and tokens. Codes, access and refresh tokens are stored as SHA-256 digests. A code or refresh token presented twice ends its grant.
3. OAuth provider for the SDK, a passkey approval page at /passkey/approve that names the redirect host, and ownmail mcp revoke.
4. serve --public-url: bearer gate on /mcp, public Host only, and no host paths in tool results. Loopback mode keeps the CLI JSON unchanged.
5. Tests against the SDK client and Chromium, README setup, then a PR. AC #5 needs the maintainer.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Host paths: public mode drops original and replaces unavailable, read_failed and search_failed messages; loopback mode still returns the CLI JSON byte for byte, so TASK-159.1 AC #2 stands.

Ceremony eviction: ceremonies and pending approvals are signed browser-held values, so there is no shared table to fill. A challenge is recorded as used only once the caller names an enrolled passkey.

The auth store moves to user_version 2 on first open. It adds clients, grants and tokens and keeps enrolled passkeys. ownmail.db is unchanged.

Watch during the real connector test (AC #5): reuse of a refresh token ends the grant, and Claude's docs do not say whether it can refresh the same token twice at once. If connections drop about an hour after use, check this first. Also unverified against real services: whether Tailscale Funnel passes the original Host header (a 421 in the log means it does not), and whether Claude sends an Origin header (a 403 on /mcp means it does).

Review of b8be9be (gpt-6.3-astra, Fable; Gemini Neon pending) found no way to read mail without an approval. Fixed: approved clients are never evicted by strangers' registrations, refresh responses report the scope the token has, and the approval page no longer counts an unopened enrollment link as a passkey. Dismissed with reasons: the SDK ignores resource at /token, but tokens only work for this server; the SDK needs client_id in the form with Basic auth, and Claude registers without a secret; a refresh token issued to a code-only client is unusable; two server processes on one store are not a supported setup. The SDK requires client_secret at /revoke, so public clients cannot revoke; the README says to use ownmail mcp revoke.

Second review round on 18ca855 (gpt-6.3-astra, Fable) found no new defect; both asked for two test assertions and a softer README sentence, now in. Dismissed: grants keeps one row per approval, and each row needs the owner's passkey. Correction to the note above: a public client can revoke if it sends an empty client_secret field; whether Claude does is unknown.

Missing issuer, found in a security review of a7d16c2 and fixed: the redirect with the code did not say which server issued it. A malicious MCP server added to the same client could register at ownmail with that client's callback, send the owner to the approval page and receive the code. A script built on the SDK client got a token this way and called a mail tool. The redirect with the code now carries iss (RFC 9207), the metadata announces it, and a redirect URI with its own iss is refused, because a client may read that value first. The SDK client now stops the scripted attack, on SDK 2.3.0 and 2.4.0. Side effect: an app built on the SDK client must pass iss on from its callback, or the SDK refuses the connection.

Unknown: whether Claude checks iss on custom connectors. Its documentation mentions the check only for MCP tunnels. The connector test (AC #5) can settle it: return a wrong iss once and see whether Claude refuses. A client that skips the check is still exposed, so approve the page only while connecting ownmail itself.

Reviews of the fix: two reviewers found no way past it while the client checks iss. They asked for three test additions, now in. Dismissed with reasons: clients that earlier commits stored with an iss query, because this branch was never deployed; names such as iss[] or ISS, because RFC 9207 defines the exact name and no parser is known that folds them and also takes the first value; a mixed-case host passed to build_server(), because its only caller normalizes the host.

Five smaller findings of that security review, fixed at the maintainer's request:

- /authorize accepted a request without resource and issued a working token. If a malicious MCP server names ownmail as its authorization server, a client that omits resource would send it that token. Such requests are now refused. Claude's docs say that it sends resource on authorization and token requests.
- For most invalid requests, /authorize sent the browser to the client's registered address. Anyone can register an address, so a link to ownmail could open any site. ownmail now shows these errors on its own page, and /authorize redirects only to the approval page.
- The approval page quoted the name that the client gave itself, which could mislead the owner. It now shows only the destination.
- 10,000 registrations from strangers pushed out a client that was waiting for the owner's approval. The signed approval request now carries the client's registration, and the approval restores the client.
- A code used again after its 60 seconds was refused, but the connection it had started stayed open. Used codes and refresh tokens are now kept for 30 days, and using one again ends the connection.

Limits of these fixes: a client that omits resource cannot connect. A client is not told about an invalid request, because the error stays on ownmail's page. A flood can still push out a client between its registration and its /authorize request, and a client with a secret until its approval, because the secret must not appear in a URL. Claude's docs say that it registers without a secret. After ownmail mcp revoke, 10,000 new registrations make an approval page that was opened before the revoke usable again for the rest of its ten minutes. It still needs the owner's passkey, and anyone can open a new approval page at any time. Ruling this out needs a stored revoke mark, which is a schema change.

Reviews of these fixes: one reviewer attacked them and the other checked correctness. Neither found a way past them, apart from the revoke case above. They found two gaps in the tests, now closed: an error after a form POST to /authorize, and a code used again long after its 60 seconds. A wrong sentence about RFC 9700 in doc-12 is corrected. Dismissed with reasons: the longest state that works is slightly shorter than before (about 48,000 characters), and clients send a short random value; the SDK's JSON errors for an unknown client or an unregistered redirect URI still quote the request, but they do not redirect; if a request repeats resource, the last value counts, and it must name ownmail; a long client name in a non-Latin script lengthens the approval URL, which can break only that client's own connection.

Compatibility gaps, confirmed on the current code and not changed. None of them exposes mail.

- With SDK 2.3.0 and 2.4.0: /mcp refuses a Host header that ends in :443. /authorize refuses a resource with capital letters in the scheme or host, although MCP says that implementations should accept them. If the authorization request sent redirect_uri, the token request must repeat it; the OAuth 2.1 draft removed that rule. The redirect drops query parameters of the callback that have no value. A loopback callback must use the registered port, although RFC 8252 section 7.3 requires servers to allow any port. A client that registers only authorization_code gets a refresh token that it cannot use.
- With SDK 2.3.0 only: Basic authentication needs client_id in the form as well. /revoke needs a client_secret field even from a client without a secret. The metadata does not say that a client may have no secret. /mcp refuses a Host header with capital letters.

Pending decision on these gaps: leave them until the connector test (AC #5) shows that a client needs one (recommended), require SDK 2.4, which fixes the second group, or fix them before the merge.

Pending decision for PR #6: a third review, by a Gemini model, was tried again on 2026-12-22 and cannot run before 2026-12-26. Options: merge on the two finished reviews (recommended), or wait for it.

After the merge: run a second server process with --public-url, add the tunnel route, then the maintainer enrolls a passkey and adds the connector in Claude (AC #5).

Connector test on 2026-12-23 (AC #5): the maintainer added ownmail as a custom connector in Claude, behind a Cloudflare Tunnel, and approved it with a passkey. Claude found and read a message. More than an hour later, after the access token had expired, Claude renewed it without a new approval and read a message again. The log has no 421 or 403, so the tunnel passes the original Host header and Claude is not stopped by the Origin check.

Compatibility gaps: Claude needed none of them fixed, so they stay as they are. Settled as recommended above.

Still unknown: whether Claude checks iss, and whether it ever sends one refresh token twice at once. Tailscale Funnel is untested. The advice stands to approve the page only while connecting ownmail itself.
<!-- SECTION:NOTES:END -->
