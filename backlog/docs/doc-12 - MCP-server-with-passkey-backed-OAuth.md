---
id: doc-12
title: MCP server with passkey-backed OAuth
type: specification
created_date: '2026-12-10'
---

## Decision

Approved by the maintainer on 2026-12-10 for
[TASK-159](<../tasks/task-159 - Read-only-MCP-server-for-search-and-reading-over-HTTPS.md>):

- `ownmail mcp serve` exposes read-only MCP tools so any MCP client, including a Claude
  custom connector, can use the archive.
- The official MCP Python SDK is an optional extra, `ownmail[mcp]`. Base
  installs do not change.
- The server is reachable from the internet only behind OAuth 2.1, and the
  authorization step requires a passkey enrolled on the host. No static token
  is shipped as an interim measure.

Every subtask that adds a dependency, auth state or a public listener goes
through a PR (CONTRIBUTING.md, How changes land).

## Why the endpoint must be public

Claude connects to a custom connector from Anthropic's cloud, so the server must
be reachable from the public internet over HTTPS
(claude.com/docs/connectors/custom/remote-mcp). MCP tunnels avoid a public
listener but are an Enterprise-only preview that needs an organization Owner,
and the tunnel does not authenticate requests
(claude.com/docs/connectors/mcp-tunnels). The archive is personal mail, so
authentication is required whichever path carries the traffic.

## Process and transport

- A separate ASGI process from the Flask web UI, because the SDK's Streamable
  HTTP transport and auth routes are Starlette apps. Uvicorn comes with the SDK.
- One MCP endpoint at `/mcp`, stateless, JSON responses.
- HTTPS terminates at whatever reaches the host: a reverse proxy with a
  certificate, Cloudflare Tunnel or Tailscale Funnel. Tailscale Serve is not
  enough because it is reachable only inside the tailnet.
- `--public-url` names the HTTPS origin Claude uses. It sets the OAuth issuer,
  the protected-resource identifier, the WebAuthn relying party ID and the
  allowed Host. Without it the server binds loopback only and refuses to start
  on another address.
- With `--public-url`, tool results leave out `original` and the text of
  unavailable errors, because both contain paths on the host. Loopback results
  stay identical to the CLI JSON.

## Tools

All tools open the existing read-only index view (`open_search_archive`) per
call and reuse the bounded JSON from TASK-111 and TASK-112, so the archive,
index and sidecars are never written.

| Tool | Behavior |
|---|---|
| `search_messages` | Query syntax, limit and offset as `ownmail search --json` |
| `read_message` | One ID with a body limit, as `ownmail read --json` |
| `list_recent` | Newest first (`date_desc`), optional query, same page bounds |
| `read_thread` | Pages of the ID's stored thread, oldest first, each entry shaped like `read_message` |

Message content is untrusted input to the model. A read-only tool set limits the
damage a hostile message can do through this connector, but the setup docs must
still warn that mail text can steer Claude's use of other connectors.

## Authorization

The SDK's `OAuthAuthorizationServerProvider` handles metadata, dynamic client
registration, PKCE (S256), token and revocation endpoints. ownmail implements
storage and the consent step.

1. Claude registers a client through DCR and opens `/authorize` in the user's
   browser. Redirect URIs must use HTTPS, or HTTP on a loopback host, and must
   not contain an `iss` parameter. At most 10,000 clients that were never
   approved are kept, and new ones push out the oldest.
2. `authorize()` refuses a request whose `resource` parameter (RFC 8707) does not
   name ownmail's `/mcp` address. It signs any other request and returns the URL
   of `/passkey/approve`, which carries it.
3. The approval page shows the redirect host. It leaves out the client's name,
   because the client chooses it and could mislead the user with it. The page runs
   a WebAuthn sign-in with a passkey enrolled on the host. On success it issues a
   single-use authorization code (256 random bits, 60 seconds) and redirects to
   the client's registered `redirect_uri`.
4. Codes and tokens are opaque random values. The store keeps only their SHA-256
   hashes. The secret of a client that registers with one is stored as issued,
   because the SDK compares it with the secret in each request. The SDK gives a
   secret to every client that does not ask for `none`, so refusing these
   clients could break real connectors. A secret alone opens nothing: a client
   also needs a code or refresh token.
   Access tokens live one hour. Refresh tokens rotate on every use, and each
   ends 30 days after it was issued. A code or refresh token that is presented
   again within 30 days of its use ends every token of its grant. RFC 6749
   section 4.1.2 recommends this for codes. For a reused refresh token, RFC 9700
   section 4.14.2 ends only the current refresh token, and ownmail also ends the
   access tokens.
5. Every `/mcp` request without a valid access token gets 401 with
   `WWW-Authenticate: Bearer resource_metadata=...`.

The redirect to a client names ownmail in the `iss` parameter (RFC 9207), and
the server metadata announces it. Without `iss`, a malicious MCP server that the
user also adds to Claude could send the browser to ownmail's approval page.
After the approval, Claude could mistake ownmail's code for one from the
malicious server and send it there. With `iss`, a client that checks it sees
where the code came from and stops. The MCP specification requires clients to
check it from version 2026-07-28. Claude's documentation mentions the check only
for MCP tunnels, and a client that skips it is still exposed. The SDK does not
announce `iss`, so ownmail replaces its metadata route.

The `resource` check covers a malicious MCP server that names ownmail as its
authorization server. A client that omits `resource` would get a token for
ownmail and send it to that server. MCP requires clients to send `resource`, and
[Claude's documentation](https://claude.com/docs/connectors/building/troubleshooting)
says that Claude does.

`/authorize` redirects only to the approval page. For most invalid requests the
SDK would redirect to the client's registered address with an error code. Anyone
can register an address, so a link to ownmail's domain could open any site
(RFC 9700 section 4.11.2). ownmail shows the code on its own page instead. The
client does not learn about the error, as when the user closes the approval page.

Pending approvals and passkey ceremonies live in values the browser holds, signed
with a key that lasts as long as the server process. Their lifetime includes time
that the host sleeps. A server-side table would
let anyone who can reach the public address push out the owner's entry. A signed
approval also carries the client's registration, so newer registrations cannot
push the client out while it waits for the owner. This does not protect a client
with a secret, because the secret must not appear in a URL.

The server defines no scopes; every token can use every tool.

Passkeys follow beanmanager's sign-in design: enrollment and removal only
through host commands (`ownmail mcp passkey enroll|list|remove|reset`),
discoverable credentials, user verification required, signature counter
checks, single-use enrollment links carried in the URL fragment. There are no
accounts, passwords or web-based recovery. `ownmail mcp revoke` ends every
token and registered client.

Auth state lives in its own SQLite file next to the index, never in
`ownmail.db`. It is not derived from `.eml` files, so it does not belong in the
rebuildable index, and losing it only means enrolling and connecting again.
When the store cannot be read, every private request is refused. The store is
made private, with a warning, when group or others have access to it, and refused
when another user also owns it.

## Dependencies

`ownmail[mcp]` = `mcp>=2.3,<3` (requires Python 3.10+, matching ownmail) and
`webauthn>=3.0.1,<4`. Commands under `ownmail mcp` print an install hint when the
extra is missing.

## Subtasks

| Task | Scope | Depends on |
|---|---|---|
| TASK-159.1 | Extra, tool set without `read_thread`, loopback-only `serve` | None |
| TASK-159.2 | Auth store, passkey commands and WebAuthn ceremonies | TASK-159.1 |
| TASK-159.3 | OAuth provider, consent page, bearer gate, `--public-url`, setup docs | TASK-159.2 |
| TASK-159.4 | `read_thread` | TASK-159.1 and TASK-6.1 |
