#pragma once

#include <Arduino.h>
#include <ArduinoJson.h>
#include <Preferences.h>

#if __has_include("secrets.h")
#include "secrets.h"
#define FORMA_HAS_USB_PROVISIONING 1
#endif

#ifndef ENABLE_DEEP_SLEEP
#define ENABLE_DEEP_SLEEP false
#endif
#ifndef ENABLE_BATTERY_TELEMETRY
#define ENABLE_BATTERY_TELEMETRY false
#endif
#ifndef LOW_BATTERY_BADGE_MV
#define LOW_BATTERY_BADGE_MV 0
#endif
#ifndef ENABLE_NEXT_BUTTON
#define ENABLE_NEXT_BUTTON true
#endif
#ifndef TIME_ZONE_RULE
#define TIME_ZONE_RULE "CET-1CEST,M3.5.0,M10.5.0/3"
#endif
#ifndef FORMA_REPROVISION
#define FORMA_REPROVISION false
#endif

namespace forma {

struct Settings {
  String ssid;
  String password;
  String baseUrl;
  String apiToken;
  String timezone;
  bool deepSleep = false;
  bool batteryTelemetry = false;
  int lowBatteryBadgeMv = 0;
  bool nextButton = true;

  bool valid() const {
    return ssid.length() && ssid.length() <= 32 && password.length() <= 63 &&
           (baseUrl.startsWith("http://") || baseUrl.startsWith("https://")) &&
           baseUrl.length() <= 250 && apiToken.length() && apiToken.length() <= 128 &&
           timezone.length() && timezone.length() <= 128 &&
           (lowBatteryBadgeMv == 0 ||
            (lowBatteryBadgeMv >= 2500 && lowBatteryBadgeMv <= 4350));
  }
};

inline bool loadSettings(Settings& settings) {
  constexpr char ns[] = "forma";
  constexpr char key[] = "settings";
  Preferences nvs;
  if (!nvs.begin(ns, false)) return false;
  String value = nvs.getString(key, "");
#if FORMA_HAS_USB_PROVISIONING
  if (value.isEmpty() || FORMA_REPROVISION) {
    const Settings initial{WIFI_SSID, WIFI_PASSWORD, HOME_ASSISTANT_URL,
                           DEVICE_API_TOKEN, TIME_ZONE_RULE, ENABLE_DEEP_SLEEP,
                           ENABLE_BATTERY_TELEMETRY, LOW_BATTERY_BADGE_MV,
                           ENABLE_NEXT_BUTTON};
    if (!initial.valid()) return false;
    JsonDocument document;
    document["ssid"] = initial.ssid;
    document["password"] = initial.password;
    document["url"] = initial.baseUrl;
    document["token"] = initial.apiToken;
    document["timezone"] = initial.timezone;
    document["sleep"] = initial.deepSleep;
    document["battery"] = initial.batteryTelemetry;
    document["badge"] = initial.lowBatteryBadgeMv;
    document["button"] = initial.nextButton;
    value = "";
    serializeJson(document, value);
    if (nvs.putString(key, value) != value.length()) return false;
  }
#endif
  nvs.end();
  if (value.isEmpty() || value.length() > 1200) return false;
  JsonDocument decoded;
  if (deserializeJson(decoded, value)) return false;
  settings.ssid = decoded["ssid"] | "";
  settings.password = decoded["password"] | "";
  settings.baseUrl = decoded["url"] | "";
  settings.apiToken = decoded["token"] | "";
  settings.timezone = decoded["timezone"] | "";
  settings.deepSleep = decoded["sleep"] | false;
  settings.batteryTelemetry = decoded["battery"] | false;
  settings.lowBatteryBadgeMv = decoded["badge"] | -1;
  settings.nextButton = decoded["button"] | true;
  return settings.valid();
}

}  // namespace forma
