# Setup and browser access

[Back to README](../README.md)

For a server that runs all the time, with the web interface on your phone and an AI
client, follow [Always-on setup](always-on.md).

## Email providers

`ownmail setup` connects a provider, saves its credentials in the system keychain
(or in an [encrypted file](#servers-without-a-keychain) on a server without one),
and creates `config.yaml` in your working directory. It asks where to store the
archive. Running setup again can add another source. Setup then installs the web
interface's sanitizer dependencies; see
[Browser and mobile access](#browser-and-mobile-access).

### IMAP with an app password

Use this method with a provider that allows password-based IMAP access:

```bash
ownmail setup --method imap
```

Enter the email address, IMAP server hostname, and app password when prompted.
Gmail addresses use `imap.gmail.com` automatically. Other providers must support
the IMAP login method used by ownmail; an IMAP service that requires OAuth alone
cannot use this method.

ownmail sends the password only after it has verified the server's certificate
and hostname. For a server with a private certificate authority, set the
`SSL_CERT_FILE` environment variable to a PEM file with that authority's
certificate, for setup and for every process that downloads mail, such as
`ownmail serve`. If other sources use public servers, the file may also need to
contain the public authorities.

For Gmail:

1. Enable [2-Step Verification](https://myaccount.google.com/signinoptions/two-step-verification).
2. Create an [App Password](https://myaccount.google.com/apppasswords).
3. Enter it at the hidden password prompt during setup.

App password availability depends on account settings and administrator policy.
See [Google's app password guidance](https://support.google.com/accounts/answer/185833).
Gmail API with OAuth is another option where account policy allows it.

### Gmail API with OAuth

This method uses the read-only Gmail API scope, supports batch downloads, and
preserves native Gmail labels. It requires a Google Cloud project and desktop
OAuth credentials.

1. Open the [Google Cloud Console](https://console.cloud.google.com/).
2. Create or select a project and enable the Gmail API.
3. Configure the OAuth consent settings and any required test users.
4. Create an OAuth client with application type **Desktop app** and download its JSON file.
5. Run setup:

```bash
ownmail setup --method oauth
```

Supply the client credential JSON when prompted and complete browser consent.
See [Google's desktop OAuth setup guide](https://developers.google.com/workspace/gmail/api/quickstart/python#set_up_your_environment)
for the current console steps. Ownmail stores the imported credentials and token
in the system keychain or the encrypted file; protect the downloaded JSON file as well.

Setup waits 5 minutes for the browser. Choose the Google account that you entered as
the email address: ownmail refuses a sign-in by another account and does not save it.
Enter the address that Gmail shows as the primary address of the account. An alias or
a spelling with other dots counts as another account; upper and lower case do not matter.

If Google stops accepting the saved token, run `ownmail download` in a terminal and
complete the consent again. A download without a terminal, such as one that
`ownmail serve` or a scheduled job starts, never opens a browser. It fails and reports
that it could not sign in. If Google cannot be reached during the sign-in, the download
reports a network error and the saved token stays.

## Configuration

Setup writes a configuration like this synthetic example. Replace the provider
and account values with your own:

```yaml
archive_root: ./archive

sources:
  - name: personal
    type: imap
    host: imap.example.com
    account: mail@example.com
```

The file contains no password. ownmail finds the stored credential by the account
and, for IMAP, by the server. Configurations from earlier versions also have an
`auth` entry with `secret_ref`; it has no effect, and you can remove it. Relative
archive paths are resolved from the working directory.

### Stored IMAP passwords and servers

ownmail sends a stored IMAP password only to the host and port that it was saved
for. Upper and lower case and a final dot in the host name make no difference, and
a source without `port` uses 993. If the configuration names another server,
ownmail refuses to sign in and names both servers. If you changed the server
yourself, first change `host` and `port` in `config.yaml`, then run
`ownmail setup --method imap` and enter the same account and host. Setup takes the
port from the configuration. An account can have a password for each of several
servers. If two servers have different mailboxes under one account name, use a
separate archive for each mailbox: an archive stores its download position by
account name, so ownmail can skip mail of the second server.

A password that an earlier version saved has no server. ownmail records the server
at the next successful sign-in, and you do not have to do anything. That first
sign-in goes to the server that the configuration names at that time. If two
sources use one account name on different servers, the first one to sign in gets
the password; run setup for the other one.

### Who can change the configuration

On macOS and Linux, ownmail stops if another user can change `config.yaml`, because
the file decides which servers get your mail passwords. The file must belong to you
or to root, and neither its group nor other users may write to it. They may read
it. The message contains the command that repairs the file, usually:

```bash
chmod go-w config.yaml
```

Some Linux systems let the group write to each new file, so a configuration that
you created in an editor can need this once. For a symbolic link, the same rules
apply to the file that it names, and each link on the way must also belong to you
or to root.

Keep `config.yaml` on a file system that stores owners and modes. A FAT volume, or a
Windows folder in WSL without the `metadata` mount option, does not.

`ownmail setup` and the settings page replace `config.yaml` with a new file, so your
user must be able to create files in its folder. In a container, mount the folder that
contains it, because a file that is mounted by itself cannot be replaced.

Run commands from the directory containing `config.yaml`, or give its path before
the command:

```bash
ownmail --config /path/to/config.yaml download
ownmail --config /path/to/config.yaml serve
```

[config.example.yaml](../config.example.yaml) documents additional sources,
a separate database directory, download filters, and web settings. The web
Settings page controls appearance, date formats, time zone, page size, and
remote content preferences.

## Servers without a keychain

A Linux server without a desktop session usually has no keychain. ownmail can keep
its credentials in one encrypted file instead. Turn it on in `config.yaml` before
you run setup:

```yaml
archive_root: ./archive
credential_store: file
```

`ownmail setup` then asks for a new passphrase and writes
`~/.config/ownmail/credentials` (under `$XDG_CONFIG_HOME` if that is set). The
file is outside the archive, so a copy of the archive does not contain it.
Without this setting, ownmail uses only the system keychain.

ownmail takes the passphrase from the first of these:

1. The file whose path is in `OWNMAIL_PASSPHRASE_FILE`. A line break at its end is
   ignored.
2. The variable `OWNMAIL_PASSPHRASE`. Other programs of the same user can read it.
3. A prompt, when ownmail runs in a terminal.

On macOS and Linux, the passphrase file must belong to the user that runs ownmail,
and its group and other users must have no access to it. Otherwise ownmail stops,
and the message contains the command that repairs the file, usually
`chmod 600 <file>`. A pipe is not checked, so the output of a password manager works
too: `OWNMAIL_PASSPHRASE_FILE=<(command) ownmail download`.

For a scheduled download, use the first. Docker and Podman secrets are such files,
for example `OWNMAIL_PASSPHRASE_FILE=/run/secrets/ownmail`. They often have mode
`0444`, which ownmail refuses, so set the owner and the mode:

- Docker Swarm and Podman: set `uid` to the user ID that runs ownmail in the
  container, and `mode` to `0400`.
- Docker Compose with a secret from a file: the container sees the owner and mode of
  that file. Run `chown` with that user ID and `chmod 400` on the host.
- Kubernetes: set `defaultMode: 0400` if ownmail runs as root in the container. Secret
  files belong to root there, so for another user, set `OWNMAIL_PASSPHRASE` from the
  secret instead.

With systemd, encrypt the passphrase for this machine as root:

```bash
systemd-ask-password -n | systemd-creds encrypt --name=ownmail - /etc/ownmail.cred
```

Then load it in the service that runs ownmail:

```ini
[Service]
User=mail-archive
WorkingDirectory=/srv/mail
LoadCredentialEncrypted=ownmail:/etc/ownmail.cred
Environment=OWNMAIL_PASSPHRASE_FILE=%d/ownmail
ExecStart=/usr/local/bin/ownmail download
```

systemd itself keeps this file from other users, so ownmail does not check its owner
and mode.

Under cron, keep the passphrase in a file that only the ownmail user can read, and
start in the directory of `config.yaml`. That file must belong to the ownmail user
or to root:

```text
0 * * * * cd /srv/mail && OWNMAIL_PASSPHRASE_FILE=$HOME/.ownmail-passphrase /usr/local/bin/ownmail download
```

`ownmail serve` also needs the file or the variable for downloads that you start in
the browser, because a web page cannot ask for the passphrase.

The encryption protects copies of the credential file, such as backups. It does
not stop someone who controls the ownmail user, because a scheduled job must be
able to read the passphrase. Keep the passphrase out of the backups that contain
the credential file.

If you lose the passphrase, or want another one, delete the credential file. That
removes the credentials of every account, but no mail. Then run `ownmail setup`
again for each account, and `ownmail authorize-cleanup` for each source that uses
it. Do the same when you switch between the keychain and the file.

ownmail refuses a credential file that protects the passphrase with weaker settings
than ownmail writes, because another program wrote or changed it. Restore the file
from a backup, or delete it and run setup again as above.

Gmail sign-in with OAuth opens a browser on the machine that runs setup, so use
[IMAP with an app password](#imap-with-an-app-password) on a server without one.

## Browser and mobile access

Install a supported [Node.js LTS release](https://nodejs.org/en/download) with npm
before running setup: 22.22.2 or later in the 22 line, 24.15 or later in the 24
line, or 26 or later. With any other release, setup and `ownmail serve` stop and
name the versions that work. Setup installs the HTML sanitizer's dependencies through
npm, which needs internet access. It installs the exact versions that ownmail
ships in a lock file, checks their hashes, and does not run their install scripts.
If an update fails, the packages you had stay in place. To install or refresh only those dependencies,
for example after upgrading ownmail or if Node.js was missing during setup, run:

```bash
ownmail setup --web
```

It skips credential setup, reports npm failures with an npm command that installs
the dependencies by hand, and then checks that the sanitizer starts. Then start
the server:

```bash
ownmail serve
```

It opens <http://127.0.0.1:8080> automatically. Use `--no-browser` to suppress that
step or `--port 8081` to choose another port. Keep the process running while using
the interface.

`ownmail serve` never runs npm. If the sanitizer dependencies are missing or
outside the required versions, such as after an update raises them, or the
sanitizer cannot start for another reason, ownmail does not start the server. It
prints the reason and what to do, usually `ownmail setup --web`. With the
dependencies installed, local reading and search can work without internet,
though remote content and external links still need their respective servers.

To reach the server from a phone on a trusted network, listen on all interfaces
and allow the serving computer's network address, here `192.0.2.10`:

```bash
ownmail serve --host 0.0.0.0 --allowed-host 192.0.2.10
```

Open `http://192.0.2.10:8080` in the phone's browser. This exposes the archive
to other devices that can reach that address, without a login. Use network access
controls, an authenticated proxy or [passkey sign-in](#passkey-sign-in), and do
not expose the server directly to the public internet.

You can add the site to the phone's Home Screen. Its icon and standalone layout
use the same running server, so this does not provide a separate offline copy.

### Allowed hosts

The server answers only requests whose `Host` header names an allowed host.
Other requests get `400 Bad Request` before any page, static file, attachment,
or action runs. This keeps a web page whose domain name has been pointed at your
server (DNS rebinding) from using your browser to read or change the archive.

With nothing configured, only `localhost`, `127.0.0.1`, and `[::1]` are allowed,
with or without the serving port. List every other name or address browsers use
under `web.allowed_hosts` in `config.yaml`:

```yaml
web:
  allowed_hosts:
    - localhost
    - 192.0.2.10
    - mail.example
```

The list replaces the default, so keep `localhost` if you also open the server
on the serving computer. An entry without a port also accepts the serving port;
an entry with a port, such as `mail.example:8443`, accepts only that port. Names
are case-insensitive, and IPv6 addresses go in brackets, such as
`[2001:db8::1]`. Each `--allowed-host` option adds one entry on the command line,
and together they replace `web.allowed_hosts`. `ownmail serve` prints the
effective list at startup and refuses to start if an entry is not a host name or
address, or if `--port` is outside 1 to 65535. The browser tab it opens uses an
allowed host that reaches the listening address, preferring `localhost` for
`--host 0.0.0.0`. If no allowed host does, serve prints that instead of opening
a page that would get `400 Bad Request`.

Behind a reverse proxy, list the host the browser's address bar shows, with its
port if the address includes one. Configure the proxy to forward the browser's
`Host` header, or list the `Host` value the proxy sends instead. Forwarding
headers such as `X-Forwarded-Host` are ignored.

### Cross-site request protection

Any request that changes something, such as moving mail to trash, editing labels,
saving settings, or starting a download, must come from a page the server
rendered. `GET`, `HEAD`, and `OPTIONS` requests do not change the archive or
settings. Every other request method needs both of these, or it gets
`403 Forbidden` before anything runs:

- An `Origin` header exactly equal to an allowed origin. `Origin: null` is
  rejected. Without `Origin`, the origin of the `Referer` must match exactly, and
  a request with neither header is rejected.
- A CSRF token from the page, sent as the `X-CSRF-Token` header or the
  `csrf_token` form field. It is tied to an `ownmail_csrf` cookie that holds a
  random value, is `HttpOnly` and `SameSite=Strict`, and lasts until the
  browser closes. The cookie has no `Domain`, so other host names never get
  it, but browsers send it to every port on the same host. With sign-in on, it
  is named `__Host-ownmail_csrf`, which browsers let no other host name set.

The allowed origin is the one the request was sent to: its scheme and its
`Host`, such as `http://localhost:8080` when you open that address. Another
allowed host, or the same host on another port, is a different origin and is
rejected. Behind a proxy that serves HTTPS and forwards plain HTTP to ownmail,
the browser's origin starts with `https://` while ownmail sees `http://`, so add
the origin from the browser's address bar:

```yaml
web:
  allowed_hosts:
    - mail.example
  allowed_origins:
    - https://mail.example
```

Configured origins are accepted in addition to each request's own origin, so
addresses you open directly need no entry. Each `--allowed-origin` option adds
one entry on the command line, and together they replace `web.allowed_origins`.
`ownmail serve` prints the configured origins at startup and refuses to start if
an entry is not a scheme, a host, and an optional port. `X-Forwarded-Proto` and
similar headers are ignored.

The cookie is `Secure` when the request uses HTTPS, or when its `Host` names a
configured `https://` origin, as it does behind a proxy that forwards the
browser's `Host`. Everything except ownmail's own scripts, styles and icons is
sent with `Cache-Control: no-store`, so the browser's cache keeps no mail.

Tokens are signed with a key created when the server starts and never saved,
so a restart, including a `--reload` restart, expires the tokens in open pages.
Buttons on an open page then fetch a new token from `GET /csrf-token` and send
the request once more; the server rejected the first attempt before acting. A
submitted Settings form shows "This page expired" instead; reload the page and
submit again. Following a link to ownmail from another site replaces the
cookie, which expires other open pages the same way.

These checks protect your browser from other websites. They do not identify the
client: a script or `curl` can ask `GET /csrf-token` for a token and send any
`Origin`. Without [sign-in](#passkey-sign-in), every account and every program
that can reach the port, including all of them on the serving computer, can read
and change the archive while the server runs. Sign-in is the way to keep them
out. The `ownmail` commands work on the archive directly and do not need the web
server.

Without sign-in, the server also refuses what another website's page requests in
the background, such as an image, a script or a frame, with `403 Forbidden`.
Links to the reader still open. This relies on the `Sec-Fetch-Site` header, which
browsers send over HTTPS and to this computer. Over plain HTTP from another
device the header is missing, and such requests pass; the other website still
cannot read the answers.

### Passkey sign-in

With sign-in on, the web interface answers only browsers that signed in with a
passkey you enrolled on the serving computer. Browsers offer passkeys only over
HTTPS, so this needs a proxy with a certificate that your devices trust.

1. Install the extra and set the DNS name that browsers use, with a port unless it
   is 443. Choose a name that no other service uses, because browsers send a name's
   cookies to all of its ports:

   ```bash
   pip install 'ownmail[sign-in]'
   ```

   ```yaml
   web:
     sign_in_host: mail.example
   ```

   `ownmail serve --sign-in-host mail.example` does the same and overrides the
   setting.

2. Forward HTTPS for that name to `http://127.0.0.1:8080` from a proxy on the same
   computer. The proxy must pass the original `Host` header, and should receive a
   whole request before it forwards it. Otherwise a device that stalls about 100
   requests can block everyone else, even without signing in. For
   [Caddy](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy):

   ```caddyfile
   mail.example {
       reverse_proxy 127.0.0.1:8080 {
           request_buffers 1MiB
       }
   }
   ```

3. Start `ownmail serve`, then enroll each device on the serving computer. Use the
   same folder, `--config` and `--archive-root` as the server, for this and every
   other `passkey` command. Open the printed link on that device. It expires in ten
   minutes and works once:

   ```bash
   ownmail passkey enroll --host mail.example --label Phone
   ```

The sign-in address replaces `allowed_hosts` and `allowed_origins`, so
`http://localhost:8080` stops working. `ownmail serve` refuses to start if either
list is set, if `--host` is not a loopback address, or with `--debug` or
`--reload`. An empty or invalid `sign_in_host` is also an error. While sign-in is
on, [Waitress](https://docs.pylonsproject.org/projects/waitress/) serves the pages
instead of Flask's development server.

Without a session, only the sign-in page, the app's name, and ownmail's own
scripts, styles and icons can be loaded. Everything else leads to the sign-in page
or gets `401 Unauthorized`.

A session lasts 30 days after sign-in and ends sooner after about 14 days without use,
when you choose **Sign out** in Settings, or when its passkey is removed.
Restarting the server ends no sessions. A link to ownmail on a website under
another domain opens the sign-in page even while you are signed in, because the
browser does not send the session cookie (`SameSite=Strict`) with it.

Sign-in protects the web interface alone. Anyone who can run commands as you on
the serving computer can read the archive and enroll passkeys.

#### Lost devices and recovery

Run these on the serving computer. They work while the web server is stopped and
take effect without a restart:

```bash
ownmail passkey list         # show passkeys, their IDs and last use
ownmail passkey remove ID    # remove a lost device and end its sessions
ownmail passkey reset --yes  # remove every passkey, pending link and session
```

If you lost every device, run `reset`, then `enroll`. This also removes passkeys
that approve [MCP clients](#approving-mcp-clients).

**MCP clients that were already approved stay connected** after `remove` and
`reset`. List them with `ownmail mcp clients`, and end their access with
`ownmail mcp revoke ID`, or `ownmail mcp revoke` for all of them.

Passkeys and sessions are in `ownmail-mcp-auth.db` beside `ownmail.db`. While the
file is missing or unreadable, no mail is shown and the sign-in page answers with
`503 Service Unavailable`; `enroll` creates a missing file. A copy restored from a
backup brings back passkeys and sessions that ended after the backup, so check the
list, or reset it.

To turn sign-in off, remove `web.sign_in_host` and restart `ownmail serve`.

### Approving MCP clients

These settings and steps apply to
[`ownmail mcp serve --public-url`](../README.md#connect-claude-or-another-remote-mcp-client).
An approved client can read every message in the archive, and anyone on the
internet can ask for approval. Approve only a connection that you just started in
your own app. Never approve from a link that someone else sent you: the page is
genuine, but the client that gets access is theirs.

Each approval takes two steps, so a passkey prompt alone never gives access:

1. The approval page names the site that asks and shows a command with a code. If
   you started this connection, run the command on the computer that hosts ownmail,
   with the same `--config` or `--archive-root` as the server:

   ```bash
   ownmail mcp approve ABCD-EFGH-IJKL
   ```

   The command cannot see who asks, so check the site on the page.
2. Return to the page within five minutes and choose **Approve with passkey**. The
   page can be open on another device, such as your phone.

The code belongs to that one request and lets it through once. If the page says that
the code is not confirmed, check the code, run the command again and retry on the
same page. The request itself expires ten minutes after your app opened the page or
when the server restarts; then connect again from the app. Hyphens and letter case
do not matter.

To accept only the clients you use, list the hosts they send you back to:

```yaml
mcp:
  redirect_hosts:
    - claude.ai
```

The approval page names this host as the site that will read your mail. Restart
`ownmail mcp serve` after a change. Clients with another redirect host can then
neither register nor be approved; without the setting, every host is accepted.
Clients that you approved earlier stay connected.

- An entry matches the exact host name, so list each subdomain. It means port 443
  unless it names another port, as in `app.example:8443`.
- Programs on your own computer, such as command-line clients, receive the answer
  on `localhost`, `127.0.0.1` or `[::1]` at a port that changes each time. With a
  list, they are refused until you add the name that they use. Such an entry covers
  every port unless it names one.

To see who has access and to end a mistaken approval:

```bash
ownmail mcp clients    # list approved clients
ownmail mcp revoke ID  # end one client's access; the others stay connected
ownmail mcp revoke     # end every client's access
```

The list shows the redirect host, the time of the latest approval and the last
use, which can be five minutes old. The client chose the name in the last column,
so go by the host. `ended` means that the client has no valid token left and needs
a new approval. Approvals from before ownmail recorded these times show `unknown`.
The server also logs the redirect host and ID of each approval.

## HTML and remote content

Ownmail sanitizes email HTML through
[DOMPurify](https://github.com/cure53/DOMPurify) in a Node.js sidecar before
displaying it. Form controls in a message are displayed but cannot submit
anything, and a drop-down list appears as plain text. Remote content blocking is
enabled by default. It stops every request a message makes for remote images,
fonts, audio, and video, including CSS and responsive images and fonts from
services such as Google Fonts. Use **Load remote content** to reload one message
with its remote content, or **Always trust this sender** to remember a sender. A
link to the message from a mail or another website never loads it. A
trusted sender's remote content loads by itself only when your mail server
recorded a DMARC pass for the sender's domain. Without one the address could be
forged, so the message waits for **Load remote content**. Ownmail reads the
result from the first `Authentication-Results` header only. If your mail server
adds several and the DMARC result is not in the first, the message waits too. If
it adds none, a sender can write one. Loading remote content can reveal your
request to the remote server.

For live template and Python changes during development, see
[Running locally](../CONTRIBUTING.md#running-locally).
