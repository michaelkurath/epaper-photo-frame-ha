#pragma once

#include <cstdint>

namespace photo_frame {

constexpr int kBatteryBadgeWidth = 172;
constexpr int kBatteryBadgeHeight = 32;
constexpr int kBatteryBadgeMargin = 12;
constexpr char kBatteryBadgeLabel[] = "CHARGE SOON";

// Draw into the existing Seeed_GFX framebuffer in the active rotation.
// Only black and white are needed for legibility over any photo.
template <typename Display>
void drawLowBatteryBadge(Display& display, int width, int height,
                         std::uint16_t ink, std::uint16_t paper) {
  if (width < kBatteryBadgeWidth + 2 * kBatteryBadgeMargin ||
      height < kBatteryBadgeHeight + 2 * kBatteryBadgeMargin) {
    return;
  }
  const int x = width - kBatteryBadgeWidth - kBatteryBadgeMargin;
  const int y = kBatteryBadgeMargin;
  display.fillRect(x, y, kBatteryBadgeWidth, kBatteryBadgeHeight, ink);
  display.fillRect(x + 1, y + 1, kBatteryBadgeWidth - 2,
                   kBatteryBadgeHeight - 2, paper);

  // Empty battery outline, positive terminal, and a single bar.
  display.fillRect(x + 8, y + 10, 18, 12, ink);
  display.fillRect(x + 26, y + 13, 2, 6, ink);
  display.fillRect(x + 10, y + 12, 14, 8, paper);
  display.fillRect(x + 11, y + 13, 3, 6, ink);

  int glyphX = x + 32;
  for (const char letter : kBatteryBadgeLabel) {
    if (letter == '\0') break;
    // The built-in fixed font is 6×8 including spacing. Equal foreground
    // and background means transparent glyph drawing on the white badge.
    display.drawChar(glyphX, y + 8, letter, ink, ink, 2);
    glyphX += 12;
  }
}

}  // namespace photo_frame
