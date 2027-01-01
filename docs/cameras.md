# Printer cameras

Open a printer's **Settings → Cameras** to add a feed. Name the view so an
operator can recognize it, then use **Test camera** to see a fresh image before
saving. Mark the preferred view **Primary camera**. Open **Cameras** on the
printer page to select an enabled view. The camera button on a fleet card opens
that printer's viewer.

Camera access is granted per user and per printer in **Settings → Users**. Open
the person, open the access menu of the printer and choose a level under
**Cameras**.
View allows snapshot and available live playback. Manage also allows testing
saved cameras and changing their names, enabled and primary settings, or
removing them. Superusers administer grants and configure source URLs and
credentials. A printer grant does not grant camera access. A user with only a
camera grant can open the printer's direct link to see its camera workspace.

## Supported sources

| Settings source | Input | Snapshot | Live |
| --- | --- | --- | --- |
| HTTP snapshot | HTTP(S) JPEG or PNG, with optional Basic or Digest | Yes | |
| MJPEG | HTTP(S) multipart JPEG, with optional Basic or Digest | First JPEG | MJPEG passthrough |
| Moonraker webcam | A camera from `server.webcams.list` | Advertised snapshot or first MJPEG frame | Advertised MJPEG |
| Bambu chamber | A1, A1 mini, A2L, P1P, P1S over TLS on port 6000 | Yes | |
| Bambu chamber | X1, X1 Carbon, X1E, X2D, P2S and the H2 series over RTSP on port 322, through the go2rtc gateway | JPEG | MJPEG |
| go2rtc gateway | RTSP, RTSPS, RTSPX, RTMP, HTTP MJPEG/JPEG/HLS, ONVIF, HomeKit, and FFmpeg network inputs | JPEG | MJPEG when provided by the camera or requested as the transcode |

Use the HTTP or MJPEG source for a known OctoPrint snapshot or stream URL.
There is no OctoPrint-specific discovery. Moonraker relative URLs resolve
against its configured base URL, including its port. Imported endpoints are
frozen at import. Reimport a webcam to update its advertised endpoints.
PrintStash sends the Moonraker API key to the discovery API only.

The Bambu chamber source uses the printer's saved LAN hostname, serial number,
and access code, so there is no camera address to write. If the access code
changes, update the printer connection and the camera follows.

- **A1, A1 mini, A2L, P1P and P1S** send still images. Some printers admit one
  chamber viewer at a time. Close Bambu Studio live view if the chamber returns
  no image. If **Test camera** reports an unverified certificate, check the
  printer address and serial number. PrintStash checks the camera’s identity
  before sending the access code. If the connection is refused, check that
  the printer is on and allows live view.
- **X1, X1 Carbon, X1E, X2D, P2S and the H2 series** send video over RTSP. This
  needs the go2rtc gateway, and LAN live view turned on at the printer.
  The gateway does not verify the printer's certificate.

Both follow behavior reported by others. PrintStash has not been tried against
a real Bambu camera.

## go2rtc gateway

The go2rtc gateway adds network video protocols and transcoding. The default
installation includes it: the all-in-one image runs go2rtc beside the API, on
loopback, as its own reserved user (`10002`), which cannot read PrintStash's
data. The advanced stack runs the same pinned go2rtc release as the
`camera-gateway` service, reachable only from the API on a private Compose
network. Neither publishes a gateway port. PrintStash registers streams in
memory and proxies authorized media requests. The browser only connects to
PrintStash.

`VAULT_CAMERA_GATEWAY_URL` points the API at the gateway. The image and the
advanced stack set it. To run without the gateway, set it to an empty value.
Built-in sources keep working, and the go2rtc source is unavailable. In the
advanced stack, also add `--scale camera-gateway=0` to Compose commands.
The TrueNAS app runs without it, because TrueNAS starts the container as a
regular user and the bundled gateway needs root at start.

Use direct HTTP sources for Digest authentication. The gateway accepts Basic
authentication for HTTP sources and URL userinfo for RTSP and other protocols
that support it. For FFmpeg, enter `ffmpeg:<remote-media-url>` and choose the
output in the form. Arbitrary local device paths and FFmpeg options are outside
this input format. The gateway can use MJPEG to make RTSP or HLS live in the
browser. H.264 transcode is available as a snapshot source. H.264 live playback
requires a separate browser transport.

Choose **Auto** to let go2rtc probe for hardware, or **None** for software.
For VA-API and Intel Quick Sync, map `/dev/dri` into the container that runs the
gateway: the all-in-one container, or `camera-gateway` in the advanced stack.
The all-in-one gateway joins the group that owns the render nodes, unless that
group is `PGID`. The image includes the VA-API drivers, and on amd64 Intel's
media and Quick Sync runtimes. For CUDA, install NVIDIA Container Toolkit,
grant the container GPU access, and enable its video capability. For V4L2 M2M,
map the relevant video devices. Encoder and
codec combinations depend on the FFmpeg build, devices and drivers. Test each
selected combination before relying on it. The stock CUDA and V4L2 M2M
templates are intended for H.264. See the [go2rtc FFmpeg guide](https://github.com/AlexxIT/go2rtc/tree/v1.9.15/internal/ffmpeg).

## Photo when a print ends

A printer with an enabled camera keeps one photo from its primary camera each
time a print completes or fails. Turn it off under **Settings → Cameras → Photo
when a print ends**. PrintStash photographs prints that it sees end: a print
that ends while PrintStash is stopped or the printer is unreachable has no
photo. A cancelled print has none, unless it was cancelled after a Bambu Lab
printer had begun to finish it. A camera that does not answer is asked
again for a few seconds, then the print stays without a photo. A Bambu Lab
printer that reports its stages is photographed when the last layer is done,
while it unloads the filament or finishes the print, before it moves the bed.

The photo appears with the last job on the printer page, in the printer's
**Jobs** tab, in the print you open from the Model's **Activity** and in Statistics. Select it to see
it large. These views require camera access. The [bed label](provider-support.md#bed-label)
can separately share a preview until the bed is cleared. This is off by default.
Photos count as
storage, are included in backups and are deleted with their print.

A notification channel sends the photo with print completed and print failed
messages when **Include photo** is on. It is on for new channels and off for
channels created before this option existed. The message waits up to 20 seconds
for the photo, then goes out as text. Discord, Telegram and ntfy receive the
picture, and WeCom receives it as a second message. A webhook receives only its
description, never the image. Bark, Feishu and DingTalk receive only text and do
not wait. Telegram captions are limited to 1,024 characters, so a longer message
goes out as text. See [Notification channels](notifications.md).

## Did it come out well?

After a print finishes or fails, you can record whether the part came out
well. If you cancelled a print after it started, choose **Record partial
result** to say whether the part is usable. Choose **No** to record what
went wrong. The question appears with the last job on the printer page
and in print history. You can also follow the print link in a notification.
On a Model, choose **Record result** and select a print, or choose **Another
print that is not listed** to add one PrintStash never saw.
If the printer waits for someone to release its bed, **Came out well** and **Came out badly** in the queue answer and
release it at once. Answering needs the Print role on
that printer. You can change or remove the answer at any time, and an
unanswered print blocks nothing. A print that came out badly counts as failed
in [Statistics](statistics.md) and no longer marks its Revision Known Good. A
print that came out well counts as completed, also when the printer reported a
failure. The job itself still says Completed, Failed or Cancelled. Queueing a
failed job again removes its answer.

## Network and media security

Have the vault operator set `VAULT_CAMERA_ALLOWED_NETWORKS` to a
comma-separated list of camera LAN CIDRs. Every source, including each one the
gateway opens, must resolve within it. The gateway address itself is deployment
configuration and needs no entry.
The self-hosted default permits RFC 1918 IPv4 and IPv6 unique local addresses.
Configure an empty value on hosted vaults. LAN camera access from hosted vaults
requires a future site connector.

PrintStash resolves and checks every DNS answer before dialing a pinned IP.
Loopback, link-local, metadata, multicast, unspecified and local listener
addresses are blocked even when a configured CIDR includes them. PrintStash
does not follow redirects. The dedicated gateway interprets its own media
protocols, including playlists and any follow-up addresses they contain.
Restrict gateway egress at the host firewall to trusted camera networks. The
bundled gateway shares the PrintStash container's network.
Keep the gateway config read-only and its logging disabled. PrintStash stores
whole source URLs and credentials encrypted and never returns them in reads.

Snapshots for viewing are held only in each API process's bounded five-second
cache. The [photo of a finished print](#photo-when-a-print-ends) is stored.
Direct captures have a five-second timeout. The gateway has up to twelve seconds
for encoder startup or a keyframe. The viewer requests frames while visible.
On outages it retains the last
displayed image with a capture time and greys it out. An image older than ten
seconds is marked stale. Live streams are bounded to short sessions, so
reconnects recheck grants.

Protocol references include [Moonraker's webcam API](https://moonraker.readthedocs.io/en/latest/external_api/webcams/),
[Open Bambu Networking](https://github.com/ClusterM/open-bamboo-networking)
and [Bambuddy](https://github.com/maziggy/bambuddy).
