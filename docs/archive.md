# Archive storage and maintenance

[Back to README](../README.md)

## Storage

Ownmail stores messages as standard `.eml` files, organized by source and date.
JSON sidecars retain labels alongside those files. SQLite stores a searchable
index.

```text
archive/
├── ownmail.db
└── sources/
    └── personal/
        └── 2026/
            └── 01/
                ├── 20260115_143022_a1b2c3d4e5f6.eml
                └── 20260115_143022_a1b2c3d4e5f6.json
```

A new message never replaces an existing file. If its name is taken, it gets a
number, such as `20260115_143022_a1b2c3d4e5f6_2.eml`. This happens when you import
different copies of one message for several accounts.

This is a synthetic layout. Preserve both message files and sidecars in backups;
the database can be rebuilt from the archive. Keep a copy of your configuration
as well. These files can contain sensitive information; ownmail does not encrypt
them. A separate `db_dir` can place the index on a faster drive while the archive
stays on external storage.

Mail that you move to ownmail's Trash goes to the `trash` folder of the archive.
It is deleted when you empty Trash or delete the message forever, or when `serve` or
`download` starts after it has been in Trash for more than 30 days. Mail that you
restore and move to Trash again gets a new 30 days. These actions delete only
messages that are in Trash, and only message files (`.eml`) in that folder with
their labels. Moving mail to Trash and restoring it work only inside the archive.

A message stays where it is and is reported when its index entry leads elsewhere,
for example through a symbolic link to another folder, or names a file that
another message has too. Restoring a message whose file is missing is refused. If
a file at its original place could be the message, ownmail compares it with the
stored hash first.
The archive folder itself can be a symbolic link, but its `trash` folder cannot be
one: mail then cannot move to Trash.

If a deletion removes the message file and then fails, the message is reported
separately. It stays listed in Trash until the next deletion removes the rest. An
error of the whole index, for example when it is locked, or Ctrl-C ends the run after
a report of what was not done.

Captured labels preserve organization, such as Projects or Receipts. Mailbox
status is omitted: IMAP message flags are not saved, and Gmail API system labels
`UNREAD`, `STARRED` and `IMPORTANT` are filtered before names are stored. IMAP
folders advertised as starred or important status views and Gmail's corresponding
special labels are omitted too. Ordinary folders or user labels with similar
names remain organizational labels. Inbox, Drafts, Sent, Trash and Spam still
participate in lifecycle decisions; category labels remain organizational.
See [Gmail labels](https://developers.google.com/workspace/gmail/api/guides/labels)
and [Gmail IMAP special-use folders](https://developers.google.com/workspace/gmail/imap/imap-extensions).

This capture policy does not rewrite existing sidecars or remove local labels.
Previously captured status labels remain part of those owned snapshots.

Active mail has separate, disposable storage. By default, an archive named
`archive` uses the sibling directory `.archive-active`. Set the top-level
`active_cache_dir` to use another directory. It must be outside the archive,
must not contain the archive, and must be empty or an existing ownmail cache for
that archive. Relative paths use the working directory.

The cache contains message files, JSON metadata and refresh status, and its own
rebuildable search index. It can be recreated from mail still on the server;
its presence never makes a message archived or eligible for server cleanup.
Existing archive files, sidecars, database schema, and local Trash stay unchanged.

## Choosing labels for new captures

Each Gmail API or IMAP source can set `exclude_labels` to an exact-name list,
empty by default. Use it for recurring labels you do not want to inherit;
local editing remains available for one-off changes. For example, add this
to an existing source:

```yaml
exclude_labels: [CATEGORY_UPDATES, Waiting]
```

**Omitted labels are not saved as owned label metadata. Rebuild cannot
recover them, and removing the option later does not restore them.** You may
still add those names locally. Existing owned snapshots and local edits are
unchanged, including a saved sidecar awaiting an index retry. An intentional
empty label set remains authoritative for rebuild and `update-labels`.

**Omitted names are also no longer filing evidence for a later `reconcile`
preview.** For example, if `Saved` later becomes an excluded folder, a snapshot
with `Saved` and `Waiting` is report-only because `Waiting` shows filing; if
`Waiting` was omitted, the snapshot can become a bin candidate. Preview remains
the default. Moving it requires a separate `reconcile --apply`; existing Trash
expiry rules then apply. The option does not change reconciliation rules or
the explicit `relabel` repair operation.

Names match exactly as that provider supplies them for capture: Gmail label
names or IMAP folder/label names, including Gmail-over-IMAP. Case, whitespace,
punctuation and Unicode are preserved; `CATEGORY_*` is a literal name, not a
wildcard. Unmatched names have no effect. Existing mailbox-status filters still
run, and Gmail `include_labels: false` still omits all labels.

This option changes only labels on future captures, whether Active downloads are
enabled or disabled. Message contents, eligibility, lifecycle checks, Active
labels and tracking scope, and server cleanup remain unchanged, except that
[`prepare-cleanup`](#confirming-older-messages) does not confirm a message while
the server has a label that was omitted. This affects only messages without evidence
of a complete capture. The option does not make unknown Gmail states such as
`CHAT` eligible, or bypass failed label lookups. Changing the list does not
reset a cursor, rescan mail, or backfill existing captures. Unlike
`exclude_folders` and the `active_exclude_*` options, it does not exclude any
message from downloading or tracking.

## Editing labels

Open an archived message, choose **More message actions → Edit labels**, add or
remove individual labels, and select **Save labels**. Removing every label saves an
intentional empty set. Label names retain punctuation and whitespace.

Edits apply to the owned copy and never update a server label. The editor shows
the exact saved names, including historical `INBOX` and `DRAFT` labels that
navigation hides. Exact `UNREAD` is reserved for mail-client state and must be
removed before saving. Other system labels may be grouped in navigation.

The sidecar is saved atomically before the search index is updated. If the
editor reports that labels were saved but search could not be updated, save
again to retry indexing. You can edit labels while a command that writes sidecars
runs: each message is locked only while its sidecar changes. `ownmail rebuild --sidecars-only` also restores the
index from saved sidecars. Downloads, `update-labels`, and rebuilds preserve
edited labels, including an empty set. An unreadable existing sidecar blocks
editing so its other metadata cannot be discarded.
`rebuild`, `relabel`, and `update-labels` report an unreadable sidecar, leave it
unchanged, and continue with the next message. After you repair or remove the
file, run `ownmail rebuild --sidecars-only`. Removing it discards its metadata,
and the next run creates a new sidecar from the indexed labels.

Cached Active messages have no local label editor or local Trash action. Manage
them in the mail client.

## Download filters

Active mail is disabled by default. When `active_downloads` is omitted or
`false`, downloads use the original incremental archiver, including its existing
`exclude_roles` and `exclude_folders` filters. The default role exclusions are
Inbox, Drafts, Trash, and Spam. This path makes no Active requests and does not
open, rebuild, or update the Active cache.

An entry of `exclude_folders` is the full name of a folder, in exact letter case. It can
be the name that mail programs show, such as `R&D`, or the encoded one that IMAP sends,
such as `R&-D`. `cleanup`, `prepare-cleanup` and `reconcile` match it in the same way. An entry such as
`2024` is taken as text. A date, `true`, or a number in another form, such as `0123`, is
refused until it is in quotes.

Set `active_downloads: true` per source in `config.yaml` to enable the following
lifecycle. It caches **Inbox**, **Drafts**, other observed unfinished mail, and
messages with unconfirmed state.
Active copies follow confirmed server edits. Confirmed deletion, Trash, or Spam
retires the cached copy after a complete server listing with no failed message
reads. Failed or partial listings defer removals and show unconfirmed freshness.
Trash and Spam take precedence over Inbox or unfinished outgoing state, which
takes precedence over Sent or filing labels.

Ordinary filed and Sent mail can enter the archive after a fresh current-state
check finds no Active, discarded, or unrecognized state. Capture completes only
when the contents and configured label snapshot have been saved successfully.
Unrecognized states and failed checks hold the affected message for a later run.

| Provider | Active and unfinished-state detection | Capture eligibility |
|---|---|---|
| Gmail API | Current `INBOX` and `DRAFT` labels | Filed and Sent mail with recognized system labels or verified user labels is eligible. Unknown system labels and failed required label-catalog reads hold affected messages. |
| Gmail over IMAP | Current Gmail labels, `\Draft`, advertised `\Scheduled` folder membership, `$SubmitPending`, and Gmail's `in:scheduled` search | Filed and Sent mail is eligible after complete identity, flag, and label reads. Unrecognized system labels, mailbox attributes, or flags that start with a backslash remain held. |
| Standard IMAP | Inbox/Drafts folder roles, `\Draft`, advertised `\Scheduled`, and `$SubmitPending` | Other successfully checked mail is eligible. Unrecognized mailbox attributes or flags that start with a backslash remain held. |

Gmail's unread, starred, important, category, and verified user labels do not
make a message Active. The published [Message schema](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages#Message)
has no dedicated Scheduled field, and ownmail has not verified Gmail's Scheduled
API semantics. Capture and refresh operate on the state visible to the provider;
they cannot guarantee detection of hidden or unadvertised unfinished states.

IMAP's [`\Scheduled` attribute](https://www.rfc-editor.org/rfc/rfc9979.html#section-8.2)
and [`$SubmitPending` keyword](https://www.rfc-editor.org/rfc/rfc5550.html#section-5.10)
keep a message Active without assigning it a Drafts role. `$SubmitPending` wins
even when `$Submitted` or Sent is also present. Folder names such as `Outbox` or
`Submission` alone do not establish these roles. Every other keyword, such as
`$Forwarded`, `$NotJunk`, `$purchases`, or a tag you made yourself, is an
ordinary tag and does not hold a message. If a server marks unsent mail outside
Drafts only with its own keyword, ownmail archives that mail as if it were
filed. Optional server attributes only describe state the server advertises. A Gmail IMAP label spelled
`\Scheduled` alone stays unconfirmed; ownmail recognizes the advertised folder
attribute and checks membership through the message's immutable Gmail ID.

Gmail over IMAP shows a message set with **Schedule send** only in All Mail, without a
label, a flag or a folder that tells it apart from filed mail. This was seen on one
account in January 2027; Google does not document it. Downloads therefore ask Gmail's
`in:scheduled` search about each message that looks finished, when they list mail and
again after they read the message. A message that the search finds stays Active until it
is sent. If the search fails or leaves a message out, the message is not saved until a
later check succeeds.

To opt out, remove `active_downloads` or set it to `false`. The next download
uses ordinary incremental archiving. Existing cache contents remain readable
and searchable, with their original check time and a disabled status. Opt-out
neither promotes cached messages to owned mail nor removes cached or owned files.
Re-enable with `true` and run a download to refresh the cache. Until then, its
last-check timestamp still describes the earlier observation.

For opted-in sources, `exclude_roles` remains accepted but cannot authorize
capture of unfinished mail. IMAP `exclude_folders` stops downloads from the
named folders while lifecycle metadata checks continue. Use the separate Active
scope options when new eligible mail should still be archived:

```yaml
sources:
  - name: personal
    type: imap
    # Existing account, host and authentication settings go here.
    active_downloads: true
    active_exclude_folders: [Archive]
```

For a Gmail API source, use `active_exclude_labels: [Saved]` instead. Names must
match the server exactly; these are literal names, not patterns. Gmail has no
built-in Archive label: filed mail is already outside its narrowed Active scan.
A custom Archive label can be excluded by its exact name. Unknown exclusions
fail the Active scan so a typo cannot silently change its scope. Gmail label
names containing quotes or backslashes cannot be used in this filter.

Exclusions apply only to Active tracking. New eligible messages there are still
archived. Existing excluded cache entries remain stale and readable; they are
not fetched just to refresh the Active view. If an excluded candidate is still
unfinished or its state is unknown, the capture cursor is retained unless the
provider already records its later departure from an excluded role. This keeps
completion discoverable, but can repeat candidate checks until the state is
resolved.

Gmail captures labels by default. If a required label lookup fails, the message
remains uncaptured and a later download retries it; other messages can still
finish. A confirmed empty label set is valid. Setting `include_labels: false`
explicitly omits Gmail labels and saves an empty label sidecar. Downloads never
refresh the labels of an already archived copy.

Capture requires a fresh, identity-matched read that confirms eligibility from
observed state and a successful save of the contents and configured label
snapshot. An unrelated listing or folder failure can leave the Active view
incomplete while a confirmed message is captured. Failed candidate state,
content, label, or storage operations remain retryable. Each successful capture
freezes the owned snapshot. Thread activity affects cleanup, never capture.
Capture sidecars retain identity and capture time so `scan` and rebuilds can
restore the index. A newly captured message without a usable Date header uses
its capture time for search ordering; the original message headers stay intact.

### Refreshing and searching Active mail

`ownmail download`, **Settings → Downloads → Download now**, and scheduled web
downloads run the same lifecycle. Scheduling uses the existing
`web.download_interval_minutes` setting and defaults to Off; see
[browser downloads](../README.md#download-from-the-browser).

With Active disabled, request behavior matches the original incremental path.
With Active enabled, all providers use the same policy: track Inbox, drafts,
observed unfinished mail and uncertain states; archive newly eligible mail
incrementally. Ordinary retained filed mail does not need a repeated metadata
fetch or an explicit Archive exclusion.

Gmail API uses label queries and history. IMAP combines new UIDs with server-side
draft and keyword searches, plus the unresolved identities from the previous
pass. Inbox, Drafts, advertised scheduled folders and folders with uncertain
attributes still get complete state checks. If the server's flag catalog is
missing, cannot be interpreted safely, or targeted searches fail, that folder
falls back to a full metadata scan. State the server does not advertise cannot be discovered through
these searches. This limitation matters when determining whether uncaptured
mail is finished. An already-owned filed message does not need flag-change
tracking to maintain its archive: later server changes do not update that owned
snapshot. See [IMAP searches and flags](https://www.rfc-editor.org/rfc/rfc9051.html#section-6.4.4).

Gmail over IMAP uses immutable Gmail identities to find formerly unfinished
messages in All Mail after they leave a scheduled or draft folder. Special-folder
membership checks still apply before capture. All Mail is an aggregate folder:
excluding it does not exclude Inbox or Drafts from their separately selected
folders.

IMAP replaces its unresolved identity set each pass. An unfinished message in an
excluded folder can remain retryable while unrelated arrivals advance the cursor.
A first run, a checkpoint from the older full-scan implementation, expired Gmail
history, or changed IMAP UIDVALIDITY can require a broader capture scan.

Active capture cursors are stored per source and account in the disposable cache.
Removing that cache forces a fresh capture scan. Changing the Active scope also
rechecks capture candidates so unfinished mail cannot be stranded behind a cursor.
Successful, unfiltered passes advance the capture cursor. Failed or interrupted
passes keep completed saves and retry from the previous cursor. Date filters
constrain capture while Active tracking still covers its configured scope; a
date-filtered run is marked incomplete. Verified owned messages and unchanged
Active contents can skip body downloads, but opted-in lifecycle checks still
cost more than an unchanged ordinary incremental pass.

Ordinary search includes Active and Archived mail. `is:active` selects cached
live copies, including unconfirmed states; `is:archived` selects owned copies.
Unknown `is:` values are search errors. An owned message that returns to Inbox
stays Archived: its contents, labels, and local Trash state are unchanged, and
no second Active copy is kept. Stable owned identities skip live body downloads.
If an IMAP move changes the identity, exact downloaded contents can establish
the match instead. A changed identity with different contents cannot safely be
assumed to be the same message.

Refreshes remove older duplicate Active copies after verifying their owned
files, even when server listing fails or the cache entry is outside Active
scope. Missing, damaged or ambiguous local matches keep the cached copy.
Historical `INBOX` or `DRAFT` labels never reactivate an owned message.

Active rows and the reader name the folder that holds the message on the mail
server, and the reader shows the last check time. Incomplete or disabled
refreshes keep that age visible and mark the state unconfirmed. The Active
sidebar counts cached entries, including stale entries. Older duplicate entries
can remain until the next refresh; read-time consolidation hides verified matches
in ordinary results during that transition. Download status reports
archived and Active-refreshed counts separately. A completed archive pass does
not establish that the Active view is current.

## Server cleanup

Cleanup is a separate, optional command. Downloads and scheduled downloads never
run it. Select one configured source; preview is the default:

```bash
ownmail cleanup --source personal
```

The sweep includes previously archived messages and reports each outcome with
its reason and check time. It reads the existing index, including a configured
`db_dir`, without creating or rebuilding it. Eligibility requires all of these:

1. A current owned `.eml` and readable sidecar stored as regular files in the
   selected source, with matching hashes, source/account identity, and durable evidence
   that the required capture metadata was saved.
2. A matching authenticated account and a fresh server message whose identity
   and raw contents correspond to the owned copy. On IMAP the identity is the
   folder, its UIDVALIDITY, and the UID; Gmail's own message ID must also match.
3. A current message state that is neither Active nor unrecognized, and a
   conversation that passes the [thread check](#thread-protection-for-server-cleanup).
   A candidate already in Trash or Spam stays held.
4. A final local check after the server reads, confirming the owned copy still
   qualifies immediately before an apply request. An apply run then flushes the message
   file, its sidecar, and their folder to disk, and holds the message if the disk reports
   an error.

Active caches, local Trash, missing or changed copies, and incomplete capture
metadata never qualify. Legacy sidecars without evidence of a complete capture
remain held, even if their label list is empty, until `prepare-cleanup` confirms
them. Cleanup does not replace local labels with server labels or modify owned
files.

An IMAP server can be cleaned up when it lists the UIDPLUS extension, marks exactly
one folder with the `\Trash` attribute, and has an Inbox and a Drafts folder that
ownmail recognizes. [Gmail over IMAP](#gmail-over-imap) needs the same folders and All Mail,
and the MOVE and X-GM-EXT-1 extensions instead of UIDPLUS.

An IMAP server must also report a size for each message that equals the size of its
contents, and send the contents without a warning. Otherwise the message stays on the
server, because the owned copy could be only
[the first part of it](#messages-that-a-server-cuts-short). On a server that reports
wrong sizes, `cleanup` and `prepare-cleanup` therefore hold messages.

### Confirming older messages

Earlier versions, and current downloads with `active_downloads` off, save labels
without recording that the list is complete. To let cleanup consider those
messages, compare them with the server:

```bash
ownmail prepare-cleanup --source personal
```

The command reads every message that has no evidence of a complete capture. For the
Gmail API it uses the existing `gmail.readonly` login; for IMAP, the password of the
source. It confirms a message when all of these are true:

- The server returns the same message ID and identical contents for the account.
  An older IMAP copy records only its folder and UID, so the identical contents
  show that the UID still names the same message. The confirmation adds the
  folder's UIDVALIDITY, and for Gmail its message ID.
- The message is finished: not in Inbox, Drafts, Trash, or Spam, and without a
  system label that ownmail does not recognize.
- Every label that the server reports is saved locally, also if `exclude_labels`
  or `include_labels: false` leaves it out of new captures. On IMAP the label is
  the folder name. Read, starred, and important status are not compared.

It then adds a `confirmed` entry to the JSON sidecar. Messages, saved labels, the
index, and server mail stay unchanged. The entry is valid only for that source,
account, message ID, and file contents, and `cleanup` still makes all of its own
checks. As with newer captures, later label changes do not cancel it: a label
added in Gmail after the confirmation is not saved before cleanup moves the
message.

Other messages stay held and are listed with the reason. For a label that exists
only on the server, add it to the archived message or remove it on the server,
then run the command again. Mail from `import`, and mail that `scan` added without
a capture record or a confirmation, has no server message ID and stays held.

#### Messages that were moved to another folder

On an IMAP server other than Gmail, the folder and UID name a message, so they no longer
find one that was moved to another folder after the download, or whose folder was
renamed. `prepare-cleanup` looks for these messages in all folders except Trash, Junk
and those that only show mail from other folders. It does this for every archived
message that left its place, also if it was confirmed before or has a newer capture.

It reads a few headers of all messages once, such as `Message-ID` and `Date`. It reads
them again if a folder returns or changes during the run, or for a message that was
downloaded after that. It then compares the full contents of each message where they are
the same. If exactly one message has the same contents, the `confirmed` entry records
its new place, and `cleanup` checks that place as it checks any other, and also that
`exclude_folders` still does not have the folder. This setting does not hold a message
that never left the folder it was downloaded from. The archived labels stay as they are,
because changes on the server after the download do not change the archive. An older
message needs the folder that it was saved from as a label; the new folder is not added.

The message stays held, and the reason names the folders, if:

- Several messages have the same contents.
- A folder could not be searched completely, because it could have a second copy.
- `exclude_folders` has the new folder.

Messages that were already confirmed and are in no other folder count as confirmed without
a further note, because `cleanup` itself moves messages to Trash.

If a folder could not be searched completely, the run ends with an error that names it,
because a moved message can be missed. A message is reported as an error if the server
could not return one that has the same headers, for example because it was moved during
the run. In both cases, run the command again.

A message is not found if the server changed its contents, or if its headers are so damaged
that ownmail and the server read them differently. It then stays on the server.

Because only the contents count, a copy that you made in another folder becomes the
message's new place once the original is gone, for example after a cleanup. If you
restore a message from Trash to another folder, the next `prepare-cleanup` also confirms
it there, and `cleanup` can move it again.

#### Stopping and continuing

You can stop the command with Ctrl-C. The next run continues with the messages
that are not confirmed yet. It stops when a full batch of messages fails (50 for the
Gmail API, 25 for IMAP), for example without a network connection or free disk space.

### Authorizing cleanup

An IMAP password already allows changes to the mailbox, so an IMAP source has a
switch in the configuration instead of a second login. `--apply` refuses the
source without it; previews and `prepare-cleanup` work either way:

```yaml
sources:
  - name: work_imap
    type: imap
    allow_cleanup: true
```

For the Gmail API, downloads and cleanup previews use the existing `gmail.readonly` login.
To grant separate cleanup access for a configured Gmail API source, run:

```bash
ownmail authorize-cleanup --source personal
```

This command opens Google consent and requests `gmail.modify`. Google's
[scope definition](https://developers.google.com/workspace/gmail/api/auth/scopes)
grants broad access to read, compose, send, and modify mail. Ownmail uses that
access to verify and move eligible copies to server Trash; it does not send mail
or hard-delete messages.

Authorization checks the granted scope and signed-in account before saving a
separate credential under `oauth-token-cleanup/<account>` in the `ownmail`
keychain service. The existing `oauth-token/<account>` credential remains for
read-only downloads and previews. The command uses the configured Gmail client
credentials, requires no archive, and does not run cleanup.

### Applying and retrying

After allowing cleanup for the source, explicitly request apply:

```bash
ownmail cleanup --source personal --apply
```

For the Gmail API, apply loads or refreshes the saved cleanup credential and never
opens browser consent automatically. Missing, revoked, or insufficient authorization
stops the run with guidance to use `authorize-cleanup` again. Connection failures are
reported separately. Neither downloads nor previews request cleanup access.

Apply moves eligible messages to server Trash and never hard-deletes.
Individual verification failures are reported while other candidates continue.
An account-verification failure or denied apply request stops that source's run.
The summary separates eligible, held, confirmed Trash moves, and errors.

After an interruption or uncertain response, rerun the command. Each attempt
rechecks local evidence and current remote state, so copies already in Trash
are skipped. The Trash request has no automatic retry, and an unconfirmed
response is not reported as a successful move. Preview results reflect their
check time; a later apply rechecks all conditions.

The single-attempt Trash request of the Gmail API requires direct HTTPS access to
`gmail.googleapis.com` using Python's default certificate trust. It does not use
the Gmail discovery client's proxy or custom certificate settings.

On an IMAP server other than Gmail, apply opens the message's folder, checks
UIDVALIDITY and the message flags once more, and moves that one UID. With
[UIDPLUS](https://www.rfc-editor.org/rfc/rfc4315.html), the server reports the UID of
each message that it puts in Trash:

- If the server also lists the
  [MOVE extension](https://www.rfc-editor.org/rfc/rfc6851.html), cleanup uses
  `UID MOVE`.
- Otherwise it copies the message to Trash and requires the server to report the
  copy. It then marks the original `\Deleted` and erases that one UID with
  `UID EXPUNGE`. A plain `EXPUNGE`, which would also erase other messages marked as
  deleted, is never used.

Cleanup holds the message if the server reports during this last check that a message
became a draft or was marked as deleted, or that the folder has a new UIDVALIDITY. It
also holds the message if the server gives a warning on opening or searching a folder
that cleanup needs, because a linked draft or reply can be missing. If the new
UIDVALIDITY comes after the copy to Trash, the run stops and the original stays. If it
comes after the original was marked `\Deleted`, the run stops without erasing it, and the
error asks you to check the folder for a message with this mark.

Afterward it checks that the UID is gone from the folder. Some servers, such as iCloud,
send no result when a search finds nothing. Cleanup then asks for a count and accepts
only an explicit zero. This needs the
[ESEARCH extension](https://www.rfc-editor.org/rfc/rfc4731.html); without it, the run
stops after the first move. A move or copy that the server does not report counts as an
error, also if the message did reach Trash.

The run stops if the connection is lost or the server rejects one of these commands as
invalid. It also stops if the server does not report a copy, or if cleanup cannot
confirm after a copy that the original is gone, because each further message would
leave another copy in Trash. If the copy method stops halfway, one of these can remain:

- A copy in Trash with the original still in its folder. The next run copies the
  message again, so Trash holds it twice.
- A copy in Trash with the original marked `\Deleted`. Later runs hold the
  original as discarded; it goes away when a mail program erases deleted messages
  in that folder.

On these servers, the following messages stay:

- A message moved to another folder after it was archived, until `prepare-cleanup`
  [finds its new place](#messages-that-were-moved-to-another-folder).
- Copies of an archived message in other folders. Cleanup moves only the one
  that the archive recorded.
- Messages from a folder that the server rebuilt with a new UIDVALIDITY.
- Messages in a folder that only shows mail from other folders, such as one with
  the `\All` or `\Flagged` attribute, or in a folder without write access.

### Gmail over IMAP

A source with `host: imap.gmail.com` uses Gmail's
[IMAP extensions](https://developers.google.com/workspace/gmail/imap/imap-extensions),
which give each message and conversation an ID. Gmail shows a message in one folder
per label, and All Mail has every message outside Spam and Trash. Cleanup therefore
checks conversations in All Mail and moves only the copy there. It moves nothing while:

- All Mail, Drafts or Trash is not shown in IMAP. Turn on **Show in IMAP** for it in
  Gmail under **Settings > Labels**.
- All Mail has exactly 1000, 2000, 5000 or 10000 messages. These are the
  [folder size limits](https://developers.google.com/workspace/gmail/api/reference/rest/v1/ImapSettings)
  that an account can set, so messages of a conversation could be hidden. Turn off
  the limit under **Settings > Forwarding and POP/IMAP**. If it is already off, wait
  until All Mail has another size. A run continues when its own moves bring All Mail
  down to one of these sizes and no mail arrived since the last move.

Apply checks UIDVALIDITY and the message's conversation and labels once more, sends one
`UID MOVE` to Trash, and then looks for the message ID in both folders. It reports a
move only if the message is in Trash and gone from All Mail. If the folders do not show
whether the message was moved, the run stops. Cleanup never marks a Gmail message as
`\Deleted` and never expunges: the account's settings decide whether that archives,
trashes or permanently deletes the message.

These messages also stay on the server: those that ownmail saved from a label folder
because All Mail was not shown at the time, and those whose saved ID has an earlier
UIDVALIDITY of All Mail.

### Thread protection for server cleanup

Eligible messages enter the archive immediately, including replies in an ongoing
conversation. The provider's read-only thread check is separate from capture.
It holds cleanup eligibility while the candidate or another thread member is in
Inbox or unfinished outgoing state. On IMAP servers other than Gmail, linked
messages take the place of thread members, as described below. Trash and Spam members
do not hold the thread. An active thread has no expiry or age override. A later reply
protects copies still present; the check never restores removed copies or updates an
archived message's contents or labels.

The thread check supplies current identity, roles, observation time,
completeness, and a revision when available. Cleanup repeats the check before
each mutation, including across batches. Capture filters and configured label
omission never hide members from this check.

Provider limits:

- **Gmail API:** re-read the candidate and its complete thread through read-only
  API requests. Changed, malformed, missing, or failed responses hold
  cleanup eligibility. Inbox and Draft labels establish observed activity;
  successfully checked filed and Sent members can clear it. Unknown system
  labels and failed required label-catalog reads keep the thread held. The
  Scheduled API observation limit above also applies to thread checks. See
  Google's [label behavior](https://developers.google.com/workspace/gmail/api/guides/labels)
  and [Scheduled mail](https://support.google.com/mail/answer/9214606?hl=en).
- **Gmail over IMAP:** before every message, search All Mail for the conversation ID
  and read the labels and flags of each member. Members in Inbox, drafts, and members
  that are marked as deleted or have an unknown system label or flag keep the message
  held. So does a member that only the Inbox, Drafts or a `\Scheduled` folder shows, or
  that Gmail finds with `in:scheduled` or `in:snoozed`. Google does not document how
  scheduled and snoozed mail appears in IMAP. In a test in January 2027 a scheduled
  reply held its conversation; snoozed mail was not tested.
- **Other IMAP servers, including iCloud and mailbox.org:** IMAP has no
  account-wide conversation ID; the
  [THREAD extension](https://www.rfc-editor.org/rfc/rfc5256.html) covers one
  folder. Cleanup instead holds a message while any message in Inbox or Drafts is
  linked to it by the `Message-ID`, `In-Reply-To`, or `References` header.
  Archived messages complete the links, for example when a reply names only the
  message before it. Inbox and Drafts are listed again before every message. A
  failed or incomplete check keeps the message held, and so does an index in which
  some messages have no [grouping inputs](#thread-grouping). If
  `rebuild --threads-only` skips a message because its `.eml` file is missing or
  unreadable, all IMAP messages stay held until the file is restored and the command
  runs again, or until `ownmail verify --fix` removes a missing file from the index.

On these other servers, the check misses a linked message in these cases:

- The reply has none of these headers, or its mail program changed them.
- The reply does not name the message, and a message between the two has a
  malformed identifier or is not in the archive index, for example because it was
  never archived or a download was interrupted.
- The reply is in another account, or in a folder other than Inbox and Drafts.
- The message is unfinished but saved in an ordinary folder. Its `\Draft` and
  `$SubmitPending` flags count, but ordinary folders are searched for them at most
  every five minutes. [Special-use folder roles](https://www.rfc-editor.org/rfc/rfc6154.html#section-2)
  are optional, so a server may not mark the folder where such mail is saved. This
  also applies to a second Drafts folder whose name ownmail does not recognize.

After a miss, the archive still has the moved message. Other mail programs show
the conversation without it.

Each check is an observation, not a lock. Gmail's
[Trash API](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/trash)
has no conditional thread-revision parameter; activity can change after a final
check and before the Trash request. No atomic cleanup guarantee is made.

### Provider Trash behavior

Moving a server copy to Trash does not guarantee reclaimed storage or permanent
removal, and after the provider empties Trash only the archived copy is left.

- **Gmail:** Google documents permanent deletion after 30 days in Trash. Draft
  deletion has different recovery behavior, reinforcing the requirement to
  protect unfinished mail. See [Gmail deletion and recovery](https://support.google.com/mail/answer/7401?hl=en).
- **mailbox.org:** email is not automatically deleted while the account exists,
  except from Trash when automatic deletion is configured. Mail clients can
  apply their own deletion settings. There is no universal Trash retention
  interval. See [mailbox.org's retention policy](https://kb.mailbox.org/en/private/e-mail/will-e-mails-get-deleted-automatically/).
  In one real account, messages with a date more than about a month in the past
  were erased within hours after the move, and newer ones stayed. What erased them,
  the server or a mail client, is unknown.
- **iCloud:** Apple documents that messages in Trash are erased after 30 days, or
  sooner if another mail app is set to do so. Some users report that the 30 days
  count from the date of the message, so older mail would be erased soon after the
  move. A test on a real account did not show this: two messages from 2012 and 2013
  were still in Trash 33 hours after the move. See
  [Apple's description](https://support.apple.com/en-au/guide/icloud/mm6b1a7ab7/icloud).
- **Other IMAP providers:** the `\Trash` role specifies intended folder use,
  without a retention guarantee. Check the provider's policy before you set
  `allow_cleanup`.

An IMAP UID names a message only within its account, folder, and UIDVALIDITY
([IMAP identity](https://www.rfc-editor.org/rfc/rfc9051.html#section-2.3.1.1)), so
cleanup requires all of them and identical contents before a move.

## Reconciling existing mail

Changing Active settings does not remove already archived messages. The separate
`reconcile` command reviews archived mail against legacy role and folder filters:

```bash
ownmail reconcile
```

To move the reported messages to the archive's restorable Trash:

```bash
ownmail reconcile --apply
```

Messages carrying a real label alongside the rejected one are reported separately
and left alone. The command does not move messages without `--apply`, and it does
not convert them to Active cache entries. You can restore moved messages for 30
days, unless you empty the bin sooner. After that, `ownmail serve` and
`ownmail download` delete them permanently when they start.

Messages rejected only for an Inbox or Drafts label stay in the archive, and the
report counts them on their own line. Older versions downloaded mail on arrival,
so this label only says where the message was at that time. This also applies to
IMAP folder names such as `Entwürfe` or `INBOX.Drafts`. No setting changes it:
if you once archived your whole Inbox and later added `inbox` to `exclude_roles`,
or named the folder in `exclude_folders`, that mail still stays.

A message with an Inbox or Drafts label and a server Trash or Spam label, but no
real label, is moved. It stays if neither `exclude_roles` nor `exclude_folders`
excludes its Inbox or Drafts label, because that label then counts as a real one.

## Imports and resumable downloads

Import external `.eml` exports, or register files already inside the archive:

```bash
ownmail import /path/to/export
ownmail scan
```

Run `ownmail <command> --help` for source selection and dry-run options.

`scan` restores the account and server message ID of a file from its JSON sidecar.
Newer captures record them, and `prepare-cleanup` adds them to an older message that
it [confirms](#confirming-older-messages). A confirmation counts only if
`cleanup` would accept it: the source and account are in `config.yaml`, and the file is
in the folder of that source and has the confirmed contents. Any other message gets a
local ID and the account from `--account` or its From header, and cleanup holds it. So
does a message whose confirmed ID another message in the index already has, and a
message that `prepare-cleanup` confirmed in
[another folder](#messages-that-were-moved-to-another-folder) than the one it was
downloaded from. After a lost index, the next IMAP download can fetch a restored message
again, but it then finds the saved copy and stores no second one.

After an interrupted import, run the same command again. It uses the files that
are already saved and leaves no extra copies.

A file whose Message-ID and account are already in the archive is skipped as a
duplicate when its From, To, Cc, Date, Subject and body are the same. Headers
added by a server or an export tool are ignored. If any of these differ, both
messages are kept.

Downloads preserve completed saves. Press Ctrl-C to stop, then run
`ownmail download` again to retry unfinished work. An interrupted Active refresh
retains prior copies and remains incomplete.

### Searches with a server warning

An IMAP server can add a warning to a search, because it could not search every message
or for another reason, such as a nearly full account. Downloads continue. ownmail then
compares the search with the message count of the folder. If messages can be missing, it
downloads the ones that were found, and the next run checks the whole range again. A
refresh of Active mail is then marked incomplete.

If such a
search does not find an Active message or a message that waits for its capture, ownmail
keeps it, marks the refresh incomplete and looks for it again on the next run. So while
the warnings last, mail that left Inbox can stay in the Active view.

If the list of folders comes with a warning, a folder can be missing from it. ownmail then
keeps the Active mail of a folder that the list lacks, downloads mail from the listed
folders, and marks the refresh incomplete. The next run starts from the same position.

### Messages that a server cuts short

An IMAP server can send only the first part of a message. If the contents do not have
the size that the server reports, or the server reports no size or adds a warning,
ownmail asks for the next byte:

- If the server sends one, the message was cut short. A download reports an error,
  saves nothing of the message, and tries it again on the next run. `cleanup` and
  `prepare-cleanup` also report an error.
- Otherwise a download saves the message, because some servers report a wrong size
  for a complete one. `cleanup` and `prepare-cleanup` hold it.

If a server reports the size of the first part as the size of the message, without a
warning, ownmail cannot notice the cut.

## Thread grouping

ownmail groups messages into threads from their headers alone. Download, import,
scan and rebuild recompute the grouping once each run finishes or pauses, so a
message indexed since then, or removed since then, is reflected at the next of
those commands.

- Messages that share any `<...>` identifier in Message-ID, References or
  In-Reply-To join one thread, across accounts and including Active copies.
  An identifier has text on both sides of an `@`, so a placeholder such as
  `<unknown>` joins nothing. Identifiers compare exactly; malformed tokens and
  text inside `(...)` comments are ignored. Replies group through a referenced message even
  before that message is archived.
- Subjects never join messages. Messages with the same subject, or a `Re:`
  subject without References or In-Reply-To, stay separate. A reply whose
  subject changes stays in the thread of the messages it references.

The web interface lists one row per thread, called a conversation there. A row
appears when any of its messages matches the search, label or role. It leaves out
messages in ownmail's Trash and counts an archived message and its Active copy
once. `web.conversations: false`, or the setting on the Settings page, lists one
row per message instead.

Messages indexed before thread grouping existed have no grouping inputs and
appear as single messages. For owned mail, `ownmail rebuild --threads-only`
reads their headers from the `.eml` files and regroups. It stops cleanly on
Ctrl-C and resumes when run again, because it selects only messages without
inputs. `--force` re-derives the inputs of every owned message and starts over
on each run: an interrupted forced run keeps what it wrote, and the next one
processes those messages again. To re-derive a large archive in parts, combine
`--force` with `--pattern`. `--file` and `--pattern` limit either form to one file or to the
files whose path matches, as they do for the search index. Grouping always uses
the stored inputs of every message, so a limited run still joins the selected
messages to the rest of their threads.

Active copies get their inputs when ownmail next opens the Active cache, which
rebuilds the cache's index from its own files. `rebuild --threads-only` does not
open the cache. It groups Active copies by the inputs the cache last stored, so
an Active message cached before the upgrade still appears alone afterwards. To
finish upgrading an archive that has Active mail:

1. Run `ownmail rebuild --threads-only`.
2. Run `ownmail download`. For sources with `active_downloads: true`, it opens
   the cache and regroups when it finishes.

If Active downloads are off but the cache remains, load any page in
`ownmail serve` to open the cache instead, then run
`ownmail rebuild --threads-only` again. The upgrade is complete when the last
of these commands finishes.

## Search index

The index stores each message's text in a normal form, and searches use the same
form. Stored subjects, senders and previews keep their spelling.

- Case, accents and Unicode variants do not matter: `lodz` finds Łódź, `strasse`
  finds Straße, and fullwidth or decomposed text matches its usual form. Marks
  that make a different letter do matter, such as й and が.
- Chinese, Japanese, Korean, Thai, Lao, Burmese and Khmer text is matched by
  character sequence, so a word is found inside a sentence. It can also match
  across a word boundary.
- `*` matches words by their beginning, for example `invitati*`. Directly after
  punctuation or a character of the scripts above it matches the stem instead, so
  `team-meetin*` misses "team-meeting" but `team-meet*` finds it.
- Signs such as ™ and ㎡ are not searchable. Fractions and raised digits are
  separate numbers.

A new version of ownmail can change this form. `ownmail search`, `verify`, the
web interface and JSON search results then say that an older version wrote the
index. Until it is rebuilt, searches with accents, in the scripts above, or with
`*` can miss older mail, and hidden text of HTML mail, such as a page title, can
match. Run `ownmail rebuild` once to index all archived mail again. It leaves the
Active cache alone, whose index is renewed when `ownmail search` without `--json`
or a page of `ownmail serve` next opens the cache. JSON search and MCP only read the
cache, so they report an older index until then.
Ctrl-C pauses it, and the next `ownmail rebuild` continues. While it runs,
searches find only the mail indexed so far, except that a search that an exclusion
alone can satisfy, such as `-invoice`, also lists mail that is still waiting.

## Integrity verification

```bash
# Check file hashes, moved files, orphans, and database health
ownmail verify

# Repair index paths and stale entries, and rebuild full-text search
ownmail verify --fix

# Compare the local archive with its configured mail sources
ownmail sync-check
```

Plain `ownmail verify` changes nothing. With `--fix`:

- A moved or renamed file gets its new path in the index, unless it was moved into
  or out of the `trash` folder by hand. Use the web reader for that.
- An index entry whose file is gone is removed, and the next download of that
  account checks the whole mailbox again.
- Duplicates are removed. This is the only step that deletes mail files. A file is
  deleted only when another archived file holds exactly the same bytes. A copy
  outside Trash stays before one in Trash. Among copies in Trash, the one trashed
  last stays. Otherwise the newest stays. Labels that only the deleted copy had
  are lost. Its label file (`.json`) stays, so delete that file before you put
  different mail at the same path. An entry whose file was a link to the deleted
  copy goes with the next `--fix`. Files that differ, although the index records
  the same hash for them, are kept and listed, as are links, files that cannot be
  read, and copies whose name does not end in `.eml`. Run `ownmail rebuild`
  afterwards to restore the search index. If the command is killed, a file can
  keep the ending `.eml.duplicate`. The next `ownmail verify --fix` restores its
  name and continues, so do not give other mail files that ending.

Two rare cases to know about:

- If you permanently delete a message in the web reader while `ownmail verify --fix`
  removes its duplicate, both copies are gone.
- On a disk that distinguishes upper and lower case, two entries can have names that
  differ only in case and are hard links to one file. One entry is removed, and its
  name stays on the disk without a report.

Everything else is only reported: files whose content changed, `.eml` files anywhere
in the archive folder that are not in the index, and mail that carries a trash or spam label.

`ownmail verify --fix`, `ownmail scan` and `ownmail download` do not run at the same
time on one archive. The one that starts second stops with exit code 75, and can be
run again later.

Ctrl-C pauses `ownmail rebuild`, and the next plain `ownmail rebuild` continues,
also after `--force` or `--pattern`. With `--date-only` or `--threads-only`,
`--force` starts over on each run.

When only some messages are indexed again, for example with `--pattern`, search uses
their new text. The space of their old text in the index is not freed until
`ownmail rebuild --force` indexes all mail again.

An IMAP server that rebuilds a folder gives its messages new IDs. The next download
reads that folder again and skips each message whose file is already archived, byte for
byte. A copy that differs, for example in its `Received` headers, can be archived as a
second message.

Before that download, `sync-check` compares the archived messages of the folder with the
headers and sizes on the server. If archived messages remain that match nothing, it lists
the unmatched messages of the folder under "In rebuilt folders", because some of them can
be the same mail. This includes mail without a Message-ID. For Gmail over IMAP it lists
all mail there, because it reads no headers in All Mail.

If the server sends no UIDVALIDITY for a folder that had one, or a different one during
the run, new mail there cannot be told from archived mail. The download then reports an
error for the folder, archives nothing under its IDs, and checks it again on the next
run. A copy of the same message in another folder can still be downloaded. `sync-check`
lists the folder under "Could not check". With `active_downloads`, a refresh of Active
mail reads nothing from a folder without a UIDVALIDITY and is reported as incomplete.

If the server refuses to open or search a folder, the download also reports an error for
the folder and lists its mail on the next run. For a folder that only provides labels,
such as an excluded one, it prints the message but does not count an error. If a folder
can never be opened, add it to `exclude_folders` to stop the error. Folders that the
server itself marks as not selectable are skipped without a message. `relabel` also
lists folders that it could not check, and `--strategy server` keeps their labels.

If the server refuses to send the headers of some messages in a folder, the download
reports the same error and lists the folder again on the next run, but it still
downloads the mail. It cannot compare the messages without headers with their copies in
other folders, so the archive can get a second copy that differs only in its delivery
headers, and the labels of these messages can be incomplete. Mail that is already
archived is not downloaded again. In Gmail over IMAP, mail comes from All Mail without
this request, so only labels can be missing and no error is counted. `relabel` counts the
folder as one that it could not check.

A download from an IMAP server asks for at most 25 messages at a time, and for fewer if
they have more than 32 MB together. It uses the sizes that the server reports. A message
without a reported size is downloaded alone.

A message with a reported size over `max_message_mb` (200 if it is not set) is not
downloaded. Each run reports it as an error and downloads the other messages. As after
any error, the next run starts from the same position, so a higher limit gets the message.
Until then, each run lists again the mail that came after that position. Server cleanup
does not touch the message, because it only moves mail that is in the archive.

The name of an IMAP folder with more than 1000 characters is not saved as a label. Its
messages are saved without it, and the run names the folder.

See `ownmail verify --help` and `ownmail rebuild --help` for available checks and
rebuild modes.

## Repairing legacy labels

Older releases could append message IDs from a folded `References` header to
the `SENT` label. From a source checkout, preview the affected metadata with:

```bash
python scripts/repair_labels.py --archive /path/to/archive
```

Add `--database /path/to/ownmail.db` if the index is stored separately. Stop
downloads and other archive maintenance before applying a repair, and provide
a directory for the original metadata backups:

```bash
python scripts/repair_labels.py --archive /path/to/archive \
  --apply --backup-dir /path/to/label-repair-backup
```

The repair requires an exact match to the message's folded header and a valid
recorded file hash. It updates the JSON sidecar and database labels, preserves
other sidecar fields, and leaves `.eml` files unchanged. Interrupted repairs can
be rerun with the same backup directory. Values without matching evidence are
left for inspection; long names and names containing angle brackets are not
rejected on appearance alone.

Labels retain commas and whitespace during capture, indexing, and rebuilding.
For example, `label:"Receipts, 2026"` searches for one label. Rebuilding uses
sidecar labels when available and preserves indexed labels otherwise. Labels
already split by older code can be restored from an intact sidecar with
`ownmail rebuild --sidecars-only`. Without the original sidecar, the intended
label boundaries cannot be recovered reliably from the index alone.
