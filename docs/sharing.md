# Sharing with a link

A share link lets somebody without an account look at one Model or one
collection. The link is the only key: anyone who has it can open it until it
expires or you revoke it.

- **A Model:** open it and choose **More model actions → Share**.
- **A collection:** open it in the Library and choose **More → Share collection**,
  or use the menu on its card.

PrintStash shows a link once, when you create it. It keeps only a fingerprint of
it, so create a new link if you lose one.

## What a collection link shows

You need edit access to the collection and to each subcollection you include.
Every link has these options:

| Option | Starts as | Effect |
| --- | --- | --- |
| **Expires (days)** | 7 | From 1 to 365 days. |
| **Include subcollections** | On | Models of the collections below it appear in the same list. |
| **Allow file download** | Off | Visitors can download the original design files. |
| **Allow print requests** | Off | Visitors can ask you for a print. |

Visitors see the collection's name, cover and description, and each Model with its
picture, description, 3D view and design files. Visitors can search the collection and
switch between a grid of pictures and a list. Returning from a Model keeps
the search and layout. The Model page shows the previewed file’s dimensions
when all three measurements are available.
The page never shows G-code or other sliced files, print settings, printers,
costs, Pending Imports, other collections or the names of accounts.

A 3MF is a design file. If downloads are on, visitors get it unchanged, including
any slicer settings saved inside it.

The link follows your library. A Model you add appears, and a Model you move out
or put in the Trash disappears. The link shows only what the person who created it
can still see, and stops working when that account is deactivated.

**Revoke** ends a link at once. Files a visitor already downloaded stay with them.

## Print requests

With **Allow print requests** on, each Model has an **Ask for a print** button. The
visitor enters a name and a quantity, and optionally a contact, a color or
material, and a message. They get a private status link to save. PrintStash sends
them no email.

**Requests** appears in the navigation once one of your links accepts requests. The
number counts the requests that still need something from you.

1. Open a request and choose **Accept** or **Decline**. You can add a short message
   when you decline.
2. If the Model has a sliced file, **Prepare print** opens with the quantity filled
   in. It needs the Edit role on the collection and the Print role on a printer.
   Nothing prints or queues until you confirm it there.
3. The visitor's page changes to **Printing** when one of those prints starts.
4. Choose **Mark ready** when they can collect it.

The person who created the link and administrators can see its requests. Nobody
else can, including other members with access to the collection.

To hear about new requests, turn on **Print request received** for a channel in
**Settings → Notifications**. The share dialog says whether a channel sends it. The
message has the Model and the quantity, not the visitor's name or contact.

### Limits

A link holds up to 50 open requests and takes up to 30 new ones an hour. One
address can send up to 20 an hour. Behind a reverse proxy, set
`FORWARDED_ALLOW_IPS` to the proxy's address, or all visitors count as one address.
See [Known limitations](known-limitations.md) for what else that setting trusts.

### Personal data

A request holds what the visitor typed. PrintStash deletes it 90 days after you
decline it or mark it ready, and says so on the form. Set
`VAULT_PRINT_REQUEST_RETENTION_DAYS` to change the period, from 1 to 3650 days.
Requests you never answer stay until you do.

Requests are not in the portable library export or the audit log. They are in full
backups, so a backup can hold a request that was deleted since.

## Open your vault to visitors

A link works only where your PrintStash can be reached. On a home network that is
your home network. To share with people outside it, the vault must be reachable
from the internet, and then its sign-in page is too. Before you do that:

1. Put PrintStash behind a reverse proxy with HTTPS and publish only that proxy.
   Follow [HTTPS and reverse proxies](deployment.md#https-and-reverse-proxies).
2. Set `VAULT_JWT_SECRET`, `VAULT_SESSION_COOKIE_SECURE` and
   `VAULT_SETUP_MODE=disabled` as described there.
3. Use a strong password on every account.

A private network such as a VPN avoids all of this if your visitors can join it.

If your proxy asks for its own login, visitors meet that login before the shared page.
