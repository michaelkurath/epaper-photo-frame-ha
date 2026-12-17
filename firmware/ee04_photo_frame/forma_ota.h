#pragma once

#include <Arduino.h>
#include <ArduinoJson.h>
#include <algorithm>
#include <HTTPClient.h>
#include <esp_ota_ops.h>
#include <mbedtls/base64.h>
#include <mbedtls/pk.h>
#include <mbedtls/sha256.h>
#include <sdkconfig.h>

#include "ota_format.h"

#if __has_include("ota.local.h")
#include "ota.local.h"
#endif
#ifndef FORMA_OTA_PUBLIC_KEY_PEM
#define FORMA_OTA_PUBLIC_KEY_PEM ""
#endif
#ifndef FORMA_OTA_VERSION
#define FORMA_OTA_VERSION 1
#endif
#define FORMA_OTA_STRING_IMPL(x) #x
#define FORMA_OTA_STRING(x) FORMA_OTA_STRING_IMPL(x)

namespace forma {

constexpr std::uint32_t kOtaVersion = FORMA_OTA_VERSION;
static_assert(kOtaVersion >= 1 && kOtaVersion <= INT32_MAX,
              "Use a positive decimal signed 32-bit release version");
constexpr char kOtaPublicKey[] = FORMA_OTA_PUBLIC_KEY_PEM;
#ifndef FORMA_HAS_USB_PROVISIONING
__attribute__((used)) static const char kOtaReleaseMarker[] =
    "FORMA-OTA-RELEASE-NO-SECRETS";
#endif
__attribute__((used)) static const char kOtaBuildMarker[] =
    "FORMA-OTA-1:" PHOTO_FRAME_DISPLAY_MODEL ":" FORMA_OTA_STRING(FORMA_OTA_VERSION) ":";

inline void printOtaBuild() {
  Serial.println(kOtaBuildMarker);
#ifndef FORMA_HAS_USB_PROVISIONING
  Serial.println(kOtaReleaseMarker);
#endif
}

constexpr std::uint32_t kOtaIdleTimeoutMs = 8000;
constexpr std::uint32_t kOtaMaxTransferMs = 120000;
constexpr std::size_t kOtaManifestLimit = 768;

inline bool otaPendingBoot() {
  esp_ota_img_states_t state;
  return esp_ota_get_state_partition(esp_ota_get_running_partition(), &state) == ESP_OK &&
         state == ESP_OTA_IMG_PENDING_VERIFY;
}

inline void rollbackOtaIfPending() {
  if (!otaPendingBoot()) return;
  Serial.println("OTA trial failed; rolling back.");
  Serial.flush();
  const auto result = esp_ota_mark_app_invalid_rollback_and_reboot();
  Serial.printf("OTA rollback call failed: %s; restarting into bootloader.\n",
                esp_err_to_name(result));
  Serial.flush();
  ESP.restart();  // Bootloader aborts an unconfirmed trial on the next boot.
}

inline bool confirmOtaBoot() {
  if (!otaPendingBoot()) return true;
  const auto result = esp_ota_mark_app_valid_cancel_rollback();
  if (result != ESP_OK) {
    rollbackOtaIfPending();
    return false;
  }
  Serial.println("OTA trial photo refreshed; firmware verified.");
  return true;
}

struct OtaManifest {
  std::uint32_t version = 0;
  std::uint32_t size = 0;
  char digest[65]{};
  std::uint8_t signature[80]{};
  std::size_t signatureSize = 0;
};

inline bool verifyOtaManifest(const char* json, std::size_t length,
                              std::size_t capacity, OtaManifest& manifest) {
  JsonDocument document;
  if (deserializeJson(document, json, length, DeserializationOption::NestingLimit(2))
      || !document.is<JsonObject>() || document.size() != 5 ||
      strcmp(document["profile"] | "", PHOTO_FRAME_DISPLAY_MODEL) != 0 ||
      !document["version"].is<std::uint32_t>() ||
      !document["size"].is<std::uint32_t>()) return false;
  manifest.version = document["version"].as<std::uint32_t>();
  manifest.size = document["size"].as<std::uint32_t>();
  const char* digest = document["sha256"] | "";
  const char* signature = document["signature"] | "";
  if (manifest.version <= kOtaVersion || manifest.version > INT32_MAX ||
      manifest.size == 0 || manifest.size > capacity || !validDigest(digest)) return false;
  memcpy(manifest.digest, digest, 65);
  const std::size_t signatureLength = strlen(signature);
  if (signatureLength < 8 || signatureLength > 108 ||
      mbedtls_base64_decode(manifest.signature, sizeof(manifest.signature),
                           &manifest.signatureSize,
                           reinterpret_cast<const unsigned char*>(signature),
                           signatureLength) != 0 || !manifest.signatureSize) return false;

  char message[160]{};
  const int count = snprintf(message, sizeof(message),
      "FORMA-OTA-1\n%s\n%lu\n%lu\n%s\n", PHOTO_FRAME_DISPLAY_MODEL,
      static_cast<unsigned long>(manifest.version),
      static_cast<unsigned long>(manifest.size), manifest.digest);
  if (count <= 0 || static_cast<std::size_t>(count) >= sizeof(message)) return false;
  unsigned char hash[32]{};
  if (mbedtls_sha256(reinterpret_cast<const unsigned char*>(message), count, hash, 0))
    return false;

  mbedtls_pk_context key;
  mbedtls_pk_init(&key);
  bool result = false;
  if (mbedtls_pk_parse_public_key(&key,
      reinterpret_cast<const unsigned char*>(kOtaPublicKey), sizeof(kOtaPublicKey)) == 0 &&
      mbedtls_pk_can_do(&key, MBEDTLS_PK_ECDSA) && mbedtls_pk_get_bitlen(&key) == 256) {
    result = mbedtls_pk_verify(&key, MBEDTLS_MD_SHA256, hash, sizeof(hash),
                               manifest.signature, manifest.signatureSize) == 0;
  }
  mbedtls_pk_free(&key);
  return result;
}

inline bool openOtaRequest(HTTPClient& http, const String& url, const String& token) {
  http.setFollowRedirects(HTTPC_DISABLE_FOLLOW_REDIRECTS);
  http.setConnectTimeout(kOtaIdleTimeoutMs);
  http.setTimeout(kOtaIdleTimeoutMs);
  http.useHTTP10(true);
  if (!http.begin(url)) return false;
  http.addHeader("Authorization", String("Bearer ") + token);
  return true;
}

// Read only immediately available bytes; bound both idle waits and total time.
template<typename Consumer>
inline bool receiveExact(HTTPClient& http, std::size_t length, Consumer consume) {
  auto* client = http.getStreamPtr();
  if (!client) return false;
  std::uint8_t data[1024];
  std::size_t consumed = 0;
  const auto start = millis();
  auto lastData = start;
  while (consumed < length) {
    if (millis() - start >= kOtaMaxTransferMs ||
        millis() - lastData >= kOtaIdleTimeoutMs) return false;
    const auto ready = client->available();
    if (ready <= 0) {
      if (!http.connected()) return false;
      delay(5);
      continue;
    }
    const auto requested = std::min(std::min(sizeof(data), length - consumed),
                                    static_cast<std::size_t>(ready));
    const auto actual = client->read(data, requested);
    if (actual <= 0 || static_cast<std::size_t>(actual) > requested ||
        !consume(data, static_cast<std::size_t>(actual))) return false;
    consumed += static_cast<std::size_t>(actual);
    lastData = millis();
    delay(1);
  }
  // An HTTP Content-Length is required and limits the body.
  return true;
}

inline bool stageImage(const String& baseUrl, const String& token,
                       const esp_partition_t* target, const OtaManifest& manifest) {
  HTTPClient http;
  if (!openOtaRequest(http, baseUrl + "/api/device/ota/image/" + manifest.digest, token)) return false;
  if (http.GET() != HTTP_CODE_OK || http.getSize() != static_cast<int>(manifest.size))
    return false;

  char expected[96]{};
  snprintf(expected, sizeof(expected), "FORMA-OTA-1:%s:%lu:", PHOTO_FRAME_DISPLAY_MODEL,
           static_cast<unsigned long>(manifest.version));
  ExactMarker buildMarker(expected);
  // The exact plaintext marker must only appear in uploadable, credential-free
  // builds. Match an encoded template so the USB provisioning binary cannot
  // accidentally look distributable to the signing tool.
  ExactMarker releaseMarker("\x66\x6f\x72\x6d\x61\x0d\x6f\x74\x61\x0d\x72\x65\x6c\x65\x61\x73\x65\x0d\x6e\x6f\x0d\x73\x65\x63\x72\x65\x74\x73\x20", 0x20);
  esp_ota_handle_t slot = 0;
  if (esp_ota_begin(target, OTA_WITH_SEQUENTIAL_WRITES, &slot) != ESP_OK) return false;
  mbedtls_sha256_context hash;
  mbedtls_sha256_init(&hash);
  unsigned char digest[32]{};
  const bool received = mbedtls_sha256_starts(&hash, 0) == 0 &&
    receiveExact(http, manifest.size, [&](const std::uint8_t* data, std::size_t count) {
      buildMarker.accept(data, count);
      releaseMarker.accept(data, count);
      return mbedtls_sha256_update(&hash, data, count) == 0 &&
             esp_ota_write(slot, data, count) == ESP_OK;
    }) && mbedtls_sha256_finish(&hash, digest) == 0;
  mbedtls_sha256_free(&hash);
  http.end();
  char actual[65]{};
  for (std::size_t byte = 0; byte < sizeof(digest); ++byte) {
    constexpr char hex[] = "0123456789abcdef";
    actual[2 * byte] = hex[digest[byte] >> 4U];
    actual[2 * byte + 1] = hex[digest[byte] & 0x0FU];
  }
  if (!received || !buildMarker.found() || !releaseMarker.found() ||
      strcmp(actual, manifest.digest) != 0) {
    esp_ota_abort(slot);
    return false;
  }

  if (esp_ota_end(slot) != ESP_OK) return false;
  const auto* current = esp_ota_get_running_partition();
  if (esp_ota_set_boot_partition(target) != ESP_OK) return false;
  esp_ota_img_states_t state;
  if (esp_ota_get_state_partition(target, &state) != ESP_OK ||
      state != ESP_OTA_IMG_NEW || !esp_ota_check_rollback_is_possible()) {
    // Don't boot an update deliberately when trial rollback isn't armed.
    if (esp_ota_set_boot_partition(current) != ESP_OK) {
      Serial.println("OTA boot-slot restore failed; USB recovery required.");
      Serial.flush();
      // A timer wake is a reboot too. Stay in the deliberate USB
      // maintenance session rather than booting a slot of unknown state.
      for (;;) delay(1000);
    }
    return false;
  }
  return true;
}

inline void installOtaInMaintenance(const String& baseUrl, const String& token) {
#if CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE
  if (!kOtaPublicKey[0] || otaPendingBoot()) {
    Serial.println("OTA disabled (no public key or trial still pending).");
    return;
  }
  const auto* current = esp_ota_get_running_partition();
  const auto* target = esp_ota_get_next_update_partition(nullptr);
  const auto* boot = esp_ota_get_boot_partition();
  if (!current || !target || !boot || current->address == target->address ||
      boot->address != current->address ||
      (current->subtype != ESP_PARTITION_SUBTYPE_APP_OTA_0 &&
       current->subtype != ESP_PARTITION_SUBTYPE_APP_OTA_1) ||
      (target->subtype != ESP_PARTITION_SUBTYPE_APP_OTA_0 &&
       target->subtype != ESP_PARTITION_SUBTYPE_APP_OTA_1)) {
    Serial.println("OTA unavailable: expected active and inactive firmware slots.");
    return;
  }
  HTTPClient http;
  if (!openOtaRequest(http, baseUrl + "/api/device/ota/manifest", token)) return;
  const auto status = http.GET();
  const auto length = http.getSize();
  if (status == HTTP_CODE_NO_CONTENT) {
    Serial.println("No OTA update staged.");
    return;
  }
  char json[kOtaManifestLimit];
  std::size_t received = 0;
  if (status != HTTP_CODE_OK || length <= 0 ||
      static_cast<std::size_t>(length) > sizeof(json) ||
      !receiveExact(http, length, [&](const std::uint8_t* data, std::size_t count) {
        memcpy(json + received, data, count);
        received += count;
        return true;
      })) {
    Serial.println("OTA manifest unavailable.");
    return;
  }
  http.end();
  OtaManifest manifest;
  if (!verifyOtaManifest(json, received, target->size, manifest)) {
    Serial.println("OTA manifest rejected (signature, profile, size or version).");
    return;
  }
  if (!stageImage(baseUrl, token, target, manifest)) {
    Serial.println("OTA image rejected or interrupted; current firmware retained.");
    return;
  }
  Serial.printf("OTA firmware %lu staged; restarting for a trial boot.\n",
                static_cast<unsigned long>(manifest.version));
  Serial.flush();
  ESP.restart();
#else
  Serial.println("OTA disabled: bootloader rollback support is required.");
#endif
}

}  // namespace forma
