---
id: doc-4
title: Execution order — 2026-07-24 sequencing decision
type: specification
created_date: '2026-07-24 05:10'
updated_date: '2026-10-21 04:39'
---
## Goal

TASK-2 through TASK-7 were all filed in one session with no fixed sequencing
beyond a few explicit `dependencies:` links. This doc records the reasoning
behind the order, tracked mechanically via each task's `milestone` and
`ordinal` fields (`backlog task list` / `backlog board` reflect it directly;
`ordinal` gives the exact linear sequence within and across milestones).

## Ordering principles, in priority order

1. **Hard dependencies win.** A task's `dependencies:` field is a real
   constraint, not a suggestion (e.g. TASK-2.6 needs TASK-4 first; TASK-3
   needs TASK-2.6; TASK-6.2 needs TASK-6.1).
2. **Fix correctness before building UI on top of it.** TASK-5.2/5.3 (Trash
   sync bug, missing read/unread state) land before TASK-5.1 (label sidebar)
   — no point surfacing a label sidebar or unread badges on top of data
   that's wrong or missing.
3. **Cheap + independently valuable work goes first.** TASK-4 (version bump)
   and TASK-7 (import) have zero dependencies and don't block on anything
   else landing — no reason to sequence them behind the docs/process work.
4. **Lock in process/CI guardrails before more feature work accumulates.**
   AGENTS.md, CONTRIBUTING.md, and CI (TASK-2.1/2.2/2.6) come before the
   bigger UI pushes (Phase 4), so that and everything after it is built
   under the new conventions rather than retrofitted later.
5. **Large, independent slogs are not gates.** TASK-3 (95% coverage) only
   has one hard dependency (TASK-2.6) and doesn't block anything else — it's
   parked in its own "Ongoing" milestone rather than a numbered phase, to be
   chipped away at whenever, rather than treated as a blocking step.

## Phases (milestones)

- **Phase 1 — Quick wins & unblocking** (TASK-4, TASK-7): trivial and/or
  high-value work with no dependencies.
- **Phase 2 — Correctness fixes** (TASK-5.2, TASK-5.3): real data bugs,
  both touch `imap.py` — sequenced back-to-back to avoid merge conflicts
  rather than done in parallel.
- **Phase 3 — Process & hygiene** (TASK-2.1, 2.2, 2.6, 2.5, 2.3, 2.4):
  AGENTS.md/CONTRIBUTING.md first, then CI (needs TASK-4 done), then the
  CLAUDE.md/copilot pointer, then ROADMAP.md retirement and README trim.
- **Phase 4 — UI features** (TASK-5.1, TASK-6.1, TASK-6.2): label sidebar,
  then thread grouping, then the threaded list view.
- **Phase 5 — Remote drain** (TASK-14): added 2026-07-24 after the stack
  architecture was settled in doc-6. TASK-14 (optional purge + configurable
  download filter) is the only net-new capability that decision produced.
  TASK-15 was filed alongside it and then closed — the two-knob design
  turned it into a config value rather than a code decision.

  **TASK-14 depends on TASK-5.2, so Phase 5 follows Phase 2.** An earlier
  version of this doc said otherwise, on the grounds that INBOX is already
  standardized across providers. That claim was wrong even for INBOX — see
  doc-6 for why. Canonical system-label mapping is a correctness
  precondition for purge: a label that fails to resolve means messages get
  purged that shouldn't be.

  TASK-14 is a STOP item on two counts — it deletes user email and changes
  OAuth scopes — so it needs sign-off and lands via PR.

  **TASK-14 was split into three subtasks on 2026-07-25**, and the phase grew
  four neighbours. The full order is below.
- **Ongoing — no fixed slot** (TASK-3): coverage push, independent of the
  phases, no urgency.

## Phase 5 order (updated 2026-09-14)

**Complete.** Every task below and TASK-14 were Done by 2026-09-20. The
[backlog order](#backlog-order-2026-09-25) now governs task selection; this
table is kept as the record of how Phase 5 was sequenced.

Work these one at a time, in this order among eligible tasks.
Each task's `ordinal` matches it, but neither `backlog task list --plain`
(sorts by priority) nor `backlog board` renders that order, so read it here
rather than trying to recover it from the CLI.

| # | Task | STOP? | Why here |
|---|------|-------|----------|
| 1 | ~~TASK-17~~ | no | **Done.** Gmail history watermark race. Loses mail today, and 14.3 makes incremental sync the *only* capture path — fix it while the two failure modes are still separable |
| 2 | ~~TASK-18~~ | no | **Done.** `includeSpamTrash`. Cheap, same file, done first so the filter is built over one exclusion mechanism. The drafts mechanism it was also carrying went back to TASK-14.1 — see below |
| 3 | ~~TASK-14.3~~ | no | **Done.** Reconsider messages that become eligible after arrival |
| 4 | ~~TASK-14.1~~ | no | **Done.** Configure capture filters using canonical roles |
| 5 | ~~TASK-25~~ | no | **Done.** Reconcile existing archived mail against the filter |
| 6 | TASK-90 | no | Keep required label lookup failures retryable before finalizing capture |
| 7 | TASK-28 | if schema changes | Add Active reading and search, preserve existing archives, and define compatibility for old capture settings |
| 8 | TASK-38 | no | Protect live threads from server cleanup without delaying capture |
| 9 | TASK-14.2 | **yes** | Verify complete owned copies and server identity before moving inactive server copies to Trash |
| 10 | ~~TASK-33~~ | no | **Done as a historical decision record.** Capture deferral is superseded by the ownership philosophy and revised TASK-38 |

[Mail ownership (TASK-14)](<../tasks/task-14 - Drain-remote-servers-—-delete-archived-mail-once-verified-locally.md#resume>)
defines the bounded workstream and continuation rule. For that workstream,
resume an eligible member already in progress; otherwise select the first
eligible unfinished member in this table. A pending approval or other recorded
blocker may be skipped without waiving it: TASK-38 may proceed while TASK-28
waits because it has no dependency on TASK-28. If this path has no eligible
member, select the independent TASK-5.4. After the path finishes, TASK-5.4 must
also finish before the workstream is complete. Its earlier milestone does not
move it ahead of the main path for a workstream continuation.

### Why this order

**Steps 1–5 addressed the archive problems identified on 2026-07-31:** an archive holding server-side
inbox and trash mail. Steps 1–4 stop it getting worse; step 5 cleans up what
is already on disk. Purge is not part of that — it serves the separate goal
of leaving no mail on third-party servers.

**Reconcile before purge (5 before 9), and this matters.** TASK-25 depends
only on TASK-14.1, so it *can* run before purge, and it *should*: reconcile
moves wrongly-archived mail to ownmail's bin, which un-verifies its local
copy, which takes it out of purge's sweep set. Run purge first and it trashes
the server copies of mail reconcile is about to bin — recoverable from both
bins, but pointlessly so.

**Two sequencing claims were corrected on 2026-07-31:**

- TASK-25 declared no dependencies while its AC #2 requires reading the
  exclusion set from config, which does not exist until TASK-14.1. It could
  not have run first. Dependency added.
- TASK-18 claimed to block TASK-14.1 because one of the filter's values was
  unreachable. That reason died when TASK-14.1 fixed trash and spam as
  permanently excluded on 2026-07-26 — nothing will ever need
  `includeSpamTrash=True`. It stays at position 2 as tidy-up, not as a gate;
  if it slips behind TASK-14.1, nothing breaks. See its Implementation Notes.

**Scope moved on 2026-07-31, when TASK-18 landed.** The drafts exclusion
mechanism went with it, back to TASK-14.1. `includeSpamTrash` is all-or-nothing
over trash and spam and reaches no other role, so drafts need a mechanism of
their own — but building one in TASK-18 would have meant either adding DRAFTS
to the excluded role set, which is shared with `imap.py` and so is the
default-behaviour change doc-6 attributes to TASK-14, or shipping a role
nothing selects. TASK-18 stayed what its row says: one visible mechanism per
path, nothing decorative on top. Phase 5's order is unaffected.

**Updated 2026-09-14:** [Ownership philosophy](../../docs/philosophy.md)
separates Active downloads, archive capture, and server cleanup. TASK-38 now
protects live threads from cleanup while eligible messages archive immediately.
TASK-89's coverage audit adds TASK-90 for the existing label-failure capture
gap, then schedules TASK-28 before thread protection and cleanup. TASK-28 needs
the capture fix; TASK-14.2 depends on TASK-90, TASK-38, and TASK-28 so its
integration checks exercise the complete lifecycle. Active viewing and
thread protection share provider state rules, but neither needs the other's UI
to exist. Their listed order is a delivery choice, not a hard dependency.

The old evidence gate and capture deferral described below are historical.

**Historical changes on 2026-08-06**, after the user's question about what the
clean split actually needs:

- **TASK-33 closed as a decision record**, and TASK-38 was filed to carry the
  build. Its AC required deciding *after* purge had run; the shape was settled
  ahead of that instead, deliberately. What the evidence gate was protecting
  against — committing to a mechanism nobody needs — survives on TASK-38,
  which is still gated on the gap being observed. What changed is that the
  observation no longer has to wait for purge: capture-without-purge already
  produces incomplete threads inside ownmail, which is enough to judge by.
  The decision also **reversed TASK-33's own placement** of the rule, moving
  it from purge to capture. See that task for why.
- **TASK-38 sits at 6, before purge**, because thread deferral changes what
  gets captured, and purge only ever acts on captured mail. Building it after
  purge would mean purging server copies of exactly the mid-conversation mail
  the rule exists to hold back.

### Independent work

TASK-5.4 supplies local archive label editing and can proceed independently of
Active viewing and cleanup. Its existing milestone and ordinal are unchanged.
TASK-36's optional provenance investigation is not a dependency: captured labels
are owned locally regardless of their origin.

TASK-28 now has a delivery slot. Enablement defaults, refresh cadence, count
semantics, and provider support for unfinished outgoing mail remain decisions
within that task, with documented compatibility and failure behavior required.

## UI redesign (filed 2026-09-12)

TASK-32 now has six subtasks following renewed feedback about the current UI.
This is an unscheduled workstream; the existing milestone order is unchanged.
The ordinals below order this parent's children, not all unmilestoned work.

| Order | Task | Outcome | Hard dependency |
|---|---|---|---|
| 1 | TASK-32.1 | Compare visual directions and apply shared styles to the app shell | None |
| 2 | TASK-32.2 | Responsive sidebar and folder navigation | TASK-32.1 |
| 3 | TASK-32.3 | Clear message rows, search controls and pagination | TASK-32.1 |
| 4 | TASK-32.4 | Readable message detail and return to the originating results | TASK-32.1 |
| 5 | TASK-32.5 | Accessible names, keyboard operation and focus handling | None |
| 6 | TASK-32.6 | Empty states and pending, success and failure feedback | None |

Settle the visual direction first so navigation, lists and reading views use
the same styles. Their listed order reduces shared-template churn; they do
not depend on each other's completion. Accessibility and action feedback can
land independently on the current UI and should retain their behavior through
the redesign.

These tasks do not require conversation grouping, local label editing or
active-message storage. Those remain TASK-6, TASK-5.4 and TASK-28. Label
exclusion, classification and storage repair remain TASK-19, TASK-26 and
TASK-27. UI work preserves the existing distinction between the local bin
and historical server-trash labels described in doc-9.

## Backlog order (2026-09-25)

Written after Phase 5 finished and every open task was checked against the
code at 8b05d63. No open task had been fixed; several descriptions were
corrected, TASK-5 was closed because its subtasks were Done, and TASK-19 was
rewritten around what TASK-103 and TASK-5.4 already settled.

**This table is the authority for task selection.** Each task's `ordinal`
matches its row. It overrides milestone order: TASK-6.1, TASK-6.2 and TASK-8
keep their Phase 4 milestone for history, but do not jump ahead of the table.

| # | Task | Priority | Why here |
|---|------|----------|----------|
| 1 | TASK-113 | high | Commit-message tests fail when Git signing is enabled and the signer is unavailable, which breaks the pre-push gate for every other task |
| 2 | TASK-91 | high | A labels-file write failure leaves a message marked downloaded; it is never retried |
| 3 | TASK-26 | high | reconcile treats user labels named like system folders as that role and can sweep real mail to the expiring local bin |
| 3a | TASK-114 | high | Follow-up to TASK-26: Archive has no consumer as a role and produced two sidebar entries named Archive |
| 4 | TASK-22 | high | Text + label + date searches return wrong results; one clear cause |
| 5 | TASK-21 | high | Multiple label: filters return wrong results; same code as TASK-22 |
| 6 | TASK-84 | high | A message that fails indexing is missing from search while the run reports success |
| 7 | TASK-80 | high | Attachments after an embedded message disappear, and downloads can return the wrong file |
| 8 | TASK-72 | high | Remote images load while blocking is on |
| 9 | TASK-67 | high | Sanitizer dependency advisories; DOMPurify is the HTML security boundary |
| 9a | TASK-117 | medium | Follow-up to TASK-72: remote fonts and media still load while images are blocked |
| 9b | TASK-120 | high | Found in TASK-117 review: link markup inside a message attribute becomes a live element whose event handlers run when the message opens |
| 9c | TASK-124 | high | Found in TASK-120 audit: blocked-image rewriting matches image markup inside attribute values, the pattern TASK-120 removed from body extraction |
| 9d | TASK-118 | medium | Follow-up to TASK-67: installs that keep node_modules never pick up raised sanitizer dependency floors |
| 9e | TASK-125 | medium | Follow-up to TASK-120: the message page's inline scripts keep 'unsafe-inline' in the blocking policy, and loaded messages carry no policy at all |
| 9f | TASK-127 | high | Explicit local reconciliation assignment after TASK-118 and TASK-40: retain upstream install locking/recovery together with strict local validation before later integration |
| 9g | TASK-130 | medium | /trust-sender redirects to protocol-relative URLs; smallest of the security fixes |
| 9h | TASK-131 | high | Message CSS that names the reader container escapes scoping and can hide reader controls |
| 9i | TASK-132 | medium | Font @import checks a url() in its condition instead of its target; same worker CSS path as TASK-131 |
| 9j | TASK-133 | high | Cached-message markup can make the trusted label editor POST to another route, such as /empty-trash |
| 9k | TASK-134 | medium | The client theme rewrite can turn inert CSS strings in a message into unscoped rules |
| 9l | TASK-135 | medium | create_app serves unsanitized HTML when built without a sanitizer, and serve can run npm; confirm deployment before landing |
| 9m | TASK-136 | medium | Any Host header is accepted; exact origin checks need it first; confirm deployment before landing |
| 9n | TASK-137 | high | The POST guard accepts header-less, prefix-matched and conflicting requests; depends on TASK-136; confirm deployment before landing |
| 9o | TASK-139 | high | Message markup can submit forms to the application's own routes, such as /empty-trash; sanitizer-only fix |
| 9p | TASK-138 | medium | Message CSS and markup keep escaping container scoping; decide whether a sandboxed frame should replace it. Evaluation only, after the point fixes |
| 9q | TASK-142 | medium | TASK-138's recommendation: render reader messages in a sandboxed frame, which contains the reader-side TASK-140 effects without per-feature rules |
| 9r | TASK-140 | medium | Follow-up to TASK-131 and TASK-139: global at-rules, fixed positioning and popovers in a message still affect application UI |
| 9s | TASK-141 | low | Found in TASK-131 review: rules inside a message @scope never match after scoping; same worker CSS path as TASK-140 |
| 10 | TASK-40 | high | Wrong charset recovery corrupts displayed and indexed text |
| 10a | TASK-116 | medium | A documented OR example returns mail its description excludes; same parser as TASK-21 |
| 11 | TASK-16 | medium | IMAP folders with a NIL delimiter are never archived; rare servers |
| 12 | TASK-37 | medium | update-labels and sync-check process only the first source |
| 13 | TASK-98 | medium | Ctrl-C and web Stop do not stop later sources |
| 14 | TASK-110 | medium | Throttled Gmail live batch members are not retried; recovered on a later run |
| 15 | TASK-95 | medium | Page loads reread the whole Active cache several times |
| 16 | TASK-78 | medium | Per-account totals overcount duplicates; display only |
| 17 | TASK-44 | medium | Trusted-sender save failures report success |
| 18 | TASK-99 | medium | Post-scan download progress is hard to observe |
| 19 | TASK-13 | medium | Email addresses inside URLs produce broken links |
| 19a | TASK-119 | medium | Whole style blocks are dropped when wrapped in HTML comments or holding markup-like text; same worker CSS path as TASK-56 |
| 20 | TASK-56 | medium | Body-qualified CSS selectors never match |
| 21 | TASK-93 | medium | Padding detection misses class-styled and nested backgrounds |
| 22 | TASK-111 | medium | JSON search output for scripts and assistants |
| 23 | TASK-112 | medium | Read a message by ID as JSON; depends on TASK-111 |
| 23a | TASK-161 | medium | Search must find mail Gmail or Apple Mail would find; synthetic recall corpus |
| 23b | TASK-162 | high | Found by TASK-161: declared UTF-8 bodies in Greek, Arabic, Thai and other scripts are garbled in display and search |
| 23c | TASK-163 | high | Found by TASK-161: HTML mail without whitespace between elements is indexed as one long word |
| 23d | TASK-164 | medium | Found by TASK-161: the HTML part is not searchable when a plain-text stub exists; depends on TASK-163 |
| 23e | TASK-165 | high | Found by TASK-161: words inside Chinese, Japanese, Korean and Thai text are not found |
| 23f | TASK-166 | medium | Found by TASK-161: some accents and Unicode forms do not match; same index change as TASK-165 |
| 23g | TASK-168 | medium | Found by TASK-161: groups beside other terms and leading exclusions return nothing |
| 23h | TASK-167 | medium | Found by TASK-161: prefixes that end inside a stemmed suffix miss; same index change as TASK-165 |
| 23i | TASK-169 | medium | Found by TASK-162: UTF-8 bodies in the same scripts are garbled when they declare no charset, US-ASCII or Latin-1 |
| 23j | TASK-152 | medium | Found in TASK-151: a failed setup or final commit leaves batch SQLite handles open and Ctrl-C handlers replaced |
| 23k | TASK-157 | low | Resume messages and docs name a rebuild --only option that the CLI rejects |
| 23l | TASK-153 | low | Found in TASK-151: the encoding audit script queries a column the current schema does not have |
| 23m | TASK-154 | medium | Local hooks and CI do not scan for secrets or personal data before publication |
| 23n | TASK-170 | low | Found by TASK-169: undeclared Cyrillic, Chinese and Japanese legacy bodies are garbled; the choice of charset is a guess |
| 23o | TASK-158 | low | The pinned Playwright cannot install Chromium dependencies on Ubuntu 26.04; CI stays on 24.04 until it is raised |
| 23p | TASK-171 | low | Found by TASK-153: the encoding audit ignores db_dir and checks an empty database |
| 23q | TASK-172 | medium | Found by TASK-158: npm audit lists new advisories for the sanitizer's runtime packages; the parse5 one may be reachable from message HTML |
| 23r | TASK-173 | medium | Found by TASK-170: two adjacent accents in undeclared Latin-1 text, common in Portuguese, become one Hanja character |
| 23s | TASK-174 | low | Found by TASK-170: a few undeclared Korean words are also valid UTF-8 and read as Latin letters; any rule is a guess |
| 23t | TASK-175 | low | Found by TASK-172: a message whose text holds an unpaired surrogate makes the message page fail |
| 23u | TASK-176 | low | Found by TASK-172: jsdom 31 orders malformed table text as browsers do and is faster, but needs newer Node.js releases |
| 23v | TASK-177 | low | Found by TASK-173: curly quotes and dashes in Windows-1252 bodies become control characters when the body declares Latin-1 or nothing |
| 23w | TASK-178 | low | Found by TASK-175: an attachment name that Python's header parser rejects makes the message page fail |
| 23x | TASK-179 | low | Found by TASK-175: a raw 8-bit byte in Message-ID or Date stops the import of that message |
| 23y | TASK-180 | low | Found by TASK-178: a null character in a charset name makes the message page fail and leaves the body out of the index |
| 23z | TASK-181 | low | Found while running the suite under heavy load: the shared test browser can stay behind when its server is killed |
| 23za | TASK-182 | low | Found during TASK-6.2: shift-clicking a second row checkbox leaves out the rows between the two |
| 23zb | TASK-183 | high | Found in the TASK-165 review: `verify --fix` deletes a duplicate by its recorded hash without comparing the files; needs approval because it changes when mail files are deleted |
| 23zc | TASK-186 | high | Found in the TASK-185 review: importing another account's copy of a message replaces the first file; needs approval because it changes how mail files are written |
| 23zd | TASK-187 | medium | Found in the TASK-186 review: `scan` can register a file that a running import or download has saved but not yet registered, so two entries name one file |
| 23ze | TASK-188 | medium | Found while TASK-187 landed: a server restarted on a busy computer gives up on the sanitizer worker after 5 seconds and does not start |
| 23zf | TASK-189 | medium | Found in the connector test of TASK-159.3: every search prints its terms, so they end up in the server's log |
| 23zg | TASK-190 | medium | Found from a warning in Settings: one deleted message makes every later run report a failure |
| 23zh | TASK-191 | low | The shortest download interval is 15 minutes, although a run takes about one |
| 23zi | TASK-193 | medium | Found in the connector test of TASK-159.3: some bodies are mostly markup and lose their end at the size limit |
| 23zj | TASK-192 | medium | Needs the user's decision: one unknown tag keeps a message out of the archive |
| 23zk | TASK-194 | high | The IMAP password goes to any server that answers, whatever its certificate; credential handling, so it needs approval and a PR |
| 23zl | TASK-195 | high | A scan could record mail as seen that it never listed |
| 23zm | TASK-196 | high | One message could hold the reader for minutes |
| 23zn | TASK-197 | high | Another site could frame the reader and guess search results |
| 23zo | TASK-198 | medium | Saving could replace a config that it could not read |
| 23zp | TASK-199 | medium | Other accounts on the computer could read the index |
| 23zq | TASK-200 | medium | Mail could send control codes to the terminal |
| 23zr | TASK-201 | low | CI needs no write access |
| 23zs | TASK-202 | medium | Setup ran install scripts of unpinned packages |
| 23zt | TASK-203 | medium | Found in the TASK-195 review: after a filter change, every later run scans the whole mailbox |
| 23zu | TASK-204 | medium | Found in the TASK-195 review: a rebuilt IMAP folder can hide new mail behind a reused UID |
| 23zv | TASK-208 | medium | Found by comparing with Gmail and Apple Mail on real mail: Gmail operators fail without saying so |
| 23zw | TASK-209 | medium | Found in the same comparison: date searches use UTC while the reader shows local dates |
| 23zx | TASK-206 | medium | Found in the same comparison: a misspelled search gives nothing; both other apps help |
| 23zy | TASK-207 | medium | The most common reason for a missed message; the maintainer approved PDF through an optional dependency; landed through [pull request 17](https://github.com/clee704/ownmail/pull/17) |
| 23zz | TASK-210 | medium | Found in the same comparison; land with TASK-207 before one index rebuild |
| 23zza | TASK-212 | medium | reservation also finds every "All rights reserved"; the maintainer chose exact quotes without +; landed through [pull request 16](https://github.com/clee704/ownmail/pull/16) |
| 23zzb | TASK-211 | low | Found in the same comparison: wi-fi and wifi find different mail; [pull request 18](https://github.com/clee704/ownmail/pull/18) was merged into a branch that had already landed, so [pull request 19](https://github.com/clee704/ownmail/pull/19) replaces it |
| 23zzba | TASK-224 | medium | Exact quotes (TASK-212) leave no short way to search one field for several words in any form |
| 23zzc | TASK-216 | medium | Found in TASK-207: search leaves out undated messages without saying so |
| 23zzd | TASK-217 | medium | Found in TASK-210: hidden text of some HTML mail is indexed; land before the next index rebuild |
| 23zze | TASK-221 | medium | Found in the TASK-204 review: wrong or missing results after an IMAP folder is rebuilt |
| 23zzf | TASK-218 | low | Found in TASK-207, which it depends on; land before the next index rebuild |
| 23zzg | TASK-220 | low | Found in TASK-208: two search help examples are wrong |
| 23zzh | TASK-219 | low | Found in TASK-208: date spellings that Gmail accepts are rejected |
| 23zzi | TASK-222 | low | Found in the TASK-207 review: an interrupted rebuild with --pattern is not continued |
| 23zzj | TASK-225 | low | Found while merging: a merge with a co-author line stops in the message scan |
| 23zzk | TASK-226 | medium | Found in the TASK-222 review: a message that is indexed again keeps its old words in search |
| 23zzl | TASK-227 | low | Found in the TASK-216 review: a message with two labels that differ only in case appears twice |
| 23zzm | TASK-228 | low | Found in the TASK-216 review: search now includes undated messages and export leaves them out |
| 23zzn | TASK-229 | medium | Found in the TASK-221 review: a folder whose IMAP search fails counts as empty, without an error |
| 23zzo | TASK-232 | high | Cleanup holds all mail saved before captures recorded their proof; the maintainer asked for a way to confirm it; changes what cleanup may move to Trash, so it needs a PR |
| 23zzoa | ~~TASK-251~~ | high | **Done.** The owner could not list approved MCP clients or end the access of one |
| 23zzp | ~~TASK-233~~ | low | **Done.** A lost database lost the Gmail ID of older messages that cleanup had confirmed |
| 23zzq | ~~TASK-234~~ | medium | **Done.** A sidecar that could not be read was replaced, and the user's labels were lost |
| 23zzr | ~~TASK-235~~ | low | **Done.** Two overlapping writes to one sidecar could lose a label edit |
| 23zzs | TASK-236 | high | The maintainer asked to clean up IMAP servers too and chose to hold mail linked to Inbox or Drafts; moves server mail and needs a PR |
| 23zzt | ~~TASK-237~~ | medium | **Closed, not built.** TASK-241 cleans up a Gmail account that stays on IMAP, so no switch to the Gmail API is needed |
| 23zzu | TASK-238 | low | Found while checking TASK-236: a lock held for more than five seconds stops a download, and fails a test on a busy worker |
| 23zzv | TASK-239 | medium | Found in the TASK-236 review: an IMAP folder name with a non-ASCII letter never gets its role |
| 23zzw | TASK-240 | low | Found in the TASK-236 review: a flag update from another mail program makes an IMAP read fail until the next run |
| 23zzx | ~~TASK-241~~ | high | **Done.** Gmail over IMAP is cleaned up like other sources |
| 23zzy | TASK-243 | medium | The maintainer asked for new mail to appear when the message list is opened; downloads run at most every 5 minutes, and the open list never updates itself |
| 23zzz | TASK-244 | medium | Follow-up to TASK-243, which must land first: an open list still waits for the schedule; decide where the checks run before starting |
| 23zzzz | ~~TASK-245~~ | low | **Done.** A server warning or a flag update during a search could disturb the live view until the next refresh |
| 23zzzzz | TASK-246 | medium | Found in the first full IMAP cleanup in TASK-236: mail moved to another folder after its download stays on the server |
| 23zzzzzz | ~~TASK-247~~ | medium | **Done.** Rare IMAP server answers could disturb cleanup or end a download |
| 23zzzzzzz | ~~TASK-248~~ | medium | **Done.** `exclude_folders` missed folder names with `&` or letters outside ASCII |
| 23zzzzzzzz | TASK-249 | high | Found in the reviews of TASK-246: cleanup can move a message to Trash although the server sent only its first part; do it before more mail is cleaned up over IMAP |
| 23zzzzzzzzz | TASK-250 | medium | Found in the cleanup runs of TASK-236 and TASK-246: each run asks the server again about every message that is already gone, which delays a resumed run |
| 24 | TASK-9 | medium | mbox export; PDF needs a new dependency |
| 24a | TASK-149 | medium | PDF export likely aborts on Ubuntu 23.10 and later, where AppArmor blocks the Chromium sandbox; CI lifts the restriction, so the suite no longer shows it |
| 25 | TASK-64 | low | CLI Trash listing crashes when Trash is not empty; web Trash works |
| 26 | TASK-12 | low | --verbose before the subcommand is ignored |
| 26a | TASK-115 | low | Unused query helpers in ArchiveDatabase; deletion only |
| 26b | TASK-121 | low | Found in TASK-118: a worker that exits before it is ready gives no reason; the refusal's advice covers the likely causes |
| 26c | TASK-122 | low | Found in TASK-118: serve exits 0 when it refuses to start, and the --debug refusal still follows startup side effects |
| 26d | TASK-123 | low | Found in TASK-118: duplicate sanitize, kill and stop tests; deletion only |
| 26e | TASK-126 | medium | Follow-up to TASK-40: correctly declared Cyrillic bodies fail readability validation |
| 26f | TASK-147 | low | Found in TASK-142: Ctrl-C and interrupt tests fail under heavy load and pass alone, so a gate run can fail spuriously |
| 26g | TASK-150 | low | Found in TASK-147: Ctrl-C after renderer launch but before its protected wait can leave the detached renderer running |
| 26h | TASK-144 | low | Four label-editor browser tests fail under WebKit; repair the tests before starting conversation grouping |
| 26i | TASK-160 | low | Found in the PR #4 review: deep-offset search with an Active cache reads offset rows from each index |
| 27 | TASK-8 | low | Only a download-header test remains |
| 28 | TASK-50 | low | iPhone Home Screen polish |
| 29 | TASK-19 | low | Decision on excluding recurring labels at capture |
| 30 | TASK-36 | low | Decision on label provenance |
| 31 | TASK-6.1 | low | Thread grouping; needs schema and sidecar sign-off |
| 32 | TASK-6.2 | low | Threaded list; depends on TASK-6.1 |
| 33 | TASK-10 | low | Keyring-less credential store; STOP item |
| 34 | TASK-11 | low | Encryption at rest; decide whether to build it at all |
| 35 | TASK-6 | low | Parent of TASK-6.1 and TASK-6.2 |
| 36 | ~~TASK-252~~ | medium | **Done.** The consent page did not show where a client returns, and any site could register a client |
| 37 | ~~TASK-253~~ | medium | **Done.** A person who got the owner to open a link could gain approval for a client |
| 38 | ~~TASK-254~~ | medium | **Done.** A damaged index could make a permanent deletion remove a file outside Trash |
| 39 | ~~TASK-255~~ | medium | **Done.** Two documents said that only browsers can change the archive without sign-in. The text is corrected, and other sites' pages can load nothing |
| 40 | ~~TASK-256~~ | low | **Done.** One crafted message stalled HTML rendering, failed to open, or ended a PDF export |
| 41 | ~~TASK-257~~ | low | **Done.** A short query could hold a worker for a minute |
| 42 | ~~TASK-258~~ | low | **Done.** The public MCP endpoints had no rate limit, and one thread page could reach about 50 MB |
| 43 | ~~TASK-259~~ | low | **Done.** Store mode, duplicate SDK routes and client secrets stored as issued |
| 44 | ~~TASK-260~~ | low | **Done.** Child processes imported from the working folder, and the attachment reader inherited the passphrase |
| 45 | ~~TASK-261~~ | low | **Done.** A changed server name in the configuration could send a stored IMAP password to another server |
| 46 | ~~TASK-262~~ | low | **Done.** A download without a person present could wait on Google's consent page, or sign in to another account |
| 47 | ~~TASK-263~~ | low | **Done.** Nothing limited message sizes in a fetch, and a long label cost seconds in each role lookup |
| 48 | ~~TASK-264~~ | low | **Done.** Messages could be recorded as saved before they were on the disk, and new folders were open to other users |
| 49 | ~~TASK-265~~ | low | **Done.** reconcile said the bin is permanent only when emptied, while Trash expires after 30 days |
| 50 | ~~TASK-266~~ | low | **Done.** The byline hid the sender's address, and direction overrides survived in the reader and the terminal |
| 51 | ~~TASK-267~~ | low | **Done.** Missing response headers, inline scripts, and a link that could load a message's remote content |
| 52 | ~~TASK-268~~ | low | **Done.** No hashed lock file, and actions and hooks pinned to tags |
| 53 | ~~TASK-269~~ | medium | **Done.** No page described a secure always-on setup from start to finish |
| 54 | ~~TASK-272~~ | low | **Closed for now, not built.** The maintainer has no mailbox to test the Microsoft sign-in with |
| 55 | ~~TASK-273~~ | medium | **Done.** reconcile --apply moved archived mail with only an old Inbox label to Trash, which deletes it after 30 days |
| 56 | ~~TASK-274~~ | low | **Done.** Two sidebar entries named Trash confused readers |
| 57 | ~~TASK-230~~ | low | **Done.** A folder that the server refused to open was skipped without a message |
| 58 | ~~TASK-231~~ | low | **Done.** relabel could remove the label of a folder that it could not check |
| 59 | ~~TASK-275~~ | low | **Done.** A refused header request still made relabel remove a label |
| 60 | ~~TASK-276~~ | low | **Done.** A folder list with a warning could drop cached Active mail |
| 61 | ~~TASK-277~~ | low | **Done.** A test could read the real keychain and open a consent page |
| 62 | TASK-278 | medium | Found in the review of TASK-261: mail of a second server with the same account name can be skipped; changes what the index stores, so it needs sign-off and a PR |
| 63 | TASK-279 | low | Found in TASK-254: one busy lock on a label file ends a whole run, mainly on Windows |
| 64 | TASK-280 | low | Found in TASK-262: a Gmail renewal that fails during a download still prints Google's raw answer |
| 65 | TASK-281 | low | Found in TASK-233: reading the Active cache fails on Windows |
| 66 | TASK-282 | low | Found in TASK-233: verify --fix opens the archive before it takes the lock |
| 67 | TASK-283 | low | Found in TASK-262: a Gmail source that cannot sign in stops the download of the sources after it |
| 68 | TASK-284 | low | Found in TASK-254: one file name that is not UTF-8 breaks the Trash list |
| 69 | TASK-285 | low | Found in TASK-253: an MCP client without a secret cannot end its own access |
| 70 | TASK-286 | low | Found in TASK-255: an audio attachment in its own tab stays silent |
| 71 | TASK-287 | low | Found in TASK-245: active_exclude_folders knows only the encoded name of a folder |
| 72 | TASK-288 | low | Found in TASK-254: a label file that cannot move is reported wrongly |
| 73 | TASK-289 | low | One test fails on macOS with Python 3.10 to 3.12 |
| 74 | TASK-290 | medium | Found in TASK-241: a download over Gmail IMAP can save a scheduled message before it is sent |

Correctness and data loss come before security, then reliability, rendering,
features and decisions. Within a tier, cheaper fixes and fixes sharing code go
first. File new tasks into this table when they are created.

TASK-130 through TASK-137 (filed 2026-10-10) join the security tier after
TASK-127, ahead of all remaining To Do work. Message-content fixes come first
because they are local and change no request handling. TASK-135, TASK-136 and
TASK-137 change which requests or startups the server accepts, so each waits
for the maintainer to confirm the deployment before it lands. TASK-131's notes
record the sandboxed-iframe alternative to the point fixes in TASK-131,
TASK-133 and TASK-134.

TASK-138 (filed 2026-10-10) follows TASK-139 and re-evaluates that
alternative against the reasons 55d2fc8 gave for leaving the iframe. It
changes no production code; the point fixes land first.

TASK-139 (filed 2026-10-10) sits between TASK-137 and TASK-138. Its sanitizer
fix stops message content from submitting forms and changes no request
handling, so it needs no deployment confirmation.

TASK-140 and TASK-141 (filed 2026-10-10) follow TASK-138 because its
recommendation decides how much of TASK-140 stays a point fix. TASK-140 covers
the effects that TASK-131 and TASK-139 left open; TASK-141 is a rendering bug
in the same scoping code and comes after it.

TASK-142 (filed 2026-10-11) was scheduled ahead of TASK-140 by the maintainer
on 2026-10-15. The frame contains every reader-side TASK-140 effect, so
building per-feature reader rules first would leave code the frame makes
redundant. Before TASK-140 starts, narrow it and TASK-141 to the PDF path,
which keeps direct embedding.

TASK-162 through TASK-168 (filed 2026-12-22) follow TASK-161, which found
them. TASK-162 to TASK-166 change the text that is indexed, so existing mail
benefits only after a full index rebuild. Land them before one rebuild.
TASK-169, found by TASK-162, needs the same rebuild. So does TASK-167: adding
completions at query time returned unrelated mail, and its recommended fix now
adds unstemmed words to the index.

TASK-206 through TASK-212 (filed 2026-12-25) come from running the same
searches in ownmail, Gmail and Apple Mail on a real archive. TASK-207 and
TASK-210 change indexed text, TASK-212 changes the index too, and TASK-211 may,
depending on the option chosen. Land them before the next index rebuild.

TASK-251 through TASK-268 (filed 2027-01-01) come from the security audit of
2027-01-01. The maintainer called TASK-251 a high priority, so it sits ahead
of every task that is not yet started, although the tiers above would place it
after the open correctness fixes. The others follow all rows already listed,
in the order of the audit: the three medium findings and the approval decision
first, then the low findings. The maintainer signed off on TASK-251, TASK-253,
TASK-254, TASK-261, TASK-262 and the rest of TASK-264 on 2027-01-01. TASK-253
asks for a code from the host for each request, and TASK-255 only corrects the
text. TASK-269 is the maintainer's
request for a guide to a secure always-on setup. It follows the audit tasks
because it describes what TASK-251 to TASK-253 add.

TASK-272 (filed 2027-01-01) is the maintainer's request for a Microsoft sign-in
on the IMAP provider. It comes last because it is a feature, and because many
organizations must approve the app before their users can sign in. The
maintainer closed it the same day, because no mailbox is available to test it.

TASK-273 and TASK-274 (filed 2027-01-01) come from the maintainer's question
about the two Trash entries in the sidebar. TASK-273 can lose mail, but only
when an operator runs `reconcile --apply`. Do it together with TASK-265, which
changes the text of the same command.

## Keeping this current

If a task's priority, scope, or dependencies change materially, update its
`milestone`/`ordinal` (via `backlog task edit <id> -m <milestone> --ordinal
<n>`) and amend this doc's rationale — don't let the two drift apart.
