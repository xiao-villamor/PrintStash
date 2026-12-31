# Failure alerts

PrintStash can watch a print through the printer's camera and alert you, with a
photo, when it may be failing. It never pauses, cancels or changes anything on
the printer. You decide what to do.

The photos are checked by the failure detection model of
[Obico](https://github.com/TheSpaghettiDetective/obico-server). PrintStash can
run it for you, or ask an Obico ML server that you already have. Nothing is
downloaded and nothing runs until you choose one.

## 1. Install the model

Turn on **Install the detection model** during the first setup, or choose
**Install** in **Settings → Failure alerts**. PrintStash downloads one file of
about 200 MB, checks that it is the expected one and starts using it.

- While it watches, the model uses about 600 MB of memory and under one second of
  one CPU core for each photo, measured on a desktop processor. Each printer adds
  one photo about every 15 seconds. When nothing prints, it frees that memory.
- The model runs apart from the rest of PrintStash, with at most 1 GB of memory.
  If it fails, PrintStash goes on and the page says what happened.
- Photos never leave PrintStash.
- Installing it turns on **Watch prints for failures** for each printer with an
  enabled camera, and later for the cameras you add. A printer that you have
  turned on or off yourself keeps your choice.

The file is made by Obico and published under the AGPL-3.0 license. PrintStash
does not include, change or redistribute it. Your installation downloads it from
[Obico's GitHub](https://github.com/TheSpaghettiDetective/obico-server/releases/tag/ml-models-2026-11-23).

The lite image cannot run the model and offers only the server.

**Without internet access:** download `model-weights-5a6b1be1fa.onnx` from that
page on another computer, copy it to `/data/failure-model/` in the PrintStash
volume and choose **Install**. PrintStash checks and uses that file.

Backups do not include the model. After you restore one on a new machine, remove
the detector and install it again.

## Use your own server instead

This suits a small computer, such as a Raspberry Pi, that has another machine to
do the work. PrintStash uses one detector at a time: saving a server removes the
model, and installing the model removes the server.

### Run the server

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

### Connect it

In **Settings → Failure alerts**, choose **Use my server** and enter:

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

## 2. Choose the printers

The printer needs a [camera](cameras.md). Its primary camera is used, or the
first enabled one. In the printer's **Settings**, **Watch prints for failures**
turns it on or off, and you can choose a sensitivity. High notices failures sooner and is wrong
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

To revisit an alert, select the print in the printer’s history. If you have
camera access, **Failure alert photos** shows the saved image and when the
alert appeared. You can see when someone dismissed it or whether the print
ended before anyone responded. Select a thumbnail to open the full image.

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

This applies only to your own server. The detector must be in one of the networks listed in
`VAULT_FAILURE_DETECTOR_ALLOWED_NETWORKS`. The default permits RFC 1918 IPv4 and
IPv6 unique local addresses. An empty value refuses every server.
Addresses of the PrintStash server itself are refused. For a detector on the
same machine without containers, add `127.0.0.0/8`.

Each photo is offered to the detector at an unguessable address that works once
and expires after 30 seconds. The access token is stored encrypted and is never
shown again. If you change the detector's address, enter the token again.
