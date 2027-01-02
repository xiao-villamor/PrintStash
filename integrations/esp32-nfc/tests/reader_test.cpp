// A Type 2 tag can select one local roll, never an arbitrary URL or command.
#include "printstash_tag.h"
#include <cassert>
#include <string>
#include <vector>

using printstash::Result;

std::vector<uint8_t> tag(const std::string &url, uint8_t prefix = 4) {
  std::vector<uint8_t> data{0, 1, 3, 0xa0, 0x10, 0x44, 3, uint8_t(url.size()+5),
                            0xd1, 1, uint8_t(url.size()+1), 'U', prefix};
  data.insert(data.end(), url.begin(), url.end());
  data.push_back(0xfe);
  return data;
}

int main() {
  const uint8_t uid[] = {0x04, 0x00, 0x01, 0xaa, 0x0b, 0xff, 0x55};
  char serial[15];
  printstash::formatUid(uid, serial);
  assert(std::string(serial) == "040001aa0bff55");
  const std::string id = "0123456789abcdef0123456789abcdef";
  const std::string target = "print.local:8080/materials?roll=" + id;
  char ref[33];
  auto read = [&](const std::vector<uint8_t> &data) {
    return printstash::parse(data.data(), data.size(), ref);
  };
  auto data = tag(target);
  for (size_t n = 0; n < data.size()-1; ++n)
    assert(printstash::parse(data.data(), n, ref) == Result::incomplete);
  for (uint8_t code = 1; code <= 4; ++code) {
    assert(read(tag(target, code)) == Result::found);
    assert(ref == id);
  }
  assert(read(tag("http://" + target, 0)) == Result::found);
  assert(read(tag("https://" + target, 0)) == Result::found);
  assert(read(tag(target + "&x=1")) == Result::invalid);
  assert(read(tag("elsewhere/" + target)) == Result::invalid);
  assert(read(tag(target.substr(0, target.size()-1) + "g")) == Result::invalid);
  assert(read(tag(target, 5)) == Result::invalid);
  assert(read(tag("file://" + target, 0)) == Result::invalid);
  assert(read({3,255}) == Result::invalid);
  assert(read({3,0}) == Result::invalid);
  assert(read({0xfe}) == Result::invalid);
  data[11] = 'T';
  assert(read(data) == Result::invalid);
}
