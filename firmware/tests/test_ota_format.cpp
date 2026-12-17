#include <cassert>
#include <cstdint>
#include <cstring>

#include "../ee04_photo_frame/ota_format.h"

static void accept(forma::ExactMarker& marker, const char* bytes, std::size_t size) {
  marker.accept(reinterpret_cast<const std::uint8_t*>(bytes), size);
}

int main() {
  const char version[] = "FORMA-OTA-1:spectra_7_3_ee04:2:";
  forma::ExactMarker candidate(version);
  const char wrong[] = "FORMA-OTA-1:spectra_7_3_ee04:22:";
  accept(candidate, wrong, sizeof(wrong));
  assert(!candidate.found());
  accept(candidate, version, sizeof(version) - 1);
  assert(!candidate.found());  // Exact NUL termination is required.
  accept(candidate, "", 1);
  assert(candidate.found());

  const char plain[] = "FORMA-OTA-RELEASE-NO-SECRETS";
  char encoded[sizeof(plain)];
  for (std::size_t i = 0; i < sizeof(plain); ++i) encoded[i] = plain[i] ^ 0x20;
  forma::ExactMarker release(encoded, 0x20);
  accept(release, encoded, sizeof(encoded));
  assert(!release.found());
  accept(release, plain, 5);
  accept(release, plain + 5, sizeof(plain) - 5);
  assert(release.found());

  char sha[65]{};
  std::memset(sha, 'e', 64);
  assert(forma::validDigest(sha));
  sha[12] = 'E';
  assert(!forma::validDigest(sha));
  sha[12] = '/';
  assert(!forma::validDigest(sha));
  assert(!forma::validDigest("0123456789abcdef"));
}
