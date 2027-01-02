---
id: TASK-269
title: Describe a secure always-on setup in the documentation
status: Done
assignee: []
created_date: '2027-01-01 18:03'
updated_date: '2027-01-02 06:02'
labels:
  - security
  - docs
dependencies: []
priority: medium
ordinal: 237000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Requested by the maintainer after the security audit of 2027-01-01.

The setup guide explains each protection by itself: allowed hosts, request protection, passkey sign-in and the public MCP server (`docs/setup.md`, and "Connect Claude or another remote MCP client" in `README.md`). No page puts them together for a server that runs all the time. A reader who wants to read mail from a phone and connect an assistant has to work out the whole arrangement alone. The parts that are easiest to miss sit outside ownmail: the proxy, the tunnel, the service definition, file modes, logs and backups.

The audit reviewed the maintainer's own setup of this kind and found its structure sound. This task writes that structure down so that others can reproduce it. The audit also found settings at the public HTTPS address that were weaker than intended, so the guide names them for the reader to check.

Use reserved example names and addresses throughout, as the existing guide does. The parts about reviewing approved MCP clients, the redirect-host list and the approval window depend on TASK-251, TASK-252 and TASK-253. Describe what exists when this task is done, and leave a note in those tasks for the rest.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 One page in docs/ describes an always-on setup from start to finish: both servers listen on loopback, the reader sits behind an HTTPS proxy that only the home network or a VPN can reach and has passkey sign-in on, and the MCP server is the only service reachable from the internet
- [x] #2 The page gives service definitions for launchd and systemd that run as the mail owner with umask 077, a fixed working folder, a private log folder and an installed release instead of a development checkout, without --debug or --reload
- [x] #3 The page lists the settings for the public HTTPS address (plain HTTP redirected to HTTPS, TLS 1.2 or later, HSTS, only the MCP server's paths forwarded, no caching or page rewriting) with a command that checks each
- [x] #4 The page lists what must stay private (archive folder, index, sign-in store, configuration, credentials, logs, backups) with the expected modes and a command that checks them, and advises an encrypted disk, encrypted backups and a credential passphrase kept out of the backups
- [x] #5 The page ends with a checklist of requests that show the setup is closed: a private page answers 401 without a session, another Host name answers 400, and /mcp answers 401 without a token
- [x] #6 The page explains what an approved MCP client can read, that mail text can steer an assistant that reads it, and how to end a client's access
- [x] #7 README.md and docs/setup.md link to the page, and every example uses reserved example names
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The page is docs/always-on.md. It links to setup.md, archive.md and README.md for details. TASK-251 to TASK-253 are finished, so the page describes the client list, single revocation, the redirect-host list and the confirmed approval code; nothing is left for those tasks.

Checked on macOS with a synthetic archive and a build that combines TASK-251 to TASK-255, TASK-261, TASK-262, TASK-264 and TASK-267: every printed check ran against both servers on loopback and through a local Caddy with the page's settings, in bash and zsh. plutil accepts both property lists, and cloudflared and Caddy accept their configurations. The file check reported loosened modes and was silent after the repair.

Not run: the launchd and systemd services under their service managers, a real tunnel and public host, and the Linux commands. The Cloudflare setting names and the systemd options come from their documentation.

The web interface answers 401 to clients such as curl; a browser is redirected to the sign-in page. The MCP server checks the token before the Host header, so /mcp with another Host name also answers 401. The 400 check in the page is for the web interface.
<!-- SECTION:NOTES:END -->
