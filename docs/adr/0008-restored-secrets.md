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

An empty setting falls back to the environment. After a restore that would send a secret of this server to an issuer, bucket or endpoint chosen by the archive, and an S3 client without keys would try the machine's default Amazon credentials there.

The rule therefore looks at the host, for single sign-on, S3 storage from earlier releases and S3 backups. If the archive brings a complete, readable secret, it is used at the host it came with. If not:

1. At a host this server already used, the service keeps what this server used there: its saved secret, or the environment if it had saved none. The environment never replaces a saved secret, which may be the only one that works there.
2. At the host the environment names, it uses the environment.
3. Anywhere else, or if a secret was lost and there is none to replace it, the secret is withheld and the restore names the service.

A withheld secret is an empty text, not an absent value. [withheld_secrets](../../backend/app/modules/administration/withheld_secrets.py) reads it so: the environment is not asked and the service has no client. A host in that state does not count as used, so restoring twice does not make it trusted, and a backup taken in that state still names the service when it is restored. Entering a secret replaces the mark. For single sign-on and S3 backups, clearing it through the API accepts the environment.

The key of the archive does not matter. We first questioned only an archive with something unreadable in it. An installation that keeps every secret in the environment has nothing encrypted to be unreadable, and anybody can edit such an archive. The cost is one confirmation when an administrator moves to a new server with the right key, the host in Settings and the secret in the environment.

Two limits remain, because closing them needs to store which hosts an administrator confirmed. Single sign-on without a secret anywhere stays on, since a public client has none to send. A secret added to the environment later goes to that restored issuer. And only the host in use just before the restore counts as used, not one this server had earlier.

The restore trusts what the archive says about its own secrets. Somebody who can edit an archive made with this server's key can point a saved secret at another host, and the restore cannot tell. They could also add an administrator, who can do the same in Settings, so a check on the host alone would not protect the secret. Restore only archives you trust. A secret changed after the backup returns to its old value, as every other setting does.

[Restored secret tests](../../backend/tests/integration/modules/backups/backup/test_restore_secrets.py) read the encrypted columns from the models, and those encrypted by hand from the code, so a new one fails until it has a rule. The [credential destination tests](../../backend/tests/contract/modules/backups/backup/test_restore_secrets.py) restore an archive that names a local host and record what reaches it. The [installations journey](../../frontend/tests/e2e-real/installations/restore.spec.ts) restores into a server with its own key.
