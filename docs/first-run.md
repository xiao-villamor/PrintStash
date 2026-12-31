# First use from the browser

This guide describes the browser setup flow included since 0.14.0. Version
0.13.x images use the earlier console-token flow.

Start the local Compose deployment on a trusted network, open PrintStash, and
create your local administrator account. There is no console credential to copy.
The first person who completes registration becomes the administrator. Keep the
installation accessible only to people you trust during that time.

The API defaults to `VAULT_SETUP_MODE=disabled`. Local Compose files deliberately
enable `trusted_network`; production Compose leaves registration disabled. An
existing user or a previous installation marker permanently closes first-owner
registration, even after a restart or lost browser cookie.

## Your account

Choose a username and a password you can save in your password manager. The
language and theme controls are available immediately. Email is optional account
profile information; PrintStash does not send password-reset emails.

## Your files

The recommended local destination uses the deployment's persistent storage
volumes for uploads and previews. The Storage step shows the available locations
and their paths. Use separate empty directories for managed
local storage. An existing folder of models belongs in **Library sources** in the
next step, rather than becoming the managed upload directory.

**Continue** checks the selected destination's access before opening Appearance. For local storage it
also reports available space when measurable. Remote checks use temporary probe
objects to verify the required access. A successful check is current evidence of
access, not a backup or a recovery guarantee.

## Appearance, telemetry, and review

Choose a model preview color, whether to show the floor grid, and how many views to
generate: one thumbnail, four angled views, or six views including top and bottom.

On Telemetry, choose whether PrintStash records printer telemetry for the
Statistics charts and how often it samples connected printers: every 5, 15, 30 or
60 seconds. The step starts from the deployment's own setting
(`VAULT_ANALYTICS_TELEMETRY_ENABLED` and `VAULT_ANALYTICS_TELEMETRY_INTERVAL`). If
you leave it unchanged, that setting stays in charge; a choice you make here
overrides it, as the Settings card does. A deployment without an analytics store
says so here; the choice is still saved and applies once one exists.

On Review, check the account, storage paths, appearance and telemetry. You can
edit each section before selecting **Create account**. PrintStash saves the preview
and telemetry preferences with the administrator account.

The account and installation marker are committed together. If subsequent storage
preparation fails, the account remains usable. Sign in and return to the guide to
retry preparation. If the browser loses the creation response, it checks whether
registration has closed and offers sign-in instead of resubmitting creation.

## Get started

After you create your account, **Getting started** opens with the options to upload
files or connect an existing folder. You can revisit **Customize previews** from
the guide and choose whether to add the sample collection, and revisit **Record
printer telemetry** to change the sampling chosen during setup.

Upload files with the existing uploader, or explicitly enable Library sources and
connect an existing folder. Locations are paths visible to the API process. A
container path may differ from the host/NAS path; the guide suggests accessible
mount points and explains how to add a read-only bind mount when one is missing.
The browser cannot mount host folders. New sources have writeback disabled.

Run the first scan, inspect its results, and retry if the source was temporarily
unavailable. Open a resulting Model or your library. You can postpone this step
and resume it from Settings or an empty library. Printer connection and backups
are optional next steps. Passwords stay in memory; only non-sensitive preferences
and guide progress are saved in the browser.

## Change the language

Open **Settings → Appearance → Language**. You can also search Settings for
the language by its own name, such as **Español** or **日本語**, then open
the matching section and choose the language. Searching for **espanol**
works too.

PrintStash supports English, Español, Deutsch, 简体中文, Français and 日本語.
The choice applies immediately and stays in this browser, including when
someone else signs in. It does not change the names you gave your models
or collections.

When you create a filament preset in **Profiles**, you can enter the spool
price and net filament weight with either a comma or a decimal point.
For example, a spool that costs **12,50** and contains **500 g** of filament
costs **25** per kilogram. Leave out the weight of the empty spool.

## Choose where to start

PrintStash opens **Home** by default. To start in the model gallery, set
**On startup** to **Library** on the **Getting started** page or in
**Settings → Appearance**. This choice
belongs to your account in this browser. You can change it back at any time.
Direct links still open their destination.

On a shared browser, PrintStash remembers the Library tab and collection
separately for each account. After upgrading, open your preferred collection
and tab once. Earlier versions saved these choices without an account name.

On a phone, **Home** is first in the bottom bar, next to **Library**. You can
start a **Search** from Home or tap the magnifying glass in the Library
header. Open **More** for **Settings**, **Favorites** and other destinations.
You can change the theme or language in the same menu. On wider screens,
use the navigation rail on the left. With a keyboard connected, press `?`
to see the available shortcuts.

Open **Home** to review a paused print, a bed waiting for release,
a queue problem, or an import that needs a decision. Select a row
to inspect it. You decide what to do on the destination page. Opening Home
never starts or resumes a print.

**In progress** shows the progress and finish time when the printer reports
them. The next assigned job can still be waiting for material or an operator.

Select **Customize** to add, move and resize widgets. The menu beside it exports
the layout as a file and imports one. An imported layout is a preview until you
select **Done**.

**Continue** leads with your last accessible collection and recently updated
Models when you have no visible printers. Use **Library** to
browse the full collection.

## Share your collections

Open **Settings → Users**, open a person and select **Add collections**. Choose one
or more collections and what the person can do with them. Turn off **Include
subcollections** to limit the grant to the chosen collections. With it on, existing
and future subcollections inherit the role.

To share the library in one step, check **All collections**. This creates or updates
the person's grant on each existing top-level collection. Any separate grants on
subcollections still apply, and new top-level collections need their own grant.
Change or remove a grant from its menu on the same page.

## Forgotten password

PrintStash does not send password-reset emails. Another administrator can set a
new password for any account under **Settings → Users**. If you are the only
administrator there is no reset from the sign-in page, so keep the password in a
password manager and consider adding a second administrator after setup.

## An administrator from the deployment

App-store installs (Unraid, Runtipi, CasaOS) and unattended deployments can create
the first administrator without the browser registration step:

```yaml
environment:
  VAULT_SETUP_MODE: environment
  VAULT_SETUP_ADMIN_USERNAME: admin
  VAULT_SETUP_ADMIN_PASSWORD: <at least 8 characters>
  VAULT_SETUP_ADMIN_EMAIL: admin@example.net # optional
```

At startup, an installation without an owner creates that administrator. Sign in
with those credentials. PrintStash then opens the **Your files** step, because no
storage has been chosen yet; choose it there to finish setup. The choice is checked
before it is saved, so a mistyped remote setting can be corrected. If the deployment
already selects storage through environment variables (for example
`VAULT_STORAGE_PROVIDER`), that selection counts as the choice and PrintStash only
prepares it.

These variables are consumed once. They never change an existing account, so
editing the password in an install form later does not change the account's
password; reset it under **Settings → Users** instead. Blank values are unset.
The password is never written to the logs.

`VAULT_SETUP_MODE` and the administrator variables are checked together, while
the installation has no owner:

| Mode | Administrator variables | Result |
| --- | --- | --- |
| `environment` | username and password set and valid | The administrator is created at startup; the browser cannot register |
| `environment` | missing, or below the minimums (username 3, password 8 characters) | **Misconfigured**: no administrator is created |
| `trusted_network` | not set | Browser registration from the local network |
| `disabled` | not set | No first-run path |
| `trusted_network` or `disabled` | any set | **Misconfigured**: the variables would be ignored |

A misconfigured installation keeps first ownership closed: no browser can
register and no administrator is created. The setup page names the variables to
change and both ways to fix them, and the same message is logged at startup.
Nothing becomes claimable by whoever arrives first. Once an installation has an
owner, the combination no longer matters.

## When the browser cannot register

If this browser may not create the first administrator, the setup page explains
why, names the address PrintStash saw, and lists what to change:

- **Registration is disabled** (`VAULT_SETUP_MODE=disabled`): enable
  `trusted_network`, or provision the administrator from the deployment.
- **The address is not recognised as private**: open PrintStash at its local
  network address, add the address to `VAULT_SETUP_ALLOWED_HOSTS`, or provision
  the administrator from the deployment.
- **The administrator comes from the deployment** (`VAULT_SETUP_MODE=environment`):
  restart PrintStash so it creates the administrator, then sign in.
- **The first-run settings don't fit together**: the page names the variables and
  the two fixes, as in the table above.

After changing a setting, restart PrintStash and choose **Check again**.

## Access addresses and proxies

Initial registration accepts localhost, private IP addresses, and names ending in
`.localhost`, `.local`, or `.home.arpa`. Set `VAULT_SETUP_ALLOWED_HOSTS` to a
comma-separated list of additional exact hostnames when needed, without scheme or
port. The browser Origin must match the request Host and scheme, including the
port. Preserve Host through proxies; do not treat a Docker proxy's private address
as evidence that a caller belongs to your trusted network.

Tailscale addresses are not trusted automatically. `100.64.0.0/10` is also the
range ISPs use for carrier-grade NAT, where other customers can reach a forwarded
port, and Tailscale Funnel can publish `*.ts.net` names to the internet. List your
tailnet name or address in `VAULT_SETUP_ALLOWED_HOSTS`, or provision the
administrator from the deployment.

The browser obtains a temporary HttpOnly, SameSite Strict preparation cookie and
automatically sends its anti-CSRF proof. Preparation lasts 60 minutes and can be
renewed while registration remains open. It does not reserve the account or lock
out another visitor. These controls complement the trusted deployment boundary;
they do not establish who owns a public installation.

## Beginner evaluation protocol (not yet conducted)

Recruit five beginners for the released flow and five different beginners for the
new flow, with comparable familiarity with self-hosting. Use isolated installations
with Compose already running. Give each participant a model file and a mounted
sample folder, and ask them to create an account and open their first Model.
Alternate the upload and existing-folder tasks across participants.

Record time from opening the app to opening the Model, requested/provided help,
errors encountered, and abandonment. Do not collect passwords or add product
telemetry. Observe without prompting; record assistance rather than counting an
assisted completion as independent. The initial target is four of five completing
without help. Record actual results before drawing conclusions; automated browser
tests do not substitute for this evaluation.
