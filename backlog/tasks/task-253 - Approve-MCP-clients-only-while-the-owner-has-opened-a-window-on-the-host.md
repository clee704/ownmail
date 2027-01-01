---
id: TASK-253
title: Approve MCP clients only while the owner has opened a window on the host
status: To Do
assignee: []
created_date: '2027-01-01 17:47'
labels:
  - security
  - mcp
dependencies: []
priority: medium
type: feature
ordinal: 221000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in the security audit of 2027-01-01 (mcp F1). Needs a decision from the maintainer before any code.

Today an approval needs only a passkey gesture on the approval page, at any time (`ownmail/mcp_oauth.py:176`). The page is genuine and its fields are signed. More text or a number on it therefore cannot show who started the request, and an MCP client has no place to show a matching number. A request that the owner did not start is stopped only by the owner reading the page (`ownmail/templates/passkey.html:47-49`).

Options:

- A. A command on the host opens a window of about ten minutes. Outside it the server refuses every approval with a page that names the command. It is simple, works when the approval is made from a phone, and keeps no state for each request. A small risk stays: a foreign request can arrive inside the window.
- B. The page shows a short code derived from the request, and the owner confirms the code with a command on the host before the passkey step. This binds the exact request. It needs a terminal for every approval and a table of confirmed codes.
- C. Neither. Rely on the allow-list of redirect hosts (TASK-252) and the text of the page.

Recommendation: A, for every approval. Passkey enrollment already needs a command on the host, so this adds no new kind of step.

The acceptance criteria describe option A. The state of the window lives in the sign-in store, so the change needs sign-off from the maintainer and lands through a pull request.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The task notes record which option the maintainer chose
- [ ] #2 While no window is open, every approval is refused
- [ ] #3 The refusal page names the command that opens a window
- [ ] #4 A window closes by itself after its time
- [ ] #5 The setup guide describes the window
<!-- AC:END -->
