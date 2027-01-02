---
id: TASK-260
title: >-
  Start child processes without the working folder on the import path and
  without the passphrase
status: Done
assignee: []
created_date: '2027-01-01 17:47'
updated_date: '2027-01-02 04:43'
labels:
  - security
  - downloads
dependencies: []
priority: low
type: bug
ordinal: 228000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in the security audit of 2027-01-01 (web F3, secrets 3).

The download child and the Inbox check child run `python -m ownmail` (`ownmail/downloads.py:188-190`, `ownmail/inbox_checks.py:49-50`). `python -m` puts the working folder first on the import path, and the setup guide tells the owner to start in the folder of `config.yaml`. A folder named `ownmail` there, such as a checkout of another version, replaces the program in the child. In the experiment a planted package ran. The child opens the mail credentials.

The attachment reader is started without `env=` (`ownmail/attachment_text.py:221-226`), so it inherits `OWNMAIL_PASSPHRASE`. It parses PDF and HTML attachments from any sender. The sanitizer and PDF export remove the variable for their helpers.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A download child and an Inbox check child started from a folder that holds another `ownmail` package run the installed package, on every supported Python version
- [x] #2 The environment of the attachment reader holds neither the passphrase nor the name of the passphrase file
- [x] #3 Downloads and Inbox checks started by `serve` still open their credentials
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Downloads and Inbox checks start with `python -c`, and the code sets the import path of the server before it imports ownmail (`ownmail/child_process.py`). This works on Python 3.10, keeps editable installs and PYTHONPATH, and leaves the working folder and the environment as they were. Tests with another `ownmail` package in the working folder pass on Python 3.10, 3.12 and 3.14.

A server started with `python -m ownmail serve` has the working folder on its own import path, and its children get the same path. Use the `ownmail` command in a folder that others can write to.

The attachment reader now gets `helper_environment()`. The other children without `env=` are the system programs `readlink` (time zone) and `taskkill` (PDF export on Windows). They read no mail and were left alone.
<!-- SECTION:NOTES:END -->
