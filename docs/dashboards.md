# Show library totals on a dashboard

A home-lab dashboard such as Homarr can show how many Models and files are in
your PrintStash library. It reads one endpoint with a read-only API key, so
the dashboard never holds your password or a full-account key.

## Create a read-only key

1. Decide whose library the dashboard should count. The totals include only
   the Models the key's owner can view. For a subset of the library, create a
   dedicated non-administrator account and grant it **View** on the chosen
   collections. An administrator's key counts the whole library.
2. Sign in as that account and open **Settings → Users & Access → API keys**.
3. Enter a key name such as `Dashboard`, set **Permissions** to
   **Read library**, and optionally set an expiry date. Select **Generate**.
4. Copy the key, which starts with `psm_`. PrintStash shows it only once.

A **Read library** key can read the library but cannot upload, edit, sign in,
or control printers. Revoke it under **API keys** to cut off the dashboard.

## Read the totals

Send the key as a Bearer token. No login request is needed.

```sh
curl -H "Authorization: Bearer psm_..." \
  https://vault.example.com/api/v1/models/stats/library
```

```json
{"model_count": 1284, "file_count": 5310}
```

- `model_count` counts live Models in collections the account can view.
- `file_count` counts the live files of those Models, including G-code.

Trashed Models and files are not counted. The numbers match **Models** and
**Files** in the Settings overview for the same account.

Configure the dashboard to make the request from its server, so the key stays
out of the browser. Use HTTPS when the dashboard reaches PrintStash over a
network you do not control. A key that is revoked, expired, or whose account is
disabled gets `401`.

The vault-wide summary at `/api/v1/models/stats` also reports collection, tag
and printer counts and storage usage. It rejects **Read library** keys with
`403`.
