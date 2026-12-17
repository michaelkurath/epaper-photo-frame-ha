#pragma once

// Copy to ota.local.h for a pilot build. This is a PUBLIC key only; never place
// the signing private key or Wi-Fi credentials here. A blank key disables OTA.
// The private provisioning build stays local; OTA builds omit secrets.h.
#define FORMA_OTA_PUBLIC_KEY_PEM ""
#define FORMA_OTA_VERSION 1
