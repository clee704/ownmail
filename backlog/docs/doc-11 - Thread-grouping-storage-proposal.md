---
id: doc-11
title: Thread grouping storage proposal
type: specification
created_date: '2026-10-21 06:56'
---

## Decision

Approved by the maintainer on 2026-11-26 for
[TASK-6.1](<../tasks/task-6.1 - Derive-thread-grouping-Gmail-threadId-IMAP-Message-ID-References-chain.md>).
Thread grouping derives from `.eml` headers alone, for every provider. Two
derived database tables hold per-message header inputs and indexed thread
membership. Implementation lands through a branch and PR under CONTRIBUTING.md.

On 2026-12-01 the maintainer revised the rule after PR review: messages group
by reply links only, and the subject fallback approved on 2026-11-26 is
removed. The fallback's account scope did not survive a rebuild from files: an
import under one explicit account and a fresh scan of the same files assign
accounts differently, so the same mail grouped differently. A check against a
real archive found that the fallback joined few messages beyond what reply
links join. A mistaken merge hides a separate conversation, while a missed
reply only leaves an extra row.

Scope is storage and membership lookup for owned and Active messages. TASK-6.2
owns list presentation, search-result grouping, visibility rules and
thread-level actions. Grouping never clears a message for server cleanup, whose
fresh provider checks remain authoritative. For IMAP, the stored identifiers can
only add a hold (TASK-236). The design changes no sidecar,
Active JSON or capture format, adds no runtime dependency and contacts no
provider.

Native Gmail thread IDs are not stored. Mail already in the archive has no
stored native ID and cannot obtain one offline, so headers are the only signal
available for the archive as captured. Storing native IDs for new captures would
change both capture paths, the sidecar format and the Active cache, and would
group old and new mail by different rules.

Header grouping can differ from Gmail's own threads. Gmail starts a new
conversation when a reply changes the subject line or the conversation passes
100 messages, while ownmail keeps a reply with the messages it references. For
automated mail, Gmail groups a message only when it shares recipients, senders
or a subject with an earlier message, carries a reference header with the same
identifiers, and arrives within a week of it.
([Gmail Help](https://support.google.com/mail/answer/5900?hl=en),
[Google's 2019 threading change](https://workspaceupdates.googleblog.com/2019/03/threading-changes-in-gmail-conversation-view.html))

## Storage

Both tables are disposable caches under invariant #1. Rebuilding from `.eml`
files reproduces them without network access. Schema initialization creates
them empty and scans no message on startup. An index that holds the earlier
input columns has `thread_inputs` and `thread_members` dropped and recreated
empty when it is opened, because the stored membership was computed from those
columns. `rebuild --threads-only` refills both.

`thread_inputs` exists in every ownmail index database: the archive database
and the Active cache database. One row per indexed message holds:

| Column | Content |
|---|---|
| `email_id` | TEXT PRIMARY KEY; the message's `emails.email_id` |
| `message_id` | TEXT; its valid Message-ID, or NULL |
| `references_json` | TEXT NOT NULL; valid References identifiers in header order, as a JSON array |
| `in_reply_to_json` | TEXT NOT NULL; valid In-Reply-To identifiers, as a JSON array |

Every path that writes a message's search index row also writes its inputs,
from the same parse. Deleting the `emails` row deletes its inputs and, in the
archive database, its membership row. Each store owns its inputs, so the Active cache's existing
rebuild from its files keeps Active inputs current.

`thread_members` lives in the archive database and maps `email_id` to
`thread_id` for owned and Active messages, with an index on
`(thread_id, email_id)`. It stores only components with two or more members.
A message without a row is a singleton.

## Refresh

A refresh reads `thread_inputs` from the archive database and, when it exists
and is readable, the Active cache database. A command that has not opened the
Active cache reads the inputs its last index rebuild stored, since opening it
re-parses every Active message, once the cache's marker shows it belongs to
this archive. It computes components with the grouping rules and
replaces `thread_members` in one transaction. That transaction holds the
archive database's write lock from reading the inputs until membership is
replaced, so overlapping commands publish in the order they read and an older
result never replaces a newer one. Refresh scans every input once,
so callers run it at batch boundaries and never per message. An interrupted
refresh leaves the previous membership intact.

Commands that change indexed messages refresh once after their work: download
and live sync, import, scan and rebuild. `rebuild --threads-only` backfills
inputs for owned messages that lack them, by parsing their `.eml` files in
committed batches, then refreshes. It is Ctrl-C safe and, because it selects
only messages without inputs, a later run resumes where it stopped. With
`--force` it re-derives inputs for every owned message. A forced run records
no progress, so after an interruption the next forced run starts over, as
`rebuild --force` does for the search index; `--pattern` re-derives a large
archive in parts.
`--file` and `--pattern` limit which messages have inputs derived, with and
without `--force`, matching filenames as the index rebuild does. The refresh
that follows still regroups every stored input.

Membership can lag between refreshes. A message indexed since the last refresh
is a singleton. A removed message leaves its component joined until the next
refresh. Lookups therefore return identifiers that callers resolve through the
existing visibility rules, which already tolerate missing messages.

## Lookup

`ArchiveDatabase` returns the member IDs of a message's thread, sorted, from the
index alone. The result always contains the requested ID, and is that ID alone
when the message has no membership row or the database predates
`thread_members`. Read-only entry points open old databases without migrating
them and get the same singleton result. Lookups never parse messages or
recompute components.

## Grouping rules

1. Identifiers are `<...>` tokens of printable ASCII in Message-ID, References
   and In-Reply-To, with text on both sides of an `@`, as RFC 5322 requires.
   They compare exactly with case preserved. Malformed tokens, including
   placeholders such as `<unknown>`, and tokens inside comments or quoted
   strings are ignored, and a message without a valid Message-ID still links
   through its own reference headers. Messages sharing any identifier, as their own
   Message-ID or as a referenced one, join one component. Referenced
   identifiers that no indexed message carries still join their referrers, so
   siblings group before their parent arrives. Links may span accounts and
   stores, so an Active copy and its owned capture join through their shared
   Message-ID. Duplicate identifiers and reference cycles terminate.
2. Subjects never join messages. Equal subjects, or a `Re:` prefix without
   reply identifiers, leave messages separate. A reply whose subject changes
   stays with the messages it references.
3. A component's `thread_id` is its smallest member `email_id`. It can change
   after a merge, split or rebuild, so callers look up membership through a
   message ID.

## Validation

Tests use synthetic messages and cover: reference chains, missing ancestors,
malformed and cyclic references, placeholder identifiers, cross-account and
Active-to-owned links, messages that share a subject without reply links, a
subject change inside a chain, deterministic results under reordered input,
interrupted and resumed backfill, an interrupted forced backfill, a backfill limited by file or by pattern,
removal followed by refresh, a write attempted
while a refresh is between reading and publishing, an index with
the earlier input columns, and singleton lookup on a database without the new
tables. A rebuild from files reproduces membership, and a fresh scan of
imported files reproduces the groups. Lookup is checked with parsing disabled. The required pre-push gate passes and
the complete diff is reviewed before the PR opens.

[RFC 5322 section 3.6.4](https://www.rfc-editor.org/rfc/rfc5322#section-3.6.4)
defines the identification and reply-reference fields. The component rules are
ownmail policy.
