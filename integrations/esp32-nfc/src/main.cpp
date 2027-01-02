#include <Arduino.h>
#include <Wire.h>
#include <Adafruit_PN532.h>
#include "printstash_tag.h"

Adafruit_PN532 reader(26, 27, &Wire);

bool readLabel(char (&ref)[33]) {
  uint8_t cc[4];
  if (!reader.ntag2xx_ReadPage(3, cc) || cc[0] != 0xe1 || (cc[1] >> 4) != 1)
    return false;
  uint8_t data[256];
  const size_t capacity = cc[2] * 8;
  for (size_t pos = 0; pos < capacity && pos < sizeof(data); pos += 4) {
    if (!reader.ntag2xx_ReadPage(4 + pos / 4, data + pos)) return false;
    const auto result = printstash::parse(data, pos + 4, ref);
    if (result != printstash::Result::incomplete)
      return result == printstash::Result::found;
  }
  return false;
}

void setup() {
  Serial.begin(115200);
  Wire.begin(21, 22);
  while (!reader.begin() || !reader.getFirmwareVersion() ||
         !reader.SAMConfig() || !reader.setPassiveActivationRetries(2)) {
    Serial.println("PS1 NO_READER");
    delay(2000);
  }
}

void loop() {
  uint8_t uid[10], length = 0;
  if (!reader.readPassiveTargetID(PN532_MIFARE_ISO14443A, uid, &length, 1000))
    return;
  char ref[33];
  if (length == 7 && readLabel(ref)) {
    Serial.print("PS1 ");
    Serial.println(ref);
  } else if (length == 7) {
    char serial[15];
    printstash::formatUid(uid, serial);
    Serial.print("PS2 ");
    Serial.println(serial);
  } else {
    Serial.println("PS1 INVALID");
  }
  delay(1000);
}
