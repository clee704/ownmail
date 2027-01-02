# ownmail

**Your email archive, with a web interface for desktop and mobile.**

Keep your mail as standard `.eml` files on your own drive. Search across accounts,
browse labels, read HTML messages, and preview attachments in your browser.
Start or schedule downloads in the web interface. The command line also handles
downloads, imports, and archive maintenance.

The goal is to own your mail and remove server copies once they are no longer
needed by your mail clients. Read [Owning your mail](docs/philosophy.md) for the
product philosophy, Active ownership, and server-cleanup limits.

> **Development version:** This README describes `0.4.0-dev` on `master`.
> [PyPI currently provides 0.3.0](https://pypi.org/project/ownmail/), which has an
> older interface. Use the GitHub installation below for the features described here.

## Browse your archive

- **Search and navigate:** Full-text search, sender links, labels, attachment
  indicators, sorting, and pagination across your saved mail.
- **Follow conversations:** Lists show one row per conversation, which opens in
  place to show its messages. Settings can switch to one row per message.
- **Read on desktop or phone:** A collapsible sidebar becomes a navigation drawer
  on smaller screens. Add the site to your phone's Home Screen for app-style access.
- **Read messages and attachments:** View sanitized HTML, expand message details,
  print a message, and preview supported attachment formats or download the
  originals.
- **Choose your appearance:** Light, dark, or system theme, with adjustable desktop
  message and sidebar density, dates, time zone, and page size. In Settings, choose
  Comfortable, Standard (the default), or Compact spacing; density is saved
  automatically in your browser.
- **Control remote content:** Load remote images, fonts, audio, and video for a
  message or remember a trusted sender. Blocking is enabled by default.
- **Manage saved mail:** Select messages, move them to the archive's Trash, and
  restore them. `serve` and `download` delete messages that have been in this Trash
  for more than 30 days when they start, including those that `reconcile --apply`
  moved there. Selecting a conversation selects the messages that match the
  current view, and a separate action moves the whole conversation. Mobile
  selection supports a long press.

Your `.eml` files and JSON label sidecars preserve the archive; SQLite provides
its rebuildable search index. Downloads are incremental and resumable with Ctrl-C.
You can also import `.eml` exports from other mail tools.

For message bodies labelled Latin-1, Ownmail prefers UTF-8 when the complete
payload decodes as readable UTF-8; otherwise it retains Latin-1. Other usable
charset declarations keep their precedence. Undeclared bodies use best-effort
recovery, including short Korean text and text after long HTML preambles.

## Install

### Development version from GitHub

Requires **Python 3.10+**, **Git**, and [pipx](https://pipx.pypa.io/stable/).
For the web interface, also install a supported
[Node.js LTS release](https://nodejs.org/en/download) with npm: **22.22.2** or later
in the 22 line, **24.15** or later in the 24 line, or **26** or later. Connecting a
mail provider requires a working system keychain, or on a server the
[encrypted credential file](docs/setup.md#servers-without-a-keychain).

```bash
pipx install "git+https://github.com/clee704/ownmail.git@master"
```

`master` follows ongoing development and can change between installations.
To switch an existing pipx installation from PyPI to this version:

```bash
pipx install --force "git+https://github.com/clee704/ownmail.git@master"
```

To refresh an installation made from GitHub:

```bash
pipx reinstall ownmail
```

Reinstallation uses the original source and resolves dependencies again. It also
picks up new commits when the development version number has not changed.
After installing or reinstalling, run `ownmail setup --web` before `ownmail serve`
so the web interface's sanitizer dependencies match the new version.
For a source checkout or editable installation, see [Contributing](CONTRIBUTING.md).

### Published version from PyPI

To use the published 0.3.0 release with its web dependencies:

```bash
pipx install "ownmail[web]==0.3.0"
```

Follow the [0.3.0 README](https://github.com/clee704/ownmail/blob/v0.3.0/README.md)
for that version's behavior and requirements.

## Quick start

Run these commands from a directory where you want to keep `config.yaml`:

```bash
# Connect a mail provider and choose where to store the archive
ownmail setup

# Download eligible mail
ownmail download

# Open the archive in your browser
ownmail serve
```

Setup creates the configuration and stores credentials in your system keychain.
Choose IMAP for a provider that accepts an app password, or Gmail API with OAuth
for read-only Gmail access. See [provider setup and configuration](docs/setup.md).
Setup then installs the HTML sanitizer's Node.js dependencies for the web
interface, which needs npm and internet access.

The browser opens at <http://127.0.0.1:8080>. `ownmail serve` never installs
packages. If the sanitizer dependencies are missing or outside the versions this
ownmail requires, for example after an upgrade, the server refuses to start and
asks you to run `ownmail setup --web`. That command installs or refreshes only
those dependencies, without credential prompts. With them installed, local
reading and search work without internet; keep `ownmail serve` running while you
browse. A phone also needs a connection to that server. See
[browser and mobile access](docs/setup.md#browser-and-mobile-access), or
[Always-on setup](docs/always-on.md) for a server that runs all the time.

### Download from the browser

Open **Settings → Downloads** and choose **Download now** to run the same download
as `ownmail download`, using all configured sources and their existing filters.
The page shows the current source, archived and Active-refreshed message counts,
and failures with a brief reason. Counts cover the current run across all sources;
incomplete Active refreshes remain marked incomplete when capture finishes.
Command-line and web downloads cannot overlap for the same archive.

For automatic downloads, choose an interval and **Save schedule**. Available
intervals are 5, 15, and 30 minutes, 1 hour, 6 hours, and 1 day; **Off** disables
the schedule. The default is Off, and the saved interval survives server restarts.
Each interval starts after a full download finishes or the server restarts.
Keep `ownmail serve` running for scheduled downloads; the browser can be closed.
The interval is stored as `web.download_interval_minutes` in `config.yaml`.

While a schedule is on, opening a message list or returning to it also starts a
full download, unless one is running or finished less than a minute ago. While the
list stays visible, ownmail asks each source with
[Active mail](#what-gets-archived) about every 10 seconds whether mail entered or
left Inbox, and downloads only the sources where it did. The first of these checks
always leads to a download. If the download of a changed source fails, it is tried
again after 5 minutes while a list stays visible. Changes in other folders, to read or starred state, and to IMAP
mail that is only marked as deleted wait for the next full download.

The saved list shows at once. When a download finishes, new, changed and removed
messages appear in the open list without a reload, and your place, selected
messages and unsent search text stay as they are. A selected message is updated
after you clear its selection. If a download fails, the server cannot be reached
or you are signed out, the saved list stays and a line above it says so.

### What gets archived

Downloads use the original incremental archiver by default. Inbox, Drafts, Trash,
and Spam are excluded by the default download filters.

**Active mail is opt-in.** Set `active_downloads: true` on a source in
`config.yaml` to cache Inbox, Drafts, and observed unfinished mail for reading
and search. Active copies remain server-owned. Filed and Sent mail is archived
after a fresh eligibility check; unknown states remain uncaptured.

Remove that setting or set it to `false` to restore the original incremental
download path. Existing Active copies stay readable with a disabled/stale status;
downloads do not open or update their cache. Owned mail is preserved.

Opted-in sources use targeted Active checks and incremental capture by default;
ordinary retained Archive mail needs no manual exclusion. Optional
`active_exclude_folders: [Archive]` (IMAP) or `active_exclude_labels: [Saved]`
(Gmail API) also suppresses Active tracking for matching messages. New eligible
mail in those folders or labels still gets archived. See
[download filters and provider limits](docs/archive.md#download-filters).

## Server cleanup

Preview which archived messages could be moved to server Trash:

```bash
ownmail cleanup --source personal
```

Cleanup verifies the owned contents and capture metadata, the account, and
current message and thread activity. On an IMAP server other than Gmail, a message
is held while any message in Inbox or Drafts is linked to it. Cleanup reports held
messages and failures with reasons. Local contents and labels stay unchanged.

Messages saved by earlier versions, or with `active_downloads` off, have no record
of a complete capture and are held until the server confirms them. This reads each
of them from the server again and changes nothing there:

```bash
ownmail prepare-cleanup --source personal
```

To enable apply for an IMAP source, including Gmail over IMAP, set
`allow_cleanup: true` on it in the configuration. For a Gmail API source, authorize
cleanup:

```bash
ownmail authorize-cleanup --source personal
```

This opens Google consent for `gmail.modify`, a broad permission that allows
reading, changing, and sending mail. Ownmail uses cleanup access to verify and
move eligible server copies to Trash. Its credential is stored separately from
the read-only login used for downloads and previews.

Then explicitly request Trash moves:

```bash
ownmail cleanup --source personal --apply
```

For the Gmail API, apply uses the saved cleanup credential and never opens consent
automatically.
See [cleanup checks, authorization, retry behavior, and provider limits](docs/archive.md#server-cleanup).

## Search

Use the search box in the web interface or the same query syntax in the terminal:

```bash
ownmail search "invoice"
ownmail search "from:example.com"
ownmail search "subject:receipt"
ownmail search "subject:(hotel reservation)"
ownmail search "attachment:pdf"
ownmail search 'label:"Receipts, 2026"'
ownmail search "dinner (tonight OR movie) -cancelled"
```

Words also match their other forms: `reservation` finds "reserved". Quotes match
only the words as typed, next to each other and in that order, ignoring capital
letters, accents and punctuation. If the search index is from before exact
quotes, they match other forms too until you run `ownmail rebuild`. A `*` at the end
of a quoted `to:`, `subject:` or `attachment:` value still makes the last word a
prefix.

A word with one hyphen and the same word without it find each other: `wi-fi`
finds "wifi", and `wifi` finds "wi-fi". This applies to words made of letters
only, so dates and numbers match as written, and not to addresses or file names
such as `my-shop.com` and `e-ticket.pdf`. `"wifi"` in quotes finds only
"wifi", and `"wi-fi"` finds "wi-fi" and "wi fi". A quoted
prefix also finds the joined form: `subject:"etick*"` finds "E-Ticket". In
messages indexed by an older version, `wifi` does not find "wi-fi" until you run
`ownmail rebuild`.

```bash
ownmail search '"hotel reservation"'
ownmail search 'subject:"meeting"'
```

Put `--` before a query that is only an exclusion, as in `ownmail search -- -movie`.
The web interface includes search help with supported operators and examples.
Gmail operators that ownmail does not support, such as `in:sent`, are errors that
name the ownmail form when there is one. Put the text in quotes to search for it
literally.

`before:` and `after:` take a date with the year first, such as `2024-01-31` or
`2024/1/31`, or with the month first, as in `1/31/2024`. Dates start at midnight in
the `web.timezone` setting of the configuration, or in the computer's local time zone
without it. This is the same in the web interface, the command line and MCP.

Messages whose date ownmail could not read come after the dated ones when results are
sorted by date, oldest or newest first. A search with `before:` or `after:` leaves them
out, also in the negated form such as `-after:2024-01-01`. `ownmail list-unknown` lists
them. Sources with [`active_downloads`](docs/archive.md) give a message without a
readable date the time it was captured, so it is searched and sorted by that time.

A search can have up to 5,000 characters and 400 terms. One that runs longer than
15 seconds is stopped with a message. This mostly happens to searches with many short
prefixes, such as `a* OR b* OR c*`, in a large archive. `ownmail export` has the same
length limits but no time limit.

### Text inside attachments

Search also covers the text of attached text, HTML, Word, Excel and PowerPoint
files (`.docx`, `.xlsx`, `.pptx`), and of PDF files with an optional extra:

```bash
pip install 'ownmail[pdf-search]'
```

With pipx, run `pipx inject ownmail 'pypdf[crypto]>=7.4.2,<8'` instead. Older
Office formats, HWP files, text in images and scanned pages, and numbers in
spreadsheet cells are not searched. `attachment:` matches file names only. `ownmail
read` leaves attachment contents out, except for a message that is only a text or HTML
file. So do snippets, which also show attached plain text files and an attached HTML
page that stands in for a missing body.

A message that is only one file, such as a PDF from a scanner, counts as having that
attachment, so `has:attachment` finds it, and `attachment:` finds its name. Readable
text without a file name is the message itself, even if the sender declared it as
unknown data. A message declared as an image, sound or video, and a PDF, always counts
as a file. For archived mail that an older version indexed, run `ownmail rebuild` once.
The Active cache is indexed again when `ownmail search` or `ownmail serve` next opens it.

`ownmail download`, `import`, `scan` and `rebuild` read attachments as they index
a message. Mail that was indexed before, or before the extra was installed, needs
`ownmail rebuild --force`. Messages in the Active cache are searchable by
attachment contents only once they are archived.

Each command ends with a list of the attachments that it could not read or read
only in part, for example because they are damaged, encrypted or too large. The
messages themselves are indexed. `ownmail rebuild --debug` lists every such
attachment instead of the first 10. Per attachment, ownmail reads up to 32 MiB and
indexes up to 500,000 characters. The attachments of one message get up to about
15 seconds of processor time. These limits do not apply to plain text files, which
are indexed in full. Reading other formats needs macOS or Linux.

### JSON search

For scripts, JSON mode searches the existing archive and cached Active view:

```bash
ownmail search 'invoice' --json --limit 50 --offset 0
ownmail search --json -- '-is:active'
```

Stdout is one JSON document; configuration and search diagnostics go to stderr.
Success contains `results`, `pagination` and `index_outdated`. Each result has `id`, `sender`,
`subject`, `date`, `snippet`, `has_attachments`, `archived`, and `active`. Indexed
headers can be null. Snippets are capped at 200 Unicode characters; file paths
and full bodies are omitted. `active` is null for archive-only messages, otherwise
it contains `complete`, `checked_at`, `content_at`, `reason`, and `refresh_error`.
An archived copy can also have Active status; incomplete freshness stays explicit.

`--limit` defaults to 50 and accepts 1–500. JSON-only `--offset` accepts integers
from 0 to 2147483647. Pagination repeats these values and reports `has_more` plus
`next_offset` (null on the last page), using one lookahead row rather than an
expensive total. Ordering and Trash exclusion match ordinary search. Each
invocation takes its own read snapshots, so later pages can change if mail changes.
Empty results succeed with exit status 0. Query/FTS errors, bad pagination, missing
prerequisites, and unexpected failures return `{"error":{"code":"...","message":"..."}}`
with codes `invalid_query`, `invalid_pagination`, `search_stopped` (the time limit),
`unavailable`, or `search_failed` and exit status 1; Ctrl-C returns `search_failed` and status 130. CLI syntax/help
handling retains the normal argparse behavior.

`index_outdated` is true when an older version of ownmail wrote an index that the
search read, so some messages can be missing. Run `ownmail rebuild` for archived
mail. The index of cached Active mail is renewed when `ownmail download` or
`ownmail serve` next opens it.

JSON search requires existing compatible indexes. It opens live SQLite data
read-only, including committed WAL contents; normal WAL/SHM coordination files
may be updated. It does not initialize or migrate databases, rebuild the Active
index, modify substantive archive/cache/configuration/credential contents, or
contact mail servers. A missing or inconsistent index reports `unavailable`
instead of repairing it. Concurrent Active changes also report `unavailable` so
the command can be retried. The human-readable default is unchanged.

### Read a search result

Use the exact `id` from JSON search to read its locally available message:

```bash
ownmail read 'MESSAGE_ID'
ownmail read 'MESSAGE_ID' --body-limit 5000
```

The command always emits one JSON document. Success includes `id`, decoded
`sender`, `subject`, combined `recipients` (To/Cc/Bcc), `date`, `body`,
`attachment_names`, `archived`, and `active`. Ownership and Active freshness use
the same fields as search; an owned copy can also have an Active server copy.
Reading an ID resolves that local copy directly, even if it no longer matches
the earlier query. Missing or changed cached content reports an error; no server
fetch is attempted. Each command takes a new snapshot.

Body text prefers plain text and otherwise extracts text from HTML without
loading images or other remote content. Attachment contents, including attached
messages, are excluded, except that a message that is only a text or HTML file has
the text of that file as its body. Names remain separate list items even when they
contain commas. Valid declared UTF-8 is decoded strictly, preserving all Unicode text;
other declarations and malformed encodings use the existing recovery helpers.
The body defaults to at most 20000 Unicode characters; `--body-limit` accepts
1–100000. `body_limit` repeats the requested cap and `truncated` explicitly says
whether body text was omitted. The cap applies to body text, not headers or the
attachment-name list. Full message bytes must be locally readable to parse MIME.

`original` contains the selected message's local `file:` URI and media type
`message/rfc822`, so it can be opened in a mail client. This explicit reference
includes its local archive/cache path; cached files may disappear after refresh.
No HTML and no other attachment content is returned. Existing compatible indexes are
required under the same live read-only contract as JSON search: normal SQLite
WAL/SHM coordination writes are permitted, but substantive data is unchanged and
no initialization, migration, cache rebuild or credential access occurs.

Success exits 0. Errors use the same `error.code`/`error.message` envelope and
exit 1: `invalid_id` for an empty ID, `invalid_limit` for a bad body cap,
`not_found` for an unknown ID, `unavailable` for missing/unreadable files or
prerequisites, `parse_failed` when MIME parsing fails, and `read_failed` for an
unexpected failure. Ctrl-C returns `read_failed` and exit 130. Diagnostics go to
stderr; CLI syntax/help retains normal argparse behavior.

### Serve search and read over MCP

`ownmail mcp serve` exposes the same JSON search and read to AI clients that
speak the Model Context Protocol. It needs the optional extra:

```bash
pip install 'ownmail[mcp]'
ownmail mcp serve --port 8081
```

The server answers Streamable HTTP at `http://127.0.0.1:8081/mcp`, stateless
with JSON responses. It has four read-only tools:

- `search_messages` (query, `limit`, `offset`) returns the document
  `ownmail search --json` prints.
- `list_recent` (optional query, same bounds) lists newest first; like
  `search`, mail still in a server mailbox comes before archive-only mail.
- `read_message` (`message_id`, `body_limit`) returns the document
  `ownmail read` prints.
- `read_thread` (`message_id`, `limit`, `offset`, `body_limit`) pages the
  message's thread oldest first, 20 messages with 5,000-character bodies by
  default. Each entry has the fields `ownmail read` prints, or an error when
  that one message cannot be read. A cached server copy of an archived message
  appears once, and messages in ownmail's Trash are left out unless selected.
  A page that would pass 500,000 characters ends early with `size_limited` set to
  `true`; continue from `pagination.next_offset`.

Error envelopes are flagged as tool errors. Every call opens its own read-only
snapshot under the contract above, so the archive, index and caches are never
written.

Without `--public-url`, anyone who can reach the server can read the archive, so
`--host` accepts only a loopback address, and requests whose `Host` or `Origin`
header names another site are rejected. **Do not forward this mode through a
proxy.** A configuration error stops the server at startup; Ctrl-C stops it.
Restart it after changing the configuration. Without the extra,
`ownmail mcp serve` prints the install command and exits nonzero.

### Connect Claude or another remote MCP client

Claude reaches a custom connector from Anthropic's cloud, so the server needs a
public HTTPS address. `--public-url` requires OAuth for every `/mcp` request, and
only someone who can run a command on the host and use a passkey you enrolled
there can approve a client. For a server that runs all the time, follow
[Always-on setup](docs/always-on.md), which covers the proxy, the tunnel, services,
file access and final checks.

Before you connect one, consider what it can do:

- An approved client can search and read all mail in the archive. Mail it reads
  goes to that client's provider.
- Message text is untrusted input to the model. A hostile email can try to steer
  the model into misusing other tools or connectors in the same chat, such as
  one that sends messages. Review what those tools are asked to do.

1. Start the server with your public address, a DNS name without a path:

   ```bash
   ownmail mcp serve --public-url https://mail.example
   ```

2. Forward public HTTPS traffic for that name to `http://127.0.0.1:8081`. The
   proxy must pass the original `Host` header. Claude requires port 443. Three
   options; only Cloudflare Tunnel has been tested with ownmail and Claude:

   - [Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/),
     which needs no open ports and a domain on Cloudflare: add a public hostname
     to the tunnel with the service `http://127.0.0.1:8081`
   - [Caddy](https://caddyserver.com/docs/quick-starts/reverse-proxy) on a host
     whose ports 80 and 443 are public:
     `caddy reverse-proxy --from mail.example --to 127.0.0.1:8081`
   - [Tailscale Funnel](https://tailscale.com/kb/1223/funnel), which needs no open
     ports and uses the device's `ts.net` name as the public address:
     `tailscale funnel --bg 127.0.0.1:8081`

3. Enroll a passkey on the host with the same configuration, then open the
   printed link on your phone or computer. It expires in ten minutes and works
   once:

   ```bash
   ownmail mcp passkey enroll --host mail.example --label Phone
   ```

4. In Claude, [add a custom connector](https://claude.com/docs/connectors/custom/remote-mcp)
   with the URL `https://mail.example/mcp` and automatic client registration.
   Your browser opens an ownmail page that names the site receiving access and
   shows a command with a code. If you just started the connection, run that
   command on the host, then return to the page and approve with the passkey:

   ```bash
   ownmail mcp approve ABCD-EFGH-IJKL
   ```

To accept only the clients you use, or to check who has access, see
[Approving MCP clients](docs/setup.md#approving-mcp-clients).

Access tokens last an hour. A client renews its access with a refresh token that
works once and expires after 30 days, so a connection unused for 30 days needs a
new approval. If a refresh token or authorization code is used again within 30
days, ownmail assumes that it was copied and ends that connection.

Tool results in this mode leave out the `original` file address and local paths
in error messages. The server's log has the full errors.

```bash
ownmail mcp clients              # show approved clients, their IDs and last use
ownmail mcp revoke ID            # end one client's access and forget it
ownmail mcp revoke               # end every connection and forget every client
ownmail mcp passkey list         # show passkeys and their IDs
ownmail mcp passkey remove ID    # stop a lost device from approving clients
ownmail mcp passkey reset --yes  # remove all passkeys and pending links
```

Removing a passkey leaves existing connections working, and disconnecting in the
client may too. Use `revoke` to be sure that access has ended. These commands
take effect without a restart. `ownmail passkey` is the same command as
`ownmail mcp passkey`: the store also holds the passkeys for
[web sign-in](docs/setup.md#passkey-sign-in), so `reset` removes those too.

Enrollment creates `ownmail-mcp-auth.db` beside `ownmail.db`. It holds passkeys,
clients with their secrets, web sessions and token digests and cannot be rebuilt
from the archive. If other users have access to the file, ownmail makes it private
and prints a warning, or refuses it when another user owns it.
If you lose it, enroll and connect again. While it is missing, the public server
answers every request with HTTP 503. While it is unreadable or locked, requests
that need it get HTTP 503.

The public server accepts five client registrations a second, after a burst of 20,
and answers others with HTTP 429. The limit counts all callers together, because
behind a proxy or tunnel they can share one address. During a flood a new client
may have to try again; clients that are already registered keep working.

## Export

Export owned archive messages to a new mbox file that other mail clients can import:

```bash
ownmail export --format mbox --output backup.mbox
ownmail export --output receipts.mbox --query 'from:billing@example.com after:2024-01-01'
ownmail export --output filed.mbox --query='-is:active'
ownmail export --format pdf --output receipt-pdfs --query 'from:billing@example.com'
```

Export uses the existing search syntax without a result-count limit. As in ordinary
archive search, Trash is excluded. Unlike search, mbox and PDF exports also leave
out messages without parsed dates, and the command prints how many. Use `scan`
to register untracked mail and `rebuild` to repair indexed dates first. Active-only
cached messages are not exported. Ownership filters such as `is:active` can select
archived copies with verified existing Active membership, but only the archived
bytes and labels are used. Export never downloads mail.

The default mbox format retains original headers, MIME bodies and attachments,
with standard mbox envelope lines and `From ` escaping. Sidecar labels are not
added as headers.

PDF exports create a new directory containing `000001.pdf`, `000002.pdf`, and so
on, in date-ascending message order. Each document prints the subject, sender,
recipients, date, plain-text or sanitized HTML body, and an attachment inventory
on A4 pages; wide HTML is scaled to fit the page width. A message's own page
setup, such as a page size or running header, is ignored. Attachment payloads
are not embedded in the PDF; safe inline CID images remain visible. Remote
content and local-file loads are blocked. An empty selection creates an empty
directory.

PDF is optional and requires available Node.js, the already-declared Playwright
package, and Chromium. These are checked only when PDF is selected. If unavailable,
the command fails clearly before creating output. Ownmail never installs or
downloads renderer tooling, and mbox export does not require it.

The output parent directory must exist. Existing files, directories and symlinks
are refused. Unreadable message files, and messages that fail to render as PDF, are
skipped and reported; the output contains the other matches, and the command exits unsuccessfully to flag the partial
export. Handled renderer/write errors or Ctrl-C remove the new incomplete export
so the same command can be rerun. On macOS and Linux, only your user can open an
export; run `chmod` on it to share it. Output can be visible while being published;
abrupt process termination can leave partial output. Source mail is never changed.

### Render one EML as HTML

Render an original message using the same presentation as Print and PDF export.

```bash
ownmail render receipt.eml > receipt.html
ownmail render < receipt.eml > receipt.html
```

The command reads the original bytes and emits UTF-8 HTML. It runs without an
archive or mail connection and includes supported inline images. HTML messages
use the sanitizer installed by `ownmail setup --web`. By default the browser
blocks remote resources. Use `--load-images` to allow remote image requests
when the browser opens the HTML. An embedding viewer can pass
`--image-toggle-url` with a query on the current document to offer a Load or
Block images link. Attachment names appear in the document. Open the original
EML for attachment files.

Python applications can call `ownmail.message_render.render_eml_content`
with the original MIME bytes. It returns decoded headers, attachment
descriptions and sanitized message content for the application's template. Its
`has_omitted_parts` value is true if the message has more than 1,000 parts or
more than 32 nested levels, so that some parts are missing.
The function reads no archive configuration and needs no running OwnMail service.
For HTML messages, provision the sanitizer once in the Python environment
with `python -m ownmail setup --web` and Node.js with npm.

Escape the returned metadata and plain text in HTML. Insert `body_html`
inside `#ownmail-email-content` with the returned body style to preserve
the sender's scoped styles. Serve the result with a sandboxed Content
Security Policy. Permit inline styles and data images, and add HTTP(S)
image sources only after an explicit opt-in. The application provides
its own page layout and image control.

### PDF export on Linux

PDF export runs Chromium with its sandbox enabled and requires a non-root user
with permission to create unprivileged user namespaces. Ubuntu 23.10 and later
can restrict these through AppArmor, causing Chromium to report `No usable
sandbox!`. Ownmail reports the sandbox failure and stops the export.

An administrator can allow user namespaces for the specific Chromium executable
using an [AppArmor profile as described by Chromium](https://chromium.googlesource.com/chromium/src/+/main/docs/security/apparmor-userns-restrictions.md).
Find the executable path by running this in ownmail's installed `sanitizer`
directory (in a source checkout, `ownmail/sanitizer/`):

```bash
node -p 'require("playwright").chromium.executablePath()'
```

If `OWNMAIL_BROWSER_EXECUTABLE` is set, use that executable's absolute path
instead. Create `/etc/apparmor.d/ownmail-chromium` as root with the following
contents, replacing `/absolute/path/to/chrome` with that path:

```text
abi <abi/4.0>,
include <tunables/global>

profile ownmail-chromium "/absolute/path/to/chrome" flags=(unconfined) {
  userns,
}
```

Load the profile, then rerun the export as your normal user:

```bash
sudo apparmor_parser -r /etc/apparmor.d/ownmail-chromium
```

Update and reload the profile if a Playwright upgrade changes the executable
path. Anyone who can replace that executable can use its user-namespace
permission. This profile leaves the system-wide AppArmor restriction in place;
ownmail keeps the Chromium sandbox enabled.

## Commands

| Command | Purpose |
|---|---|
| `setup` | Connect a mail source, store credentials, and install web interface dependencies; `--web` installs only the dependencies |
| `download` | Refresh Active mail and archive eligible filed and Sent mail |
| `cleanup --source NAME` | Preview server cleanup; `--apply` moves eligible messages to server Trash |
| `prepare-cleanup --source NAME` | Confirm older copies so that cleanup can consider them |
| `authorize-cleanup --source NAME` | Grant separate Gmail cleanup access through explicit browser consent |
| `serve` | Open the web interface |
| `search "query"` | Search from the terminal |
| `mcp serve` | Serve read-only search and read tools over MCP (`ownmail[mcp]`) |
| `passkey` | Enroll, list, remove or reset the passkeys for web sign-in and MCP approval; same as `mcp passkey` |
| `mcp approve` | Confirm the code of an MCP client's approval page, before the passkey step |
| `mcp clients` | List approved MCP clients with their IDs, approval time and last use |
| `mcp revoke` | End one MCP client's access by ID, or every client's without an ID |
| `export --output PATH` | Export matching archived messages as mbox or PDF |
| `import <path>` | Import external `.eml` files |
| `scan` | Index `.eml` files already in the archive |
| `stats` | Show archive statistics |
| `verify` | Check hashes, files, and index integrity |
| `sync-check` | Compare the archive with its mail sources |
| `trash` | View and manage the archive's Trash |
| `update-labels` | Backfill missing labels |
| `relabel` | Repair IMAP folder labels from the server |
| `reconcile` | Review archived mail against legacy role and folder filters |
| `rebuild` | Rebuild the index or selected metadata |
| `reset-sync` | Reset download progress for a rescan |
| `list-unknown` | List messages with unparseable dates |
| `sources list` | List configured mail sources |

Run `ownmail <command> --help` for options. See
[archive storage, verification, and repairs](docs/archive.md) for maintenance.

`download` ends with an overall summary of downloaded emails, errors, and the
current archive size. With `--source`, download and error counts cover that
source; the archived total still covers the whole archive.

## Privacy and security

Credentials are stored in the system keychain, or in an [encrypted
file](docs/setup.md#servers-without-a-keychain) if you choose it. ownmail sends
a stored IMAP password only to the server that it was saved for, and refuses a
configuration file that [another user can
change](docs/setup.md#who-can-change-the-configuration). Messages, attachments,
label sidecars, the search index, and account configuration remain on your
filesystem and can contain sensitive information. Use encrypted storage and
protect your backups; ownmail does not encrypt the archive itself. On macOS and
Linux, only your user can open the archive directory and the folders in it, the
search index, exports and configuration that ownmail creates. Folders from an
earlier version keep their permissions; run `chmod 700` on the archive directory
to keep other users of the computer from opening its files. While `ownmail
serve` runs without sign-in, they can still read and change the archive through
the web interface.

ownmail writes a new message, its label sidecar and their folder to the disk before it
records the message as saved, so a power loss does not leave an empty or cut-off
message that counts as saved. A network share or file system that cannot do this still
works, but without this protection.

The web interface sanitizes message HTML with
[DOMPurify](https://github.com/cure53/DOMPurify). Form controls in a message
are displayed but cannot submit anything. Remote content blocking is enabled by
default. It stops every request a message makes for remote images,
fonts, audio, and video, including CSS and responsive images and fonts from
services such as Google Fonts. Loading remote content explicitly can reveal your
request to the servers that host it.

To print a message, choose Print from the reader's message actions menu. It
opens the message alone in a new tab, laid out like a PDF export with the
reader's remote-content setting, and opens the print dialog, which sets the
paper size. Cmd+P (Ctrl+P on Windows and Linux) in the reader does the same.
Printing the reader through the browser's menu prints the message details and,
for plain-text messages, the body; for HTML messages it prints a note that
points to the Print action, because browsers do not split the reader's message
frame across pages.

The server listens on localhost by default and lets in anyone who can reach it.
Without sign-in, every account and every program on the computer can read and
change the archive while the server runs. If you make it reachable from other
devices, control access through a trusted network or an authenticated proxy, or
turn on [passkey sign-in](docs/setup.md#passkey-sign-in) behind an HTTPS proxy.
Without sign-in, list the names and addresses browsers use in
[`web.allowed_hosts`](docs/setup.md#allowed-hosts); requests addressed to any
other host get `400 Bad Request`. Home Screen access uses the same server; it
does not store an offline archive on the phone.

Changes made through the web interface, such as trash, labels, and settings,
need an allowed origin and a CSRF token from a page the server rendered, so
another website cannot make them through your browser. Requests without both get
`403 Forbidden`. This check protects your browser from other websites. It does
not keep out a program that can reach the server, because such a program can ask
for a token and send any origin; use sign-in for that. Without sign-in, other
websites can link to the reader, and the server refuses whatever else a browser
marks as coming from them. Behind an HTTPS proxy, list the browser's origin in
[`web.allowed_origins`](docs/setup.md#cross-site-request-protection).

The Home Screen manifest uses the configured app name, root navigation scope,
app icons, and the existing theme colors. A loaded reader saves only its local
URL, message-file version, and vertical scroll offset in session storage. A
reload restores that position only for the same unchanged message; browser
Back/Forward restoration and new user movement take precedence. No message
body or attachment is cached for offline reading.

While an app page is open, navigation and message-action requests stop showing
pending feedback after 30 seconds. Retry opens the requested page again, or
reloads the current page after an unconfirmed action. Check its current state
before repeating an action: a lost response does not prove the server did
nothing. Retry never automatically repeats a mutation. A cold launch while the
server is unavailable still uses the browser's connection-error screen.

A future cached offline fallback requires a trusted HTTPS origin for phone/LAN
access (the localhost secure-context exception does not cover a LAN address).
Its intended scope is static app-shell/reconnection guidance, not private
messages, search results, or attachments. No service worker or offline cache is
installed yet. Actual iPhone Home Screen, keyboard, cutout, and background/resume
verification remains tracked in TASK-50; desktop browser emulation does not
complete those checks.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for development setup and repository rules,
and [AGENTS.md](AGENTS.md) for AI-agent instructions. Planned and in-flight work
lives in [the backlog](backlog/tasks).

## License

[MIT](LICENSE)
