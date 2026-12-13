#include <cassert>
#include <cstdint>
#include <iostream>
#include <string>

#include "../ee02_photo_frame/firmware_core.h"
#include "../ee04_photo_frame/battery_voltage.h"
#include "../ee04_photo_frame/low_battery_badge.h"
#include "../ee04_photo_frame/next_button.h"

namespace {

struct BadgeCanvas {
  int width;
  int height;
  int rectangles = 0;
  std::string label;

  void checkBounds(int x, int y, int w, int h) const {
    using namespace photo_frame;
    const int left = width - kBatteryBadgeMargin - kBatteryBadgeWidth;
    assert(x >= left && x + w <= width - kBatteryBadgeMargin);
    assert(y >= kBatteryBadgeMargin &&
           y + h <= kBatteryBadgeMargin + kBatteryBadgeHeight);
    assert(x >= 0 && y >= 0 && x + w <= width && y + h <= height);
  }

  void fillRect(int x, int y, int w, int h, std::uint16_t colour) {
    checkBounds(x, y, w, h);
    assert(colour == 0 || colour == 0xffff);
    if (rectangles == 0) {
      assert(w == photo_frame::kBatteryBadgeWidth);
      assert(h == photo_frame::kBatteryBadgeHeight);
      assert(colour == 0);
    }
    ++rectangles;
  }

  void drawChar(int x, int y, char c, std::uint16_t ink,
                std::uint16_t background, std::uint8_t scale) {
    checkBounds(x, y, 6 * scale, 8 * scale);
    assert(ink == 0 && ink == background && scale == 2);
    label += c;
  }
};

}  // namespace

int main() {
  using namespace photo_frame;

  static_assert(validGeometry(1200, 1600, kP133PortraitWidth,
                              kP133PortraitHeight));
  static_assert(validGeometry(1600, 1200, kP133PortraitWidth,
                              kP133PortraitHeight));
  static_assert(validGeometry(480, 800, kP073PortraitWidth,
                              kP073PortraitHeight));
  static_assert(validGeometry(800, 480, kP073PortraitWidth,
                              kP073PortraitHeight));
  static_assert(!validGeometry(800, 480, kP133PortraitWidth,
                               kP133PortraitHeight));
  static_assert(!validGeometry(1200, 1600, kP073PortraitWidth,
                               kP073PortraitHeight));
  static_assert(knownGeometry(1200, 1600));
  static_assert(knownGeometry(800, 480));
  static_assert(!knownGeometry(800, 600));
  static_assert(rawSize(1200, 1600) == 960000);
  static_assert(rawSize(800, 480) == 192000);
  static_assert(highPixel(0x52) == 5);
  static_assert(lowPixel(0x52) == 2);
  static_assert(validPackedByte(0x05));
  static_assert(!validPackedByte(0x06));

  const std::array<std::uint32_t, kBatterySampleCount> stable{
      1899, 1940, 1939, 1945, 1938, 1943, 1942, 1940, 9000};
  assert(batteryMillivolts(stable) == 3880);
  const std::array<std::uint32_t, kBatterySampleCount> noisy{
      1300, 1400, 1600, 1800, 1900, 1990, 2150, 2180, 2200};
  assert(batteryMillivolts(noisy) == 0);
  std::array<std::uint32_t, kBatterySampleCount> boundary{};
  assert(batteryMillivolts(boundary) == 0);
  boundary.fill(1250);
  assert(batteryMillivolts(boundary) == 2500);
  boundary.fill(2175);
  assert(batteryMillivolts(boundary) == 4350);
  boundary.fill(2176);
  assert(batteryMillivolts(boundary) == 0);

  // Use a synthetic threshold to cover the boundary, not a pack setting.
  static_assert(validBatteryWarningThreshold(0));
  static_assert(validBatteryWarningThreshold(3800));
  static_assert(!validBatteryWarningThreshold(-1));
  static_assert(!validBatteryWarningThreshold(2499));
  static_assert(!validBatteryWarningThreshold(4351));
  static_assert(!shouldShowLowBatteryBadge(3750, 0));
  static_assert(!shouldShowLowBatteryBadge(0, 3800));
  static_assert(!shouldShowLowBatteryBadge(2499, 3800));
  static_assert(!shouldShowLowBatteryBadge(3750, 4351));
  static_assert(shouldShowLowBatteryBadge(3750, 3800));
  static_assert(shouldShowLowBatteryBadge(3800, 3800));
  static_assert(!shouldShowLowBatteryBadge(3801, 3800));

  for (auto canvas : {BadgeCanvas{800, 480, 0, {}},
                      BadgeCanvas{480, 800, 0, {}}}) {
    drawLowBatteryBadge(canvas, canvas.width, canvas.height, 0, 0xffff);
    assert(canvas.rectangles == 6);
    assert(canvas.label == "CHARGE SOON");
  }
  BadgeCanvas tooSmall{1, 1, 0, {}};
  drawLowBatteryBadge(tooSmall, tooSmall.width, tooSmall.height, 0, 0xffff);
  assert(tooSmall.rectangles == 0 && tooSmall.label.empty());

  static_assert(!shouldAdvance(FrameTrigger::reset, false));
  static_assert(!shouldAdvance(FrameTrigger::reset, true));
  static_assert(!shouldAdvance(FrameTrigger::timer, false));
  static_assert(shouldAdvance(FrameTrigger::timer, true));
  static_assert(shouldAdvance(FrameTrigger::nextButton, false));
  static_assert(shouldAdvance(FrameTrigger::nextButton, true));

  NextButton button;
  button.prime(false, 100);
  assert(!button.update(true, 120));    // first bouncing contact
  assert(!button.update(false, 126));
  assert(!button.update(true, 133));
  assert(!button.update(true, 162));
  assert(button.update(true, 163));    // one stable press
  assert(!button.update(true, 500));
  button.prime(true, 20000);           // button held through a refresh
  assert(!button.update(true, 20100));
  assert(!button.update(false, 20120));
  assert(!button.update(false, 20150));
  assert(!button.update(true, 20200));
  assert(button.update(true, 20230));  // a fresh press after release
  button.prime(false, UINT32_MAX - 20);
  assert(!button.update(true, UINT32_MAX - 10));
  assert(button.update(true, 20));     // elapsed time crosses millis() wrap

  int minutes = -1;
  assert(parseClock("23:45", minutes) && minutes == 1425);
  assert(parseClock("00:00", minutes) && minutes == 0);
  assert(!parseClock("24:00", minutes));
  assert(!parseClock("7:00", minutes));
  assert(!parseClock(nullptr, minutes));

  assert(inNightWindow(23 * 60, 22 * 60, 7 * 60));
  assert(inNightWindow(6 * 60 + 59, 22 * 60, 7 * 60));
  assert(!inNightWindow(12 * 60, 22 * 60, 7 * 60));
  assert(inNightWindow(13 * 60, 12 * 60, 14 * 60));
  assert(!inNightWindow(14 * 60, 12 * 60, 14 * 60));
  assert(!inNightWindow(12 * 60, 12 * 60, 12 * 60));
  assert(secondsUntilNightEnd(23 * 60, 7 * 60) == 8U * 3600U);

  std::cout << "EE02/EE04 firmware core tests passed\n";
  return 0;
}
