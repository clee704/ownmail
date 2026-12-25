---
id: decision-2
title: Offer opt-in passkey sign-in for the web interface
date: '2026-12-25 19:15'
status: Accepted
---
## Context

decision-1 left web access control to Cloudflare Access and asked for a concrete
driver before revisiting. There are two now:

- A reader served on a private network has no identity check at all. Any device that
  reaches its address can read, trash and delete mail. An identity check at a cloud
  edge does not cover this deployment, and routing private traffic through one would
  let another company read it.
- The MCP server already has a passkey store, enrollment on the host and WebAuthn
  verification, so the reader can use tested code instead of a new password login.

## Decision

Offer sign-in for the web interface as an opt-in setting, `web.sign_in_host`:

- One gate refuses every request without a session, by default and for unknown routes.
  Only the sign-in page and the program's own files are listed as open.
- Passkeys come from the store that the MCP server uses. They are enrolled on the host
  only, and there is no password or recovery code. Recovery is a command on the host.
- The server keeps sessions, so signing out or removing a passkey ends them at once. The
  store holds only a digest of each token.
- The server binds to loopback behind an HTTPS proxy and refuses settings that would
  open another way in. Waitress replaces the development server while sign-in is on.
- `waitress` and `webauthn` are in an optional extra, `ownmail[sign-in]`.

Without the setting, nothing changes: the reader binds to loopback and has no login.

## Consequences

- An authenticated proxy such as Cloudflare Access still works in front of ownmail, with
  or without sign-in.
- Passkeys belong to one DNS name. Moving the reader to another name needs new ones.
- Losing the store ends all access until a passkey is enrolled on the host again.
- The reader has one user. Accounts and roles are out of scope.
