#include <cassert>
#include <cstdint>
#include <iostream>

#include "../ee02_photo_frame/firmware_core.h"
#include "../ee04_photo_frame/battery_voltage.h"
#include "../ee04_photo_frame/next_button.h"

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
