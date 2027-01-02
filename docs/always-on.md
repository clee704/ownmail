# Always-on setup

[Back to README](../README.md)

This page sets up one computer at home that downloads mail all day, lets you read
it on your phone, and lets an AI client such as Claude search it. ownmail runs as
two servers:

- The **reader** (`ownmail serve`) is the web interface. Only your home network or
  your VPN (a private network between your own devices) can reach it, and it asks
  for a passkey.
- The **MCP server** (`ownmail mcp serve`) answers AI clients through the Model
  Context Protocol (MCP). It is the only service that the internet can reach.

```text
phone, home network or VPN -- HTTPS proxy -- reader      127.0.0.1:8080
AI client, internet -------- HTTPS tunnel -- MCP server  127.0.0.1:8081
```

Both servers listen on `127.0.0.1`, the loopback address, which only programs on
the same computer can reach. A reverse proxy is a server that accepts HTTPS and
passes requests on. A tunnel does the same from a provider's network and needs no
open port at home.

The examples use the account `you`, the folder `mail` in its home folder, and the
names `mail.example.com` for the reader and `mcp.example.com` for the MCP server.
Replace them with your own. If you do not want an AI client, leave out the MCP
server and the tunnel.

## 1. Prepare the computer

1. Encrypt the disk, because ownmail does not encrypt the archive. Use FileVault on
   macOS or LUKS on Linux. After a power cut, someone has to unlock the disk before
   ownmail starts.
2. Install [Node.js](setup.md#browser-and-mobile-access) and
   [pipx](https://pipx.pypa.io/stable/).
3. Install ownmail as a package. Do not run the services from a source checkout,
   because each edit or `git pull` there would change the running program. Version
   0.3.0 on PyPI does not have the features on this page. Until a later version is
   published, install one fixed commit from GitHub, with its full ID for `COMMIT`:

   ```bash
   pipx install "ownmail[sign-in,mcp] @ git+https://github.com/clee704/ownmail.git@COMMIT"
   ```

4. As the user who owns the mail, create a private folder for everything:

   ```bash
   umask 077
   mkdir -p ~/mail/logs
   touch ~/mail/logs/reader.log ~/mail/logs/mcp.log
   chmod 700 ~/mail ~/mail/logs
   cd ~/mail
   ```

   `umask 077` gives new files and folders no access for other users.

## 2. Configure ownmail

On a server without a keychain, first turn on the
[encrypted credential file](setup.md#servers-without-a-keychain). Then run these
commands in `~/mail`:

```bash
ownmail setup
ownmail download
```

Complete the first download in a terminal. With the Gmail API, this also shows that
the sign-in works: a download that the server starts never opens Google's consent
page. If Google later stops accepting the sign-in, run `ownmail download` in a
terminal again.

Add the following to `config.yaml`:

```yaml
web:
  sign_in_host: mail.example.com
  download_interval_minutes: 60
mcp:
  redirect_hosts:
    - claude.ai
```

- `sign_in_host` turns on [passkey sign-in](setup.md#passkey-sign-in). Remove
  `allowed_hosts` and `allowed_origins`, which it replaces.
- `download_interval_minutes` makes the reader
  [download by itself](../README.md#download-from-the-browser).
- `redirect_hosts` accepts only
  [clients that return to these sites](setup.md#approving-mcp-clients). List the
  ones that you use.

ownmail stops if [another user can change this file](setup.md#who-can-change-the-configuration).

## 3. Run both servers as services

A service manager starts the servers and restarts them after a failure. Run them as
the owner of the mail, never as root, and without `--debug` or `--reload`. Do not
run another `ownmail serve` without sign-in or `ownmail mcp serve` without
`--public-url` on this computer: every local account and program could read the
archive through it.

Check the paths with `command -v ownmail node`. The reader needs the folder of
`node` in `PATH`.

### macOS: launchd

Save this as `~/Library/LaunchAgents/com.example.ownmail-reader.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.example.ownmail-reader</string>
  <key>ProgramArguments</key>
  <array>
    <string>/Users/you/.local/bin/ownmail</string>
    <string>serve</string>
    <string>--no-browser</string>
  </array>
  <key>WorkingDirectory</key>
  <string>/Users/you/mail</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string>
    <key>PYTHONUNBUFFERED</key>
    <string>1</string>
  </dict>
  <key>Umask</key>
  <string>077</string>
  <key>StandardOutPath</key>
  <string>/Users/you/mail/logs/reader.log</string>
  <key>StandardErrorPath</key>
  <string>/Users/you/mail/logs/reader.log</string>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
</dict>
</plist>
```

`PYTHONUNBUFFERED` writes log lines at once. For the MCP server, copy the file to
`com.example.ownmail-mcp.plist`, change `reader` to `mcp` in the label and in both
log paths, and use these arguments:

```xml
  <array>
    <string>/Users/you/.local/bin/ownmail</string>
    <string>mcp</string>
    <string>serve</string>
    <string>--public-url</string>
    <string>https://mcp.example.com</string>
  </array>
```

Check and start both:

```bash
cd ~/Library/LaunchAgents
plutil -lint com.example.ownmail-*.plist
launchctl bootstrap gui/$(id -u) com.example.ownmail-reader.plist
launchctl bootstrap gui/$(id -u) com.example.ownmail-mcp.plist
```

These are launch agents: they run as you and start when you log in, so log in once
after each restart of the Mac. The computer must not sleep.

### Linux: systemd

Save this as `/etc/systemd/system/ownmail-reader.service`:

```ini
[Unit]
Description=ownmail reader
Wants=network-online.target
After=network-online.target

[Service]
User=you
WorkingDirectory=/home/you/mail
UMask=0077
Environment=PYTHONUNBUFFERED=1
ExecStart=/home/you/.local/bin/ownmail serve --no-browser
StandardOutput=append:/home/you/mail/logs/reader.log
StandardError=inherit
Restart=on-failure
RestartSec=10

[Install]
WantedBy=multi-user.target
```

If you use the encrypted credential file, add the two passphrase lines
(`LoadCredentialEncrypted` and `Environment`) from
[Servers without a keychain](setup.md#servers-without-a-keychain). Only the reader
needs them, because it downloads mail. If `node` is outside `/usr/local/bin` and
`/usr/bin`, also add an `Environment=PATH=` line with its folder.

For the MCP server, copy the file to `ownmail-mcp.service`, leave out the
passphrase lines, and change these three:

```ini
Description=ownmail MCP server
ExecStart=/home/you/.local/bin/ownmail mcp serve --public-url https://mcp.example.com
StandardOutput=append:/home/you/mail/logs/mcp.log
```

Start both:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now ownmail-reader ownmail-mcp
```

## 4. Open the reader to your own network

Give `mail.example.com` a DNS record with the computer's address in your home
network or VPN, here `192.0.2.10`. Do not forward a port to it on the router.

The proxy must run on the same computer, keep the original `Host` header, and should
receive a whole request before it forwards it. With
[Caddy](https://caddyserver.com/docs/caddyfile):

```caddyfile
mail.example.com {
    bind 192.0.2.10
    tls internal
    header Strict-Transport-Security "max-age=31536000"
    reverse_proxy 127.0.0.1:8080 {
        request_buffers 1MiB
    }
}
```

`bind` keeps the proxy off other addresses, such as a public IPv6 address.
`tls internal` makes Caddy issue the certificate itself. Install and trust its root
certificate, `pki/authorities/local/root.crt` in
[Caddy's data directory](https://caddyserver.com/docs/conventions#data-directory),
on each device. Never copy `root.key` from the same folder: whoever has it can
imitate any website to those devices. A certificate from a public authority needs no
such step, but the authority must check the name through DNS, because it cannot
reach the computer.

Then enroll each device, in `~/mail`, and open the printed link on that device:

```bash
ownmail passkey enroll --host mail.example.com --label Phone
```

## 5. Open the MCP server to the internet

Send `https://mcp.example.com` to `http://127.0.0.1:8081`. Any proxy or tunnel works
if it keeps the original `Host` header and meets these requirements:

- Plain HTTP is redirected to HTTPS.
- The lowest TLS version, the encryption protocol of HTTPS, is 1.2.
- Responses carry HSTS, the `Strict-Transport-Security` header, which makes browsers
  use only HTTPS for this name. ownmail does not send it.
- Only the MCP server's paths are forwarded. The reader's name and port 8080 do not
  appear in this configuration.
- Nothing is cached and no page is rewritten.

The MCP server's paths are `/mcp`, `/authorize`, `/token`, `/register`, `/revoke`,
`/passkey` and everything below it, `/.well-known/oauth-authorization-server`, and
`/.well-known/oauth-protected-resource/mcp`.

With [Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/),
the rules in the configuration file of `cloudflared` are:

```yaml
ingress:
  - hostname: mcp.example.com
    path: ^/(mcp|authorize|token|register|revoke|passkey(/.*)?|\.well-known/oauth-(authorization-server|protected-resource/mcp))$
    service: http://127.0.0.1:8081
  - service: http_status:404
```

The other requirements are settings of the domain in Cloudflare's dashboard, and they
also affect its other websites. Under **SSL/TLS > Edge Certificates**, turn on
**Always Use HTTPS** and **HSTS**, and set **Minimum TLS Version** to 1.2. Turn off
**Email Address Obfuscation** and **Rocket Loader**, which rewrite pages, and add no
cache rule for this name. HTTPS ends at Cloudflare, so Cloudflare can read the mail
that passes through the tunnel.

Enroll a passkey for this name too, in `~/mail`:

```bash
ownmail mcp passkey enroll --host mcp.example.com --label Phone
```

Check each setting. Run the page comparison on the serving computer, in bash or zsh:

```bash
# HTTP redirects: status 301 or 308, and a location that starts with https://
curl -sI http://mcp.example.com/mcp | grep -iE '^(HTTP|location)'

# TLS 1.1 is refused: an error with "alert protocol version"
curl -sS -o /dev/null --tls-max 1.1 https://mcp.example.com/mcp

# HSTS: a strict-transport-security line with a max-age above 0
curl -sI https://mcp.example.com/passkey | grep -i '^strict-transport-security'

# Other paths are closed: 404
curl -s -o /dev/null -w '%{http_code}\n' https://mcp.example.com/search

# No cache: after two requests, no "age" line and no cache status HIT
for i in 1 2; do curl -s -D - -o /dev/null https://mcp.example.com/.well-known/oauth-authorization-server; done |
  grep -iE '^age:|cache.*hit'

# No rewriting: no difference (the nonce is a random value in each page)
page() { curl -s "$@" | sed 's/nonce="[^"]*"//g'; }
diff <(page https://mcp.example.com/passkey) \
     <(page -H 'Host: mcp.example.com' http://127.0.0.1:8081/passkey)
```

`alert protocol version` in the TLS check comes from the other side. With another
error, such as `no protocols available`, your own `curl` refused TLS 1.1 and the
check says nothing. If it uses OpenSSL, add `--ciphers DEFAULT@SECLEVEL=0` and run
it again.

## 6. Connect an AI client

Follow step 4 in
[Connect Claude or another remote MCP client](../README.md#connect-claude-or-another-remote-mcp-client).
Before you approve a client, know what you give it:

- It can search and read every message in the archive, including those that arrive
  later. It cannot change anything in ownmail. What it reads goes to its provider.
- Anyone can send you mail, and the text of a mail can contain instructions for the
  assistant that reads it. The assistant may follow them and, for example, send
  private text through another tool. Connect no tools that send or publish to the
  same chat, or check each of their actions before you allow it.
- Approve only a connection that you just started yourself.

List the clients now and then, and end the access of one that you do not use or know:

```bash
ownmail mcp clients    # list approved clients
ownmail mcp revoke ID  # end one client's access
ownmail mcp revoke     # end every client's access
```

This works at once. Removing a passkey, or removing the connector in the client, may
leave the access in place. See [Approving MCP clients](setup.md#approving-mcp-clients).

## 7. Keep the files private

| What | Where | Mode |
|------|-------|------|
| Archive, with the index `ownmail.db` | `~/mail/archive` | folders `700`, files `600` |
| Sign-in store: passkeys, sessions, approved clients | `~/mail/archive/ownmail-mcp-auth.db` | `600` |
| Copies of mail that is still on the server | `~/mail/.archive-active` | folders `700`, files `600` |
| Configuration | `~/mail/config.yaml` | `600` |
| Logs | `~/mail/logs` | folder `700`, files `600` |
| Encrypted credential file, if you use it | `~/.config/ownmail` | folder `700`, file `600` |
| Passphrase file, if you use one | such as `~/.ownmail-passphrase` | `600` |
| Google's client JSON file, if you kept it | where you saved it | `600` |
| Backups | another disk or computer | encrypted |

With a `db_dir` setting, the index and the sign-in store are in that folder. The MCP
log names each request with its address, and errors can contain file paths. Nothing
limits the size of the logs, so look at them from time to time.

This command prints every file and folder that another user can access or that
belongs to someone else. It works on macOS and Linux. Add the other paths from the
table that you use:

```bash
find ~/mail ! -type l \( ! -user "$(id -un)" -o -perm -g=r -o -perm -g=w \
  -o -perm -g=x -o -perm -o=r -o -perm -o=w -o -perm -o=x \)
```

It should print nothing. `chmod -R go= ~/mail` removes the access of other users.

Back up the archive folder and `config.yaml`, and the credential file if you use it,
with a program that encrypts the backup.
[Storage](archive.md#storage) explains which files cannot be rebuilt. Keep the
passphrase of the credential file out of these backups, for example in a password
manager, because both together give away your mail passwords. After you restore the
sign-in store, [check its passkeys](setup.md#lost-devices-and-recovery) and its
clients: an old copy brings back access that you ended.

## 8. Update

Install the new commit with the command from step 1 and `--force`, then run
`ownmail setup --web` and restart both services:

```bash
# macOS
launchctl kickstart -k gui/$(id -u)/com.example.ownmail-reader
launchctl kickstart -k gui/$(id -u)/com.example.ownmail-mcp

# Linux
sudo systemctl restart ownmail-reader ownmail-mcp
```

## 9. Check that the setup is closed

Repeat these checks after each change to the proxy, the tunnel or the services. On
the serving computer, both ports must appear with `127.0.0.1` only:

```bash
lsof -nP -iTCP:8080 -iTCP:8081 -sTCP:LISTEN   # macOS
ss -ltn '( sport = :8080 or sport = :8081 )'  # Linux
```

Then send requests without signing in. If `curl` does not trust the certificate of
Caddy, add `--cacert` with the path of `root.crt` to the fourth request:

```bash
status() { curl -s -o /dev/null -w '%{http_code}\n' "$@"; }

status -H 'Host: mail.example.com' http://127.0.0.1:8080/   # 401: no session
status -H 'Host: other.example.net' http://127.0.0.1:8080/  # 400: unknown host
status http://127.0.0.1:8081/mcp                            # 401: no token
status https://mail.example.com/                            # 401: no session
status https://mcp.example.com/mcp                          # 401: no token
status https://mcp.example.com/                             # 404: reader not public
```

A browser gets the sign-in page where `curl` gets 401. If the MCP server answers
503, no passkey was enrolled in this archive yet.

Last, turn off Wi-Fi and the VPN on your phone and open `https://mail.example.com`.
The page must not load.
