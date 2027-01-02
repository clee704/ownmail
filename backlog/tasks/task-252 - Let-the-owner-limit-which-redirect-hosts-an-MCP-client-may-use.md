---
id: TASK-252
title: Let the owner limit which redirect hosts an MCP client may use
status: Done
assignee: []
created_date: '2027-01-01 17:47'
updated_date: '2027-01-02 05:54'
labels:
  - security
  - mcp
  - config
dependencies: []
priority: medium
type: feature
ordinal: 220000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in the security audit of 2027-01-01 (mcp F1). Registration is open to anyone (`ownmail/mcp_server.py:61`), and `register_client` accepts any HTTPS redirect address (`ownmail/mcp_oauth.py:115-118`). The approval page shows only the host of that address (`ownmail/templates/passkey.html:39`), and a host on a shared platform can look harmless. One passkey approval then gives that client a token for every message, and the token renews without end.

Add an allow-list of redirect hosts to the configuration, so that the owner names the clients they use. Enforce it at registration, and again in `approve` (`ownmail/mcp_oauth.py:176`), because a signed approval request carries its registration and can be older than the list. A list also makes a flood of registrations pointless (TASK-258).

This changes the authorization flow, so it goes through a pull request. TASK-251 adds the list of approved clients and TASK-253 decides whether an approval also needs a window opened on the host.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 With an allow-list set, registration of a client whose redirect host is not on the list is refused
- [x] #2 With an allow-list set, approval is refused for a redirect host that is not on the list, also for a request that was signed before the list changed
- [x] #3 Without the setting, registration and approval work as before
- [x] #4 The setup guide describes the setting and tells the owner never to approve from a link that someone else sent
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Setting: `mcp.redirect_hosts`, a list of host names. `validate_config` rejects an empty list, a URL or a wildcard, so that a mistake never allows every host. The list is read at server start and printed there.

Checks: registration, `/authorize`, and `pending()`, which the approval page, its passkey options and `approve` all call. The token exchange has no check: a code exists only after `approve` passed and lasts a minute.

Matching: the exact host on port 443, or the port that the entry names. Loopback redirect addresses are refused while a list is set, unless the owner lists `localhost`, `127.0.0.1` or `[::1]`. Such an entry covers every port, because native clients listen on a free port. Connections approved before the list stay.

After review: ports of loopback entries compare by the scheme's default, so `localhost:80` covers `http://localhost`, and `localhost:443` no longer covers every port. Registration without a redirect address is refused, with or without a list; it used to skip the host check and still fill the store.
<!-- SECTION:NOTES:END -->
