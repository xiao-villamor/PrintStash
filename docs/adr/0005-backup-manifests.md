# Check backup structure before staging a restore

A backup can be intact and belong to another storage provider. [Verification](../../backend/app/modules/backups/backup/verification.py) checks the archive independently of the current destination. [Restore](../../backend/app/modules/backups/backup/restore_staging.py) also checks each key and the identity of the configured store before writing staging files.

Both paths use the [manifest rules](../../backend/app/modules/backups/backup/archive_format.py) for the declared version. Numeric and text versions carry the same obligations. A directory can hide a regular file with the same name when the archive reader looks up a member. Count every occurrence of each required name and require a single regular file.

Before 0.11.1, a blob that disappeared during backup could leave a version 1 manifest pointing to missing data. Verification reports the loss. Restore keeps the remaining data recoverable. Versions 2 and 3 require every declared blob to be present exactly once.

Read the compressed container to its end before trusting any member. Python's `tarfile` stops at the end-of-archive marker, ahead of the gzip checksum. Every release since 0.5 writes one gzip stream whose tar ends in zero padding, so any other byte after the marker is damage.

Version 3 manifests declare the size and SHA-256 of `db.sqlite3` in `database`. Every other member already carried its own evidence, so a database replaced by another sound one went unnoticed. The key is an addition within version 3, which earlier releases ignore. An archive without it stays valid, because every release before the key wrote none. Creation refuses its own archive without the key. Reconciling an interrupted upload does not, because the reservation may come from an earlier release. A declared value that is malformed or does not match refuses the archive. The declaration detects damage. It does not authenticate an archive whose manifest was rewritten too.

Verification reads the telemetry ledger row by row with the reader restore uses, so a ledger restore could not install fails verification first. A new archive is checked in member order, database before telemetry, because going back to an earlier member decompresses the archive again.

An archive can be intact and still be a different one. Verification compares its bytes with the digest on the receipt this installation holds. A mismatch is reported as `backup_digest_mismatch` and leaves the last good verification in place. A source that cannot be read is unavailable, which says nothing about damage.

Upload and adoption run verification and then restore's own reader. They add one rule: every member must be declared, whatever the manifest version. Restore still accepts undeclared members in a version 1 archive that the vault already owns.

The [archive contract tests](../../backend/tests/integration/modules/backups/backup/test_archive_contract.py) exercise the shared rules, historical exception and destination checks against temporary archives.
