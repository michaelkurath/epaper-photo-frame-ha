#include "driver.h"

#include <Arduino.h>
#include <ArduinoJson.h>
#include <HTTPClient.h>
#include <Seeed_GFX.h>
#include <WiFi.h>
#include <esp_sleep.h>
#include <esp_system.h>
#include <driver/rtc_io.h>
#include <sys/time.h>
#include <time.h>

#include "firmware_core.h"
#include "battery_voltage.h"
#include "low_battery_badge.h"
#include "next_button.h"
#include "local_config.h"
#include "forma_ota.h"

#if !defined(PHOTO_FRAME_DISPLAY_MODEL) || !defined(PHOTO_FRAME_DEVICE_PREFIX) || \
    !defined(PHOTO_FRAME_HARDWARE_NAME) || !defined(PHOTO_FRAME_PORTRAIT_WIDTH) || \
    !defined(PHOTO_FRAME_PORTRAIT_HEIGHT)
#error "driver.h must define the complete photo-frame hardware profile"
#endif

namespace {

constexpr char kFirmwareVersion[] = "0.2.5-ha";
forma::Settings gSettings;
bool gOtaMaintenance = false;
constexpr std::uint32_t kWifiTimeoutMs = 30000;
constexpr std::uint32_t kHttpTimeoutMs = 45000;
constexpr std::uint32_t kErrorRetrySeconds = 15 * 60;
constexpr std::uint32_t kMinimumSleepSeconds = 60;
constexpr std::uint32_t kMaximumSleepSeconds = 7 * 24 * 60 * 60;

RTC_DATA_ATTR bool gHasDisplayedFrame = false;

// Seeed EE04 v1.2 PCB label KEY1 (the first key by the charge LED).
// Active-low GPIO2 / D1, separate from the wired RESET switch.
constexpr gpio_num_t kNextButtonPin = GPIO_NUM_2;
constexpr std::uint64_t kNextButtonMask = 1ULL << kNextButtonPin;
photo_frame::NextButton gNextButton;

constexpr auto kPanel = Seeed_Product::Seeed_ePaper_7INCH3_C;
Seeed_GFX epaper(kPanel);

struct DeviceConfig {
  String displayModel;
  std::uint16_t width = 0;
  std::uint16_t height = 0;
  std::size_t rawSize = 0;
  std::uint32_t frameIntervalSeconds = 0;
  std::int64_t serverTime = 0;
  String nightStart;
  String nightEnd;
};

struct FrameResult {
  bool ok = false;
  String frameId;
  String detail;
};

String baseUrl() {
  String value(gSettings.baseUrl);
  while (value.endsWith("/")) {
    value.remove(value.length() - 1);
  }
  return value;
}

String deviceId() {
  String value = WiFi.macAddress();
  value.replace(":", "");
  value.toLowerCase();
  return String(PHOTO_FRAME_DEVICE_PREFIX) + value;
}

void addAuthorization(HTTPClient& http) {
  http.addHeader("Authorization", String("Bearer ") + gSettings.apiToken);
}

bool connectWifi() {
  if (WiFi.status() == WL_CONNECTED) return true;
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);
  WiFi.begin(gSettings.ssid.c_str(), gSettings.password.c_str());
  const std::uint32_t started = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - started < kWifiTimeoutMs) {
    delay(250);
    Serial.print('.');
  }
  Serial.println();
  if (WiFi.status() != WL_CONNECTED) {
    Serial.println("Wi-Fi connection timed out");
    return false;
  }
  Serial.printf("Wi-Fi connected, IP %s, RSSI %d dBm\n",
                WiFi.localIP().toString().c_str(), WiFi.RSSI());
  return true;
}

bool validatePalette(JsonArray palette) {
  static const char* expected[] = {"white", "black", "red",
                                   "yellow", "blue", "green"};
  if (palette.size() != photo_frame::kPaletteSize) {
    return false;
  }
  for (std::size_t index = 0; index < photo_frame::kPaletteSize; ++index) {
    const char* actual = palette[index] | "";
    if (strcmp(actual, expected[index]) != 0) {
      return false;
    }
  }
  return true;
}

bool fetchConfig(DeviceConfig& config, String& detail) {
  HTTPClient http;
  http.setConnectTimeout(kHttpTimeoutMs);
  http.setTimeout(kHttpTimeoutMs);
  if (!http.begin(baseUrl() + "/api/device/config")) {
    detail = "invalid Home Assistant URL";
    return false;
  }
  addAuthorization(http);
  const int status = http.GET();
  if (status != HTTP_CODE_OK) {
    detail = "config HTTP " + String(status);
    http.end();
    return false;
  }

  JsonDocument document;
  const DeserializationError jsonError = deserializeJson(document, http.getStream());
  if (jsonError) {
    detail = "config JSON: " + String(jsonError.c_str());
    http.end();
    return false;
  }

  const int protocol = document["protocol_version"] | 0;
  config.displayModel = document["display_model"] | "";
  config.width = document["width"] | 0;
  config.height = document["height"] | 0;
  config.rawSize = document["raw_size_bytes"] | 0;
  config.frameIntervalSeconds = document["frame_interval_seconds"] | 0;
  config.serverTime = document["server_time"] | 0;
  config.nightStart = document["night_start"] | "";
  config.nightEnd = document["night_end"] | "";
  const JsonArray palette = document["palette"].as<JsonArray>();
  http.end();

  int unusedMinutes = 0;
  if (protocol != 1) {
    detail = "unsupported device protocol " + String(protocol);
  } else if (config.displayModel != PHOTO_FRAME_DISPLAY_MODEL) {
    detail = "server display profile does not match firmware";
  } else if (!photo_frame::validGeometry(
                 config.width, config.height, PHOTO_FRAME_PORTRAIT_WIDTH,
                 PHOTO_FRAME_PORTRAIT_HEIGHT)) {
    detail = "unexpected display geometry";
  } else if (config.rawSize != photo_frame::rawSize(config.width, config.height)) {
    detail = "unexpected RAW size";
  } else if (config.frameIntervalSeconds < kMinimumSleepSeconds ||
             config.frameIntervalSeconds > kMaximumSleepSeconds) {
    detail = "invalid frame interval";
  } else if (config.serverTime <= 0) {
    detail = "invalid server time";
  } else if (!photo_frame::parseClock(config.nightStart.c_str(), unusedMinutes) ||
             !photo_frame::parseClock(config.nightEnd.c_str(), unusedMinutes)) {
    detail = "invalid night window";
  } else if (!validatePalette(palette)) {
    detail = "unexpected colour palette";
  } else {
    return true;
  }
  return false;
}

void setLocalClock(std::int64_t epochSeconds) {
  timeval value{};
  value.tv_sec = static_cast<time_t>(epochSeconds);
  settimeofday(&value, nullptr);
  setenv("TZ", gSettings.timezone.c_str(), 1);
  tzset();
}

bool isNightNow(const DeviceConfig& config, std::uint32_t& sleepSeconds) {
  int start = 0;
  int end = 0;
  if (!photo_frame::parseClock(config.nightStart.c_str(), start) ||
      !photo_frame::parseClock(config.nightEnd.c_str(), end)) {
    return false;
  }
  time_t nowEpoch = time(nullptr);
  tm local{};
  localtime_r(&nowEpoch, &local);
  const int now = local.tm_hour * 60 + local.tm_min;
  if (!photo_frame::inNightWindow(now, start, end)) {
    return false;
  }
  sleepSeconds = photo_frame::secondsUntilNightEnd(now, end) + 60;
  return true;
}

bool configureDisplay(std::uint16_t width, std::uint16_t height) {
  if (!psramFound()) {
    Serial.println("OPI PSRAM not available; check Arduino Tools settings");
    return false;
  }
  bool ready = false;
  for (unsigned attempt = 1; attempt <= 2; ++attempt) {
    ready = epaper.begin(kPanel);
    if (ready) break;
    const auto error = epaper.lastResult();
    Serial.printf("Panel init %u failed: ", attempt);
    Serial.println(error.message);
    if (error.error != GfxError::BusyTimeout || attempt == 2) break;
    delay(1000);  // The vendor driver has powered off after the failed init.
  }
  if (!ready) return false;
  for (std::uint8_t rotation = 0; rotation < 4; ++rotation) {
    epaper.setRotation(rotation);
    if (epaper.width() == width && epaper.height() == height) {
      Serial.printf("Display ready: %u x %u, rotation %u\n", width, height,
                    rotation);
      epaper.fillScreen(TFT_WHITE);
      return true;
    }
  }
  Serial.printf("No rotation matches %u x %u\n", width, height);
  epaper.end();
  return false;
}

std::uint16_t paletteColour(std::uint8_t index) {
  static const std::uint16_t colours[] = {
      TFT_WHITE, TFT_BLACK, TFT_RED, TFT_YELLOW, TFT_BLUE, TFT_GREEN};
  return colours[index];
}

FrameResult downloadFrame(const DeviceConfig& config, bool advance,
                          bool showLowBatteryBadge) {
  FrameResult result;
  HTTPClient http;
  http.setConnectTimeout(kHttpTimeoutMs);
  http.setTimeout(kHttpTimeoutMs);
  http.useHTTP10(true);
  const String endpoint =
      advance ? "/api/device/next.raw" : "/api/device/current.raw";
  if (!http.begin(baseUrl() + endpoint)) {
    result.detail = "invalid frame URL";
    return result;
  }
  const char* headerKeys[] = {"X-Frame-Id", "X-Frame-Width", "X-Frame-Height",
                              "X-Frame-Bytes"};
  http.collectHeaders(headerKeys, 4);
  addAuthorization(http);
  const int status = advance ? http.sendRequest("POST") : http.GET();
  if (status != HTTP_CODE_OK) {
    result.detail = "frame HTTP " + String(status);
    http.end();
    return result;
  }

  result.frameId = http.header("X-Frame-Id");
  const long headerWidth = http.header("X-Frame-Width").toInt();
  const long headerHeight = http.header("X-Frame-Height").toInt();
  const long headerBytes = http.header("X-Frame-Bytes").toInt();
  const int contentLength = http.getSize();
  if (result.frameId.isEmpty() || headerWidth != config.width ||
      headerHeight != config.height || headerBytes != config.rawSize ||
      contentLength != static_cast<int>(config.rawSize)) {
    result.detail = "frame headers do not match config";
    http.end();
    return result;
  }

  auto* stream = http.getStreamPtr();
  if (!stream) {
    result.detail = "no frame stream";
    http.end();
    return result;
  }
  stream->setTimeout(kHttpTimeoutMs);
  std::uint8_t buffer[1024];
  std::size_t received = 0;
  std::size_t pixel = 0;
  std::uint32_t lastDataAt = millis();
  while (received < config.rawSize) {
    const int available = stream->available();
    if (available <= 0) {
      if (!http.connected() || millis() - lastDataAt >= kHttpTimeoutMs) {
        break;
      }
      delay(1);
      continue;
    }
    std::size_t wanted = sizeof(buffer);
    if (static_cast<std::size_t>(available) < wanted) {
      wanted = static_cast<std::size_t>(available);
    }
    if (config.rawSize - received < wanted) {
      wanted = config.rawSize - received;
    }
    const std::size_t count = stream->readBytes(buffer, wanted);
    if (count == 0) {
      break;
    }
    for (std::size_t offset = 0; offset < count; ++offset) {
      const std::uint8_t packed = buffer[offset];
      if (!photo_frame::validPackedByte(packed)) {
        result.detail = "invalid palette index in RAW frame";
        http.end();
        return result;
      }
      const std::uint8_t first = photo_frame::highPixel(packed);
      const std::uint8_t second = photo_frame::lowPixel(packed);
      epaper.drawPixel(pixel % config.width, pixel / config.width,
                       paletteColour(first));
      ++pixel;
      epaper.drawPixel(pixel % config.width, pixel / config.width,
                       paletteColour(second));
      ++pixel;
    }
    received += count;
    lastDataAt = millis();
  }
  http.end();

  if (received != config.rawSize ||
      pixel != static_cast<std::size_t>(config.width) * config.height) {
    result.detail = "incomplete RAW frame";
    return result;
  }

  if (showLowBatteryBadge) {
    photo_frame::drawLowBatteryBadge(epaper, config.width, config.height,
                                     TFT_BLACK, TFT_WHITE);
  }

  Serial.printf("Validated %u bytes; refreshing display\n",
                static_cast<unsigned>(received));
  const auto refresh = epaper.refresh();
  if (!refresh) {
    result.detail = "display refresh failed: " + String(refresh.message);
    return result;
  }
  epaper.end();
  Serial.println("Photo refresh complete.");
  result.ok = true;
  return result;
}

std::uint16_t readBatteryVoltage() {
  if (!gSettings.batteryTelemetry && !gSettings.lowBatteryBadgeMv) return 0;
  // EE04 v1.2: GPIO6 powers the divider; GPIO1 reads its midpoint.
  // This is BAT rail voltage, not a battery-presence or charge-state check.
  constexpr std::uint8_t kBatteryAdc = 1;
  constexpr std::uint8_t kBatteryAdcEnable = 6;
  pinMode(kBatteryAdcEnable, OUTPUT);
  digitalWrite(kBatteryAdcEnable, LOW);
  pinMode(kBatteryAdc, INPUT);
  analogSetPinAttenuation(kBatteryAdc, ADC_11db);
  digitalWrite(kBatteryAdcEnable, HIGH);
  delay(10);
  (void)analogReadMilliVolts(kBatteryAdc);
  std::array<std::uint32_t, photo_frame::kBatterySampleCount> samples{};
  for (auto& sample : samples) {
    sample = analogReadMilliVolts(kBatteryAdc);
    delay(2);
  }
  digitalWrite(kBatteryAdcEnable, LOW);
  return photo_frame::batteryMillivolts(samples);
}

bool reportStatus(const char* status, const String& frameId, const String& detail,
                  std::uint32_t cycleMs, std::uint16_t batteryMv = 0) {
  HTTPClient http;
  http.setConnectTimeout(kHttpTimeoutMs);
  http.setTimeout(kHttpTimeoutMs);
  if (!http.begin(baseUrl() + "/api/device/report")) {
    return false;
  }
  addAuthorization(http);
  http.addHeader("Content-Type", "application/json");
  JsonDocument document;
  document["device_id"] = deviceId();
  document["firmware_version"] = forma::kOtaPublicKey[0]
      ? String(kFirmwareVersion) + "+ota." + String(forma::kOtaVersion)
      : String(kFirmwareVersion);
  document["status"] = status;
  if (!frameId.isEmpty()) {
    document["frame_id"] = frameId;
  }
  if (batteryMv != 0) {
    document["battery_mv"] = batteryMv;
  }
  document["wifi_rssi"] = WiFi.RSSI();
  document["cycle_ms"] = cycleMs;
  if (!detail.isEmpty()) {
    document["detail"] = detail.substring(0, 256);
  }
  String body;
  serializeJson(document, body);
  const int response = http.POST(body);
  http.end();
  return response == HTTP_CODE_OK;
}

bool nextButtonReleasedForSleep() {
  // Do not arm a low-level wake source against a held or stuck switch.
  // Require a stable release, but keep the wait bounded and retain timer wake.
  constexpr std::uint32_t kMaxReleaseWaitMs = 350;
  const std::uint32_t started = millis();
  std::uint32_t lastLow = started;
  while (millis() - started < kMaxReleaseWaitMs) {
    const std::uint32_t now = millis();
    if (digitalRead(kNextButtonPin) == LOW) {
      lastLow = now;
    } else if (now - lastLow >= photo_frame::kButtonDebounceMs) {
      return true;
    }
    delay(5);
  }
  return false;
}

void sleepFor(std::uint32_t seconds) {
  if (seconds < kMinimumSleepSeconds) {
    seconds = kMinimumSleepSeconds;
  }
  if (seconds > kMaximumSleepSeconds) {
    seconds = kMaximumSleepSeconds;
  }
  if (gSettings.deepSleep) {
    Serial.printf("Sleep for %u seconds\n", seconds);
    WiFi.disconnect(true);
    WiFi.mode(WIFI_OFF);
    esp_sleep_enable_timer_wakeup(static_cast<std::uint64_t>(seconds) * 1000000ULL);
    if (gSettings.nextButton) {
      if (!nextButtonReleasedForSleep()) {
        Serial.println("KEY1 held; timer-only sleep this cycle");
      } else if (esp_sleep_enable_ext1_wakeup_io(kNextButtonMask, ESP_EXT1_WAKEUP_ANY_LOW) != ESP_OK) {
        Serial.println("KEY1 wake unavailable; timer-only sleep this cycle");
      }
    }
    Serial.flush();
    esp_deep_sleep_start();
  }
  if (gSettings.nextButton)
    Serial.println("USB bench mode; press KEY1 for the next photo");
  else
    Serial.println("Deep sleep disabled for bench test; reset to run again");
}

void failCycle(const String& detail, std::uint32_t started) {
  Serial.println("ERROR: " + detail);
  if (WiFi.status() == WL_CONNECTED) {
    reportStatus("error", "", detail, millis() - started);
  }
  forma::rollbackOtaIfPending();
  sleepFor(kErrorRetrySeconds);
}

photo_frame::FrameTrigger wakeTrigger() {
  using photo_frame::FrameTrigger;
  const auto cause = esp_sleep_get_wakeup_cause();
  if (gSettings.nextButton && cause == ESP_SLEEP_WAKEUP_EXT1 &&
      (esp_sleep_get_ext1_wakeup_status() & kNextButtonMask) != 0) {
    return FrameTrigger::nextButton;
  }
  return cause == ESP_SLEEP_WAKEUP_TIMER ? FrameTrigger::timer : FrameTrigger::reset;
}

void runCycle(photo_frame::FrameTrigger trigger) {
  const std::uint32_t started = millis();
  if (trigger == photo_frame::FrameTrigger::nextButton) {
    Serial.println("KEY1: requesting next photo");
  }
  const auto batteryMv = readBatteryVoltage();
  if (batteryMv != 0) {
    Serial.printf("BAT input: %u mV\n", static_cast<unsigned>(batteryMv));
  } else if (gSettings.batteryTelemetry || gSettings.lowBatteryBadgeMv) {
    Serial.println("BAT input: no usable voltage reading");
  }

  if (!connectWifi()) {
    failCycle("Wi-Fi unavailable", started);
    return;
  }

  if (gOtaMaintenance) {
    gOtaMaintenance = false;  // at most one attempt per deliberate cold boot
    forma::installOtaInMaintenance(baseUrl(), gSettings.apiToken);
  }
  const bool trial = forma::otaPendingBoot();
  DeviceConfig config;
  String detail;
  if (!fetchConfig(config, detail)) {
    failCycle(detail, started);
    return;
  }
  setLocalClock(config.serverTime);
  reportStatus("awake", "", "", millis() - started,
               gSettings.batteryTelemetry ? batteryMv : 0);

  std::uint32_t sleepSeconds = config.frameIntervalSeconds;
  if (!trial && isNightNow(config, sleepSeconds)) {
    reportStatus("sleeping", "", "night window", millis() - started);
    sleepFor(sleepSeconds);
    return;
  }

  if (!configureDisplay(config.width, config.height)) {
    failCycle("display initialization failed", started);
    return;
  }

  const bool advance = !trial && photo_frame::shouldAdvance(trigger, gHasDisplayedFrame);
  const bool showLowBatteryBadge = photo_frame::shouldShowLowBatteryBadge(
      batteryMv, gSettings.lowBatteryBadgeMv);
  const FrameResult frame = downloadFrame(config, advance, showLowBatteryBadge);
  if (!frame.ok) {
    epaper.end();
    failCycle(frame.detail, started);
    return;
  }
  gHasDisplayedFrame = true;
  if (!forma::confirmOtaBoot()) {
    failCycle("could not confirm OTA trial", started);
    return;
  }
  reportStatus("displayed", frame.frameId, "", millis() - started);
  if (gSettings.deepSleep)
    reportStatus("sleeping", frame.frameId, "timer", millis() - started);
  sleepFor(config.frameIntervalSeconds);
}

}  // namespace

void setup() {
  Serial.begin(115200);
  delay(1500);
  Serial.printf("ePaper Photo Frame %s firmware %s\n", PHOTO_FRAME_HARDWARE_NAME,
                kFirmwareVersion);
  forma::printOtaBuild();
  if (!forma::loadSettings(gSettings)) {
    Serial.println("Forma not provisioned; USB-load local setup credentials.");
    forma::rollbackOtaIfPending();
    // Never touch the device configuration or panel if provisioning is absent.
    return;
  }
  const auto trigger = wakeTrigger();
  // Restore digital reads after GPIO2 was routed to the RTC wake controller.
  rtc_gpio_deinit(kNextButtonPin);
  pinMode(kNextButtonPin, INPUT_PULLUP);
  const auto reset = esp_reset_reason();
  if ((reset == ESP_RST_POWERON || reset == ESP_RST_EXT) &&
      esp_sleep_get_wakeup_cause() == ESP_SLEEP_WAKEUP_UNDEFINED &&
      !forma::otaPendingBoot() && digitalRead(kNextButtonPin) == LOW) {
    const auto started = millis();
    while (digitalRead(kNextButtonPin) == LOW && millis() - started < 650)
      delay(5);
    gOtaMaintenance = digitalRead(kNextButtonPin) == LOW;
    if (gOtaMaintenance) Serial.println("OTA maintenance: keep USB power connected.");
  }
  runCycle(trigger);
  if (gSettings.nextButton && !gSettings.deepSleep)
    gNextButton.prime(digitalRead(kNextButtonPin) == LOW, millis());
}

void loop() {
  if (gSettings.valid() && gSettings.nextButton && !gSettings.deepSleep) {
    if (gNextButton.update(digitalRead(kNextButtonPin) == LOW, millis())) {
      runCycle(photo_frame::FrameTrigger::nextButton);
      // Ignore a press held through a refresh; do not queue events while busy.
      gNextButton.prime(digitalRead(kNextButtonPin) == LOW, millis());
    }
    delay(10);
  } else {
    delay(1000);
  }
}
