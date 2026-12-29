# Failure alerts

PrintStash can watch a print through the printer's camera and alert you, with a
photo, when it may be failing. It never pauses, cancels or changes anything on
the printer. You decide what to do.

The images are checked by your own [Obico ML server](https://github.com/TheSpaghettiDetective/obico-server/tree/release/ml_api),
a free service you run beside PrintStash. Photos stay between the two. The
default installation does not include it, and nothing runs until you set it up.

## 1. Run the detector

Save this as `docker-compose.override.yml` next to PrintStash's
`docker-compose.yml`, choose your own token, and run `docker compose up -d`:

```yaml
services:
  obico-ml:
    image: ghcr.io/thespaghettidetective/obico-ml-api-cpu:release
    restart: unless-stopped
    environment:
      ML_API_TOKEN: choose-a-long-random-token
```

It needs no published port. Expect about 1 GB of disk, under 1 GB of memory and
around one second of one CPU core for each photo. The image is available for
amd64 and arm64. On a small arm64 board each photo takes longer, so start with
one printer there. You can also run it on another machine: publish port 3333 to
your own network only.

In the advanced stack, add `networks: [printstash_net]` to the service. There
the PrintStash address for the detector is `http://api:8000`.

## 2. Connect it

In **Settings → Failure alerts**, enter:

| Field | With the file above |
| --- | --- |
| Detector address | `http://obico-ml:3333` |
| Access token | The value of `ML_API_TOKEN` |
| PrintStash address for the detector | `http://printstash:3000` |

The detector downloads each photo from PrintStash, so the last address must work
from the detector's side. `localhost` does not, because it means the detector's
own container. Choose **Test** to check both directions, then **Save**.

| Test result | What to check |
| --- | --- |
| This address is not in the allowed networks | See [Network access](#network-access). |
| The detector does not answer at this address | Is it running? Are both services in the same Compose project? |
| The detector refused the access token | The token must match `ML_API_TOKEN`. |
| The detector cannot download photos | The PrintStash address does not work from the detector. |
| This is not an Obico ML server, or its model did not load | Read the detector's log. |

## 3. Choose the printers

The printer needs a [camera](cameras.md). Its primary camera is used, or the
first enabled one. Open the printer's **Settings**, turn on **Watch prints for
failures** and choose a sensitivity. High notices failures sooner and is wrong
more often.

To hear about it outside PrintStash, select **Print may be failing** in a
channel under **Settings → Notifications**. Existing channels do not send it
until you select it. The line below the switch says whether a channel sends it, and
an administrator can add it to a channel there.

## What happens during a print

PrintStash takes a photo about every 15 seconds while the printer prints. One
odd photo is not enough: it alerts when recent photos look clearly worse than
the rest of the print. The first five minutes never alert.

There is one open alert per print. It appears on the printer, on the Printers
page and under **Requires attention** on Home. **Not a failure** closes it and
asks for stronger evidence for the rest of that print. The alert also closes
when the print ends. Anyone who can control the printer can dismiss it.

While a print is not being watched, the printer's page says why: no camera, the
camera or the detector does not answer, or the photos are late. PrintStash
keeps trying, less often while the problem lasts.

## Limits

- Detection can miss a failure or alert about a good print. Do not leave a
  printer unattended because of it.
- It recognizes loose filament ("spaghetti"). It does not see layer shifts,
  under-extrusion, a wrong temperature or fire.
- It needs a steady, lit view of the plate. A dark or badly framed camera sees
  nothing.
- Paused prints are not checked.
- Some printers admit one camera viewer at a time, so a live view may delay the
  photos.
- With many printers, one detector may not keep up. The printer's page then
  says that photos are delayed.

## Network access

The detector must be in one of the networks listed in
`VAULT_FAILURE_DETECTOR_ALLOWED_NETWORKS`. The default permits RFC 1918 IPv4 and
IPv6 unique local addresses. Set it to an empty value on hosted vaults, which
turns the detector off.
Addresses of the PrintStash server itself are refused. For a detector on the
same machine without containers, add `127.0.0.0/8`.

Each photo is offered to the detector at an unguessable address that works once
and expires after 30 seconds. The access token is stored encrypted and is never
shown again. If you change the detector's address, enter the token again.
