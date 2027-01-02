---
id: TASK-253
title: Confirm a code on the host before an MCP client is approved
status: Done
assignee: []
created_date: '2027-01-01 17:47'
updated_date: '2027-01-02 05:54'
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

The maintainer chose option B on 2027-01-01, and the acceptance criteria describe it. The confirmed codes live in the sign-in store, so the change lands through a pull request.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The task notes record which option the maintainer chose
- [x] #2 Until the code of a request is confirmed on the host, the server refuses the passkey step and the approval of that request
- [x] #3 A code confirmed for one request lets no other request through, also one from the same client
- [x] #4 A confirmation works once and ends by itself after a short time
- [x] #5 Requests from strangers write nothing about approvals to the store
- [x] #6 The approval page names the command and the code, and the owner can go on from the same page after running it
- [x] #7 The page and the command tell the owner to go on only if they started the connection
- [x] #8 The setup guide describes the two steps
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Decision: the maintainer chose option B on 2027-01-01, for every approval, over the recommended option A. A code binds one request; a window would also let a foreign request through while it is open.

Flow: the page shows `ownmail mcp approve CODE`. The command stores the code in the new table `confirmations` for five minutes. The passkey options and the approval answer 409 until the code is there, and the page then asks the owner to run the command and press the button again. The approval deletes the code in the transaction that creates the grant.

Code: an HMAC over the whole signed request, cut to 60 bits, which is 12 letters and digits. The key exists only in the memory of the server. A stranger can therefore find matching codes only by asking the server about each request. Assume 10,000 requests a second, for the ten minutes that a request lives: 6 million requests. The chance that one of them has the code that the owner confirms is about 5 in 10^12, and that any two of them share a code is about 2 in 100,000. With 8 characters (40 bits) such a pair would be certain, and with 10 (50 bits) the chance would be about 2 in 100.

The command does not know the key or the request, so it cannot show who asks or notice a typing error. It says that only the page shows who asks. Having the server record requests for it would let strangers write to the store.

The store keeps version 2. The earlier release ignored the new table in the rollback check of TASK-251 and approved with the passkey alone.

After review: an approval without the `confirmations` table answers 409, like any other unconfirmed request.
<!-- SECTION:NOTES:END -->
