#pragma once

// Copy this file to secrets.h and fill in your local values. secrets.h is
// ignored by Git. Use the Home Assistant host's LAN address, not the Ingress
// URL shown inside the Home Assistant browser UI.
#define WIFI_SSID "YOUR_2_4_GHZ_WIFI"
#define WIFI_PASSWORD "YOUR_WIFI_PASSWORD"
#define HOME_ASSISTANT_URL "http://192.168.1.10:8080"
#define DEVICE_API_TOKEN "YOUR_DEVICE_API_TOKEN"

// Keep this false for the first USB/Serial test. Set it to true only after a
// complete frame was successfully displayed; deep sleep disconnects USB.
#define ENABLE_DEEP_SLEEP false

// Enable only when a suitable battery has been fitted to the EE04.
// Read-only telemetry; does not change the charger or identify the power source.
#define ENABLE_BATTERY_TELEMETRY false

// 0 leaves the on-screen charge warning off. After measuring a fitted pack,
// set a validated BAT threshold in millivolts. Separate from server telemetry.
#define LOW_BATTERY_BADGE_MV 0

// KEY1 requests the next photo in both bench and deep-sleep mode.
#define ENABLE_NEXT_BUTTON true

// Zurich/central-European time including daylight-saving transitions.
#define TIME_ZONE_RULE "CET-1CEST,M3.5.0,M10.5.0/3"

// USB provisioning only. Existing settings are retained unless this is true.
// Never ship or sign this credential-bearing bootstrap build as an OTA image.
#define FORMA_REPROVISION false
