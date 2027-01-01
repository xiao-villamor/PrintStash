#pragma once

#include <stddef.h>
#include <stdint.h>
#include <string.h>

namespace printstash {
inline void formatUid(const uint8_t *uid, char (&out)[15]) {
  constexpr char hex[] = "0123456789abcdef";
  for (size_t i = 0; i < 7; ++i) {
    out[i * 2] = hex[uid[i] >> 4];
    out[i * 2 + 1] = hex[uid[i] & 15];
  }
  out[14] = '\0';
}

enum class Result { incomplete, invalid, found };

inline Result uri(const uint8_t *record, size_t size, char (&ref)[33]) {
  if (size < 6 || record[0] != 0xd1 || record[1] != 1 ||
      record[2] != size - 4 || record[3] != 'U' || record[4] > 4)
    return Result::invalid;

  const uint8_t *url = record + 5;
  size -= 5;
  if (!record[4]) {
    if (size >= 8 && !memcmp(url, "https://", 8)) {
      url += 8;
      size -= 8;
    } else if (size >= 7 && !memcmp(url, "http://", 7)) {
      url += 7;
      size -= 7;
    } else {
      return Result::invalid;
    }
  }
  constexpr char path[] = "/materials?roll=";
  constexpr size_t suffix = sizeof(path) - 1 + 32;
  if (size <= suffix || memcmp(url + size - suffix, path, sizeof(path) - 1))
    return Result::invalid;
  for (size_t i = 0; i < size - suffix; ++i) {
    const uint8_t c = url[i];
    if (!(('a' <= c && c <= 'z') || ('A' <= c && c <= 'Z') ||
          ('0' <= c && c <= '9') || c == '.' || c == '-' || c == ':' ||
          c == '[' || c == ']'))
      return Result::invalid;
  }
  const uint8_t *id = url + size - 32;
  for (size_t i = 0; i < 32; ++i)
    if (!(('0' <= id[i] && id[i] <= '9') || ('a' <= id[i] && id[i] <= 'f')))
      return Result::invalid;
  memcpy(ref, id, 32);
  ref[32] = 0;
  return Result::found;
}

inline Result parse(const uint8_t *data, size_t size, char (&ref)[33]) {
  size_t offset = 0;
  while (offset < size) {
    const uint8_t type = data[offset++];
    if (!type) continue;
    if (type > 3) return Result::invalid;
    if (offset == size) return Result::incomplete;
    const size_t length = data[offset++];
    if (length == 255 || (type != 3 && length != 3)) return Result::invalid;
    if (length > size - offset) return Result::incomplete;
    if (type == 3) return uri(data + offset, length, ref);
    offset += length;
  }
  return Result::incomplete;
}
}
