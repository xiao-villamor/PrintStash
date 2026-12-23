# Restore without the encryption key

A backup holds saved credentials encrypted and does not hold their key. An archive often sits in somebody else's storage, so putting the key inside would hand over every credential with it. After a total loss the key is gone too, and a plain restore left a database the server could not start with.

[forget_unreadable_secrets](../../backend/app/modules/backups/backup/restore_secrets.py) changes the staged database before it replaces the live one. It runs first, because the steps after it load rows that hold secrets. The swap publishes the result whole. A restore that stops before the swap discards the staged copy, and one that resumes stages the archive again and applies the same rules.

## Absent, never half-readable

A secret PrintStash made for itself is made again. That is the signing secret, and every session ends with a restore anyway. A credential a person typed becomes what it was before anyone entered it. Where the row means nothing without it, such as a camera address or a signed-in site, the row goes too. Columns that only work together are dropped together.

We compared this with reading an unreadable value as empty wherever it is used. That hides a lost key in every other situation, where putting the key back would recover everything. Outside a restore a missing key therefore still stops the start.

## What was lost is named

The restore reports each credential to enter again, by the name its own screen shows. The list is written to the audit row `restore.credentials_lost` with the changes it describes. A restore finished by a later attempt reads it from there, because the values are gone by then. The row holds names, never a value.

A value that cannot be read cannot say whether it was empty. An AI service without a key is therefore listed too, and the interface says so.

## Storage keeps the credentials in use

A new installation set up on the same remote storage already has credentials that reach it. They replace the lost ones only when provider, endpoint, bucket, folder and account match. Otherwise the storage stays unavailable: it refuses changes and no cleanup runs, so no file is lost.

Entering credentials again must not look like a move to other storage. A comparison with stored settings that lost their secrets therefore uses the new secrets on both sides, and still refuses another endpoint or bucket. The new secrets complete the stored side only when it is invalid without them: an SFTP profile that signs in with a mounted key file has lost nothing. A Google Drive connection is the exception to the comparison. Its credentials choose the account and nothing stored says which one it was, so after a loss it takes any account.

## The environment is not a substitute

An empty setting falls back to the environment. After a loss that would send a secret of this server to an issuer, bucket or endpoint chosen by the archive, and an S3 client without keys would try the machine's default Amazon credentials there.

A lost secret of single sign-on, of S3 storage from earlier releases or of S3 backups therefore becomes an empty text, not an absent value. [withheld_secrets](../../backend/app/modules/administration/withheld_secrets.py) reads that as withheld: the environment is not asked, the service has no client, and the restore names it. The same happens when the archive never held the secret, if anything else in it was unreadable: such an archive comes from another key, and its hosts are no more trusted.

The secret of the environment is used when the restored host is the one the environment names, or the one this server was configured with before the restore. That keeps the common setup working, with the issuer in Settings and the secret in the environment. A host that an earlier restore left withheld does not count as configured. Entering a secret replaces the mark, and clearing it through the API accepts the one of the environment.

An archive this server can read completely is not questioned, because it was made with this server's key. Single sign-on without any secret stays on, because a public client has none to send.

[Restored secret tests](../../backend/tests/integration/modules/backups/backup/test_restore_secrets.py) read the encrypted columns from the models, and those encrypted by hand from the code, so a new one fails until it has a rule. The [credential destination tests](../../backend/tests/contract/modules/backups/backup/test_restore_secrets.py) restore an archive that names a local host and record what reaches it. The [installations journey](../../frontend/tests/e2e-real/installations/restore.spec.ts) restores into a server with its own key.
