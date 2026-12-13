#pragma once

#include <algorithm>
#include <array>
#include <cstddef>
#include <cstdint>

namespace photo_frame {

constexpr std::size_t kBatterySampleCount = 9;

// The two 10 kΩ resistors halve the BAT voltage before the ADC.
// Reject implausible medians and noisy sample sets; zero means omit the sample.
inline std::uint16_t batteryMillivolts(
    std::array<std::uint32_t, kBatterySampleCount> midpointMv) {
  std::sort(midpointMv.begin(), midpointMv.end());
  const auto midpoint = midpointMv[4];
  if (midpoint < 1250 || midpoint > 2175 || midpointMv[6] - midpointMv[2] > 80) {
    return 0;
  }
  return static_cast<std::uint16_t>(2 * midpoint);
}

}  // namespace photo_frame
