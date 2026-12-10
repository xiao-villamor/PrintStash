# Printer cameras

Open a printer's **Settings → Cameras** to add a feed. Name the view so an
operator can recognize it, then use **Test camera** to see a fresh image before
saving. Mark the preferred view **Primary camera**. Open **Cameras** on the
printer page to select an enabled view. The camera button on a fleet card opens
that printer's viewer.

Camera access is granted per user and per printer in **Settings → Access →
Printer access**. Select a user and printer, then set **Camera access**.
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
| Bambu chamber | A1, A1 mini, P1P, P1S over TLS on port 6000 | Yes | |
| go2rtc gateway | RTSP, RTSPS, RTSPX, RTMP, HTTP MJPEG/JPEG/HLS, ONVIF, HomeKit, and FFmpeg network inputs | JPEG | MJPEG when provided by the camera or requested as the transcode |

Use the HTTP or MJPEG source for a known OctoPrint snapshot or stream URL.
There is no OctoPrint-specific discovery. Moonraker relative URLs resolve
against its configured base URL, including its port. Imported endpoints are
frozen at import. Reimport a webcam to update its advertised endpoints.
PrintStash sends the Moonraker API key to the discovery API only.

The Bambu chamber source uses the printer's saved LAN hostname, serial number,
and access code. Some printers admit one chamber viewer at a time. Close Bambu
Studio live view if the chamber returns no image. Use go2rtc for the LAN RTSP
feed on Bambu X1, H2 and P2 models that expose it. The input format for Bambu
TLS models with a certificate go2rtc cannot verify is
`rtspx://bblp:<access-code>@<printer-ip>:322/streaming/live/1`. RTSPX skips TLS
certificate verification. Prefer RTSPS when go2rtc can verify the certificate.

## Optional go2rtc gateway

The default installation handles built-in cameras without FFmpeg. For the
gateway source, run Compose from the repository with its
[go2rtc configuration](../deploy/cameras/go2rtc.yaml).

```sh
VAULT_CAMERA_GATEWAY_URL=http://camera-gateway:1984 \
  docker compose --profile cameras up -d
```

For the advanced stack, add `-f docker-compose.advanced.yml`. Place the gateway
URL in your Compose `.env` file for subsequent restarts. Keep port 1984 on the
private Compose network. The internal RTSP socket for FFmpeg binds to gateway
loopback. PrintStash registers streams in memory and proxies authorized media
requests. The browser only connects to PrintStash.

Use direct HTTP sources for Digest authentication. The gateway accepts Basic
authentication for HTTP sources and URL userinfo for RTSP and other protocols
that support it. For FFmpeg, enter `ffmpeg:<remote-media-url>` and choose the
output in the form. Arbitrary local device paths and FFmpeg options are outside
this input format. The gateway can use MJPEG to make RTSP or HLS live in the
browser. H.264 transcode is available as a snapshot source. H.264 live playback
requires a separate browser transport.

Choose **Auto** to let go2rtc probe for hardware, or **None** for software.
For VA-API and Intel Quick Sync, add a Compose override mapping `/dev/dri` to
the gateway service and give its process access to the render node. For CUDA,
install NVIDIA Container Toolkit, grant the service GPU access, and enable its
video capability. For V4L2 M2M, map the relevant video devices. Encoder and
codec combinations depend on the FFmpeg build, devices and drivers. Test each
selected combination before relying on it. The stock CUDA and V4L2 M2M
templates are intended for H.264. See the [go2rtc FFmpeg guide](https://github.com/AlexxIT/go2rtc/tree/v1.9.15/internal/ffmpeg).

## Network and media security

Have the vault operator set `VAULT_CAMERA_ALLOWED_NETWORKS` to a
comma-separated list of camera LAN CIDRs, plus the gateway network if used.
The self-hosted default permits RFC 1918 IPv4 and IPv6 unique local addresses.
Configure an empty value on hosted vaults. LAN camera access from hosted vaults
requires a future site connector.

PrintStash resolves and checks every DNS answer before dialing a pinned IP.
Loopback, link-local, metadata, multicast, unspecified and local listener
addresses are blocked even when a configured CIDR includes them. PrintStash
does not follow redirects. The dedicated gateway interprets its own media
protocols, including playlists and any follow-up addresses they contain.
Restrict gateway egress at the host firewall to trusted camera networks.
Keep the gateway config read-only and its logging disabled. PrintStash stores
whole source URLs and credentials encrypted and never returns them in reads.

Snapshots are held only in each API process's bounded five-second cache.
Direct captures have a five-second timeout. The gateway has up to twelve seconds
for encoder startup or a keyframe. The viewer requests frames while visible.
On outages it retains the last
displayed image with a capture time and greys it out. An image older than ten
seconds is marked stale. Live streams are bounded to short sessions, so
reconnects recheck grants.

Protocol references include [Moonraker's webcam API](https://moonraker.readthedocs.io/en/latest/external_api/webcams/),
[Open Bambu Networking](https://github.com/ClusterM/open-bamboo-networking)
and [Bambuddy](https://github.com/maziggy/bambuddy).
