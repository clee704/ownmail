---
id: TASK-152
title: Close explicitly managed SQLite handles on every exit path
status: Done
assignee: []
created_date: '2026-10-23 06:53'
updated_date: '2026-12-22 11:58'
labels: []
dependencies: []
priority: medium
type: bug
ordinal: 121000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The TASK-151 ownership audit found remaining cleanup gaps outside request-scoped transaction contexts. Archive download and rebuild batches execute PRAGMA setup before their cleanup try blocks, and several archive/command finally blocks call commit before close, so setup or commit errors can skip connection closure and signal-handler restoration. Maintenance scripts also have raw transaction contexts or close only after successful queries. Preserve transaction and resumability behavior while making owned-handle cleanup unconditional.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Owned batch handles close and temporary signal handlers are restored when setup or final commits raise; caller-owned handles retain their ownership.
- [x] #2 Maintenance script handles close on success and query failures.
- [x] #3 Synthetic failure-injection regressions verify cleanup and preserve batch transaction behavior.
- [x] #4 The full pre-push gate passes and the fix is committed.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Add one context manager that installs a Ctrl-C handler, opens a WAL batch connection, and always commits, closes and restores. Use it in the scan loop and the rebuild loops.
2. Give the download loop, standalone imports and label reconciliation the same guarantee in place.
3. Close handles in the two maintenance scripts.
4. Track connections and inject setup, commit and query failures in tests.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Audit locations: ownmail/archive.py download batch setup/finally, _register_and_index, register_scanned_email, and scanned-file batching; ownmail/commands.py rebuild, date population, and label-sidecar batches; scripts/repair_labels.py repair context; scripts/audit_encoding.py query/fetch cleanup.

The cause still held. The scan loop and the index, date and thread rebuild loops now share interruptible_batch in ownmail/database.py. It restores the Ctrl-C handler and closes the connection when connecting, setup or the final commit fails. The download loop, standalone imports and label reconciliation do the same in place.

repair_labels.py relied on a transaction context that never closed its connection. audit_encoding.py closed only after a successful query. It also no longer started, because it imported a helper that had moved out of ownmail.web; the import is repaired here so that its cleanup can be tested. TASK-153 covers its outdated column.

tests/test_batch_cleanup.py records every connection and injects connect, setup, query and commit failures. In a copy of the previous code, 21 of its 24 cases fail. The other three cover behavior that was already right: caller-owned connections stay open and uncommitted, and a batch that fails keeps its finished work. The full pre-push gate passed.
<!-- SECTION:NOTES:END -->
