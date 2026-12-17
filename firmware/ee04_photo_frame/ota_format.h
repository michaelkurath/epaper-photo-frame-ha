#pragma once

#include <cstddef>
#include <cstdint>
#include <cstring>

namespace forma {

inline bool validDigest(const char* value) {
  if (std::strlen(value) != 64) return false;
  for (const char* p = value; *p; ++p) {
    if (!(*p >= '0' && *p <= '9') && !(*p >= 'a' && *p <= 'f')) return false;
  }
  return true;
}

class ExactMarker {
 public:
  explicit ExactMarker(const char* marker, char mask = 0) : marker_(marker), mask_(mask) {}
  void accept(const std::uint8_t* buffer, std::size_t count) {
    for (std::size_t i = 0; i < count && !found_; ++i) {
      const char value = static_cast<char>(buffer[i]);
      if (value == decoded(matched_)) {
        if (value == '\0') found_ = true;
        else ++matched_;
      } else {
        // Both fixed-format markers contain no other uppercase F.
        matched_ = value == decoded(0) ? 1 : 0;
      }
    }
  }
  bool found() const { return found_; }
 private:
  char decoded(std::size_t offset) const { return marker_[offset] ^ mask_; }
  const char* marker_;
  const char mask_;
  std::size_t matched_ = 0;
  bool found_ = false;
};

}  // namespace forma
