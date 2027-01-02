# USB spool reader

This optional companion opens a local roll in the signed-in PrintStash tab.
It needs no Wi-Fi, device account or API key. It reads a PrintStash URL or a paired tag identifier.
It does not decode proprietary filament data.

## Assemble the reference reader

Use an ESP32 DevKit with a data-capable USB cable and a PN532 breakout
that supports 3.3 V I²C. Disconnect power before wiring. Select I²C on the
breakout. Check [the breakout wiring guide](https://learn.adafruit.com/adafruit-pn532-rfid-nfc/breakout-wiring)
for mode switches and any pull-ups required by your board.

| ESP32 | PN532 |
| --- | --- |
| 3V3 | 3.3 V supply on a compatible module |
| GND | GND |
| GPIO21 | SDA |
| GPIO22 | SCL |
| GPIO26 | IRQ |
| GPIO27 | reset input (RSTPD_N) |

Leave reset outputs disconnected. Use 3.3 V logic on the ESP32.
From this directory, build and flash with PlatformIO.

```sh
pio run
pio run --target upload
```

## Scan a roll

1. On a signed-in administrator account, open Materials and choose **Print
   label** from a roll's menu. Copy the address of **Open spool**.
2. With a phone NFC writer, write the address as a single NFC Forum URI
   record on a writable [NTAG213, 215 or 216](https://www.nxp.com/docs/en/data-sheet/NTAG213_215_216.pdf).
   Choose URL, not plain text. The reader accepts a short record within
   the first 256 bytes of tag data. Keep the tag writable while testing.
3. Connect the ESP32 to the computer running the browser. In a desktop
   [Web Serial](https://developer.mozilla.org/en-US/docs/Web/API/Web_Serial_API)
   browser such as Chrome or Edge, open PrintStash over HTTPS or localhost.
   With at least one local roll registered, choose **Materials → Scan NFC**,
   select the USB port, then hold the tag near the reader until the roll opens.
   Each scan stops after one result, cancellation or 30 seconds.

## Reuse an existing tag

For a compatible ISO 14443A tag with a stable seven-byte UID, you can keep
the contents intact. This also works for a blank tag or a tag that points
to your old Spoolman server. Flash the updated firmware, connect the reader
and use a Web Serial browser as above.

1. In **Materials**, open the roll menu and choose **Edit**. If the
   [import](../../docs/provider-support.md#import-a-spoolman-snapshot) suggested
   a UID, choose **Verify NFC tag**. Otherwise choose **Pair NFC tag**.
   Select the USB port and present only the intended tag. If the UID differs,
   check the roll. To correct a duplicate or wrong suggestion, choose
   **Discard suggestion** on the incorrect roll and save. Check archived
   rolls too. The original custom field remains available for reference.
2. Check the 14 hexadecimal digits and choose **Save**. PrintStash stores
   the UID on the roll. No data is written to the tag.
3. Choose **Scan NFC** to reopen the roll. A phone reading an existing URL
   will still open that URL. A readable PrintStash URL takes priority over
   UID pairing on the companion.
4. To reuse a tag, choose **Edit → Unlink NFC tag** on the original roll
   and save before pairing another roll. Restore archived rolls first.

UIDs can be copied. Confirm the roll before weighing or assigning it.

For diagnostics close the browser connection and run `pio device monitor`.
At 115200 baud the reader emits `PS1` followed by a space and the 32-character
roll reference for a PrintStash URL. Otherwise it emits `PS2` and a space
followed by the 14 lowercase hexadecimal digits of the seven-byte UID.
It repeats while the tag is present. `PS1 NO_READER` means
check wiring and I²C mode. `PS1 INVALID` means retry or check the record.
Close the monitor before scanning in the browser.

The browser uses its current PrintStash installation. The tag is a selector,
never proof of ownership. A scan does not change stock or assign a printer.

## Test without hardware

```sh
mkdir -p .pio
g++ -std=c++11 -Wall -Wextra -Werror -pedantic -Iinclude tests/reader_test.cpp -o .pio/reader-test
.pio/reader-test
```
