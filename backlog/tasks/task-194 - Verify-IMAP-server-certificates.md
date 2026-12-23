---
id: TASK-194
title: Verify IMAP server certificates
status: Done
assignee: []
created_date: '2026-12-23 21:44'
updated_date: '2026-12-23 21:45'
labels:
  - bug
  - security
dependencies: []
priority: high
ordinal: 167000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The IMAP connection accepts any certificate, because Python's imaplib checks nothing unless it is given a context. Anyone who can redirect the connection, for example on a shared network, can present their own certificate, receive the app password and serve forged mail. Confirmed with a local server that has a self-signed certificate for another name: the client logged in. The connection also has no timeout, so a server that stops answering holds a download forever.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Setup and downloads refuse a server whose certificate is self-signed, expired or for another name, and send no password
- [x] #2 The console names the server and the reason, and the download page says that the certificate could not be verified
- [x] #3 A server with a private certificate authority can be used by naming its certificate in SSL_CERT_FILE, and the setup guide says so
- [x] #4 The connection ends when a server sends nothing for 60 seconds while connecting or for 5 minutes afterwards, and a late answer is never taken as the answer to the next command
- [x] #5 After a lost connection no further request is sent, the messages of finished requests are kept, the run counts as failed with the real reason, and the next source is still downloaded
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Setup and downloads share one connect() helper that uses Python's default TLS context, which checks the certificate chain, the dates and the host name. There is no option to turn the check off. The limits count time without any data, so a slow fetch that keeps sending is not cut. The longer one leaves time for a search of a large folder, which sends nothing until it ends; 5 minutes is an estimate, not a measurement. Every IMAP request reports a lost connection as ConnectionLost and closes the socket, for all-mail downloads and for Active tracking. The messages of finished requests are archived, the download from that server stops, the sync state is not saved, so the next run resumes, and the other sources are still downloaded. The next run repeats a request that was cut off, including messages of it that had already arrived. Active tracking of Gmail over IMAP can also repeat finished requests of a batch when their message states could not be checked. An IMAP error that contains the words "404 Not Found" no longer counts as a deleted message; only the Gmail API reports deletions that way. Setup still finishes when the server stops answering after the login. A server with a self-signed certificate stops working until SSL_CERT_FILE names a file with its certificate or authority. The tests use a local TLS server with synthetic certificates; no public mail server was contacted by them.
<!-- SECTION:NOTES:END -->
