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

A new installation set up on the same remote storage already has credentials that reach it. They replace the lost ones only when provider, endpoint, bucket, folder and account match. Sending them anywhere else would leak them to an address chosen by the archive. Otherwise the storage stays unavailable: it refuses changes and no cleanup runs, so no file is lost.

Entering credentials again must not look like a move to other storage. A comparison with stored settings that lost their secrets therefore uses the new secrets on both sides, and still refuses another endpoint or bucket.

[Restored secret tests](../../backend/tests/integration/modules/backups/backup/test_restore_secrets.py) read the encrypted columns from the models, so a new one fails until it has a rule. The [installations journey](../../frontend/tests/e2e-real/installations/restore.spec.ts) restores into a server with its own key.
