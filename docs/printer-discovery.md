# Find printers on your network

PrintStash looks for printers on your local network and offers the ones you have
not added yet. Only administrators see them.

## Add a found printer

1. Open **Printers → Add printer**. **Found on your network** lists what
   PrintStash knows and keeps filling while it listens.
2. Choose **Add** next to a printer.
3. Enter what no network can tell: the access code, password or API key.
4. Choose **Add printer**. PrintStash tries the connection first and says why it
   failed. **Add anyway** saves a printer that is switched off.

**Edit details** opens every field of the form. The form for entering a printer by
hand stays below the list.

Hide a printer you do not want with the crossed-out eye. **Show hidden** brings it
back.

## Get a key from OctoPrint

OctoPrint 1.3.10 and later can hand out a key, so you need not copy one:

1. In **Add printer**, choose **Ask OctoPrint for a key**.
2. Open OctoPrint and press **Allow** within five minutes.
3. Choose **Add printer**.

PrintStash keeps the key on the server and never shows it. Closing the dialog ends
the request. The button appears only when OctoPrint's Application Keys plugin
answers. You can always enter a key by hand.

## Use a `.local` name

A printer's address may end in `.local`, for example `octopi.local`, when PrintStash
runs directly on your network: without Docker, or with
[host networking](deployment.md#printer-discovery-and-host-networking). Behind
Docker's default network, use the IP address. `VAULT_PRINTER_DISCOVERY_NETWORK` set
to `bridge` or `off` stops PrintStash from asking the network for these names.

## Search every address

Opening the dialog only listens. **Search network** also asks each address of your
range. It takes a few seconds.

In Docker's default network PrintStash hears no announcements, so it asks for your
range first, for example `192.168.1.0/24`. It suggests one when your browser's
address gives it away. Check it before you search: PrintStash remembers it.
[Host networking](deployment.md#printer-discovery-and-host-networking) lets it
listen too.

## Choose when to search

**Settings → Printer discovery** shows which ways of finding printers work on your
installation.

| Setting | Default | Meaning |
| --- | --- | --- |
| Search in the background | On, every hour | Listens for announcements for a few seconds |
| Address search | When I ask | **Also in the background** repeats it with every search. **Off** disables it |
| Network ranges | None | Up to four private ranges of at most 256 addresses |

`VAULT_PRINTER_DISCOVERY_NETWORK=off` turns discovery off for the whole server.

## What PrintStash sends

- A few multicast DNS questions for OctoPrint, Moonraker and PrusaLink, one Elegoo
  broadcast and nothing to Bambu Lab printers, which announce themselves.
- In an address search, a few plain reads to each address: TCP ports `80`,
  `5000`, `7125` and `9999`, UDP ports `3000` and `52700`.
- Never a password, a key or a printer command. It follows no redirects.

It shows a device only when the answer is one a known printer gives. Other devices
on the network are neither listed nor stored. Public addresses are refused.

A printer leaves the list after three searches without an answer, or after a week.

## A printer is missing

- **Klipper**: Moonraker announces itself only with `[zeroconf]` in
  `moonraker.conf`. An address search finds it without.
- **Bambu Lab**: the printer must be on the same network as PrintStash. Behind
  Docker's default network, enter it by hand.
- **Another subnet or VLAN**: announcements stay inside one network. Add the range
  in Settings and run an address search.
- **Prusa printers with PrusaLink inside**: turn on PrusaLink in the printer's
  network settings. It announces itself since firmware 6.0.0, under the network name
  the printer has. With older firmware, use an address search. Not tried on a
  printer.
- **PrusaLink on a Raspberry Pi**: only its announcement is recognised, so an
  address search does not find it. Behind Docker's default network, enter it by hand.
- **Duet, Flashforge and Raise3D**: enter them by hand.

[Provider support](provider-support.md#finding-printers-on-the-network) lists what
each detector accepts. The Bambu Lab and Elegoo detectors are in beta: they follow
the protocol, and nobody has confirmed them on a real printer yet.
