---
id: TASK-264
title: >-
  Give exports, archive folders and the download lock private modes, check the
  passphrase file, and flush new message files
status: Done
assignee: []
created_date: '2027-01-01 17:48'
updated_date: '2027-01-02 06:20'
labels:
  - security
  - storage
dependencies: []
priority: low
type: bug
ordinal: 232000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in the security audit of 2027-01-01 (storage S3, S4, S8; secrets 2, 8, 10, 11). Each item matters on a host with other accounts, or after a power loss.

- An mbox export is created with `output.open("xb")` (`ownmail/export.py:52`). With umask `022` it had mode `0644`. Every other file that holds mail is `0600`.
- Folders below the archive root get the mode of the umask, except the month folder: `trash/` (`ownmail/archive.py:345`), the live folder (`ownmail/live_sync.py:82`), sidecar parents (`ownmail/sidecar.py:81`) and the parents that `parents=True` creates. An existing archive root is not tightened. Other accounts can then list folder and file names.
- The download lock is opened with the default mode (`ownmail/download_lock.py:26-27`). An account that can read it can hold the lock and block every download.
- The mode of the passphrase file is not checked (`ownmail/credential_file.py:68-70`). A file with mode `0644` was accepted, while a credential file with `0640` is refused.
- New message files and sidecars are renamed into place without `fsync` (`ownmail/archive.py:1396`, `ownmail/sidecar.py:83-87`). After a power loss a message that counts as saved can be empty or short. Together with server cleanup that is a risk to the only full copy (suspected).
- The credential file accepts scrypt parameters with no lower bound (`ownmail/credential_file.py:158-161`). Not exploitable, because the header is authenticated.
- `config.yaml` is rewritten in place (`ownmail/yaml_util.py:43`), so an interrupted `ownmail setup` can leave it cut short.

How secrets are read is credential handling. The passphrase file check and the scrypt floor need sign-off from the maintainer.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 With umask `022`, an mbox export and the download lock are `0600`, and every folder that ownmail creates below the archive root is `0700`
- [x] #2 A passphrase file that group or others can read is refused or reported, as the credential file is
- [x] #3 A new message file, its sidecar and their folder are flushed to disk before the message counts as saved
- [x] #4 `config.yaml` is replaced in one step, so an interrupted write leaves the old file whole
- [x] #5 A credential file with scrypt parameters below the values that ownmail writes is refused
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The maintainer signed off both credential decisions on 2027-01-01: a passphrase file that the group or others can read is refused, and so is a credential file with weaker scrypt settings than ownmail writes.

- Passphrase file: the opened file is checked with access_problem, as the credential file is. Pipes are not checked. A file directly in the folder that CREDENTIALS_DIRECTORY names is also accepted, because systemd gives a root-owned file to the service through an access list, which shows as mode 0440. Without this exception the systemd setup in docs/setup.md would stop.
- Modes: make_private_folder creates every folder below the archive root. An existing folder keeps its mode. Every ownmail lock file is created with mode 0600, and an older one is tightened when possible; otherwise the run continues. PDF exports are private too.
- Flush: message file, sidecar, then folder, before the row. One folder flush per message covers every place that commits, including the commit before a long attachment read. On macOS the folder flush uses F_FULLFSYNC, because fsync leaves data in the drive's cache and server cleanup can later delete the other copy. It empties the whole cache, so the files need only fsync. A file system that refuses to flush does not stop a run; a real disk error keeps the message unsaved.
- Cost on a Mac with an SSD, 500 synthetic messages of 35 kB: 2.2 s before, 4.8 s after, about 5 ms per message. With plain fsync for the folder the cost was not measurable. Linux was not measured.
- config.yaml: save_yaml writes a temporary file and replaces the old one, so the web interface's own copy of that logic is gone. A config.yaml that is mounted into a container as a single file cannot be replaced; mount its folder.

Changes after review:
- A message file or label file that an interrupted run left in place is flushed again before its row is written.
- F_FULLFSYNC falls back to fsync only when the file system does not support it. A disk error is passed on. A folder that cannot be read, or whose file system cannot flush folders, is skipped.
- A new folder is removed again when the flush of its parent fails, so the next try creates and flushes it.
- config.yaml counts as saved once it is replaced, also when the folder flush fails. If its group cannot be kept, the new group gets no more access than all users have.
- Only a lock file with one name that is not reached through a link gets a tighter mode.
- The folders above a separate db_dir are private too.

Cleanup flushes the message file, its sidecar and their folder before it moves the server copy, and holds the message after a disk error. This also covers files that scan indexed after a failed flush and mail of earlier versions, so scan itself does not flush. On Windows a file in place is flushed too; only folders are skipped.
<!-- SECTION:NOTES:END -->
