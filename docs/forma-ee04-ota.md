# Forma 7.3: WLAN-Firmwareupdate (Pilot)

**Nur EE04 / XIAO ESP32-S3 Plus / 7.3″ Spectra 6.** Nicht auf dem 13.3″ EE02
oder dem Standalone-Sketch ausprobieren. Dieser Pilot setzt eine einzige
Wartungsrunde per USB voraus. Danach lädt der Rahmen die App-Firmware über
das lokale Netzwerk vom Forma Dashboard; der Rahmen öffnet keinen Update-Port.
Die Fotos, Warteschlange und Alben bleiben im Add-on.

## Voraussetzungen und erste USB-Installation

1. Sichere lokal deinen bisherigen Sketch und `secrets.h`. Notiere die
   Arduino-Einstellungen und stelle sicher, dass der Rahmen mit der
   bisherigen USB-Firmware zuverlässig ein Foto anzeigt.
2. Benutze Arduino-ESP32 **3.3.11**, **XIAO ESP32-S3 Plus**, **OPI PSRAM**,
   und **USB CDC On Boot**. Wähle das Layout **16M Flash (2MB APP/12.5MB FATFS)**.
   Das [Standardlayout für das Board](https://github.com/espressif/arduino-esp32/blob/3.3.11/tools/partitions/ffat.csv)
   enthält zwei 2-MiB-App-Slots. Der USB-Upload installiert die passende
   Partitionstabelle und den Bootloader; die Option zum Löschen des ganzen
   Flashs bleibt ausgeschaltet.
3. Erzeuge **lokal, ausserhalb des Repositorys** einen privaten P-256-Schlüssel.
   Lege den Ordner so ab, dass nur du Zugriff hast, und sichere ihn. Ein
   verlorener Schlüssel bedeutet erneutes Provisionieren per USB. Für einen
   Labortest einen separaten, wegwerfbaren Schlüssel verwenden.
   ```sh
   mkdir -m 700 -p "$HOME/forma-ota-keys"
   (umask 077; set -C; openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:prime256v1 > "$HOME/forma-ota-keys/signing.pem")
   ```
4. Erzeuge den lokalen Build-Header. `--version` ist eine fortlaufende
   Update-Nummer, keine Anzeigeversion. Starter ist hier 1.
   ```sh
   python scripts/forma-ota-sign.py header --key "$HOME/forma-ota-keys/signing.pem" --version 1 --header firmware/ee04_photo_frame/ota.local.h
   python scripts/forma-ota-sign.py public-key --key "$HOME/forma-ota-keys/signing.pem"
   ```
   Füge nur die Ausgabe des zweiten Befehls als `ota_public_key` in die
   Konfiguration des 7.3″-Add-ons ein. Das ist der öffentliche Prüfschlüssel,
   **nicht** der private Schlüssel. Die Wartungsfunktion ist ohne Prüfschlüssel
   deaktiviert.
5. Baue mit deiner lokalen `secrets.h` und lade diesen **USB-Bootstrap**
   per Arduino hoch. Er überträgt die Einstellungen in nichtflüchtigen
   Gerätespeicher (NVS). Übernimm deine bisherigen Einstellungen für Deep Sleep,
   KEY1 und Akku. Prüfe auf USB-Strom einen vollständigen Fotoabruf.
   **Diesen Build nicht in Git, ein Dashboard, ein Release oder einen
   Dateianhang hochladen.** Er enthält deine lokalen Zugangsdaten.

Die Befehle sind für eine Shell mit Python und OpenSSL, z. B. Git Bash unter
Windows. Der USB-Upload und Export funktionieren über die Arduino IDE.

## Ein signiertes Update vorbereiten und installieren

1. Baue in einer **zweiten, sauberen Kopie** des Sketchnamens
   `ee04_photo_frame` (bzw. des Repos), **ohne `secrets.h`**.
   Erzeuge zuerst `ota.local.h` mit demselben Schlüssel und der nächsten
   Versionsnummer, z. B. 2. Nach NVS-Provisionierung braucht diese Firmware
   keine Kopie deiner WLAN-Daten. Der Signierer lehnt Bootstrap-Builds ohne
   Release-Kennung, Builds mit abweichendem Prüfschlüssel und falsche
   Board-/Versionskennungen ab.
2. Wähle in Arduino **Sketch → Kompilierte Binärdatei exportieren**. Verwende
   die App-Datei `ee04_photo_frame.ino.bin`, nicht `*.merged.bin`,
   `*.bootloader.bin` oder die Partitionstabelle.
   ```sh
   python scripts/forma-ota-sign.py sign --key "$HOME/forma-ota-keys/signing.pem" --version 2 --image /pfad/ee04_photo_frame.ino.bin --manifest forma-ee04-v2.json
   ```
3. Öffne **Forma über die Home-Assistant-Seitenleiste** und stelle im
   Einstellungsbereich für Firmware-Updates die **Manifest-JSON und App-BIN**
   bereit. Der geschützte Geräte-Endpunkt stellt ausschliesslich das aktuell
   bereitgestellte, signierte Paket bereit. Kein Port-Forwarding einrichten.
4. **USB-Strom anschliessen. KEY1 halten, RESET kurz drücken und KEY1 halten,
   bis im seriellen Monitor der OTA-Wartungsmodus gemeldet wird.** Normale
   Aufwachvorgänge für Fotos installieren im Pilot nichts. Lass USB bei
   Download, Neustart und Funktionsprüfung angeschlossen.
5. Prüfe nach dem Neustart die serielle Ausgabe für Version und Bestätigung
   sowie einen erfolgreichen Fotoabruf. Unter **Diagnose** trägt die
   gemeldete Firmware danach den Suffix `+ota.2`. Dann kannst du das Paket im
   Dashboard entfernen. Das entfernt es vom Server, setzt aber **keine**
   bereits installierte Firmware zurück.

## Abnahme am echten Rahmen

- [ ] Vom bisherigen Build per USB migrieren. Bild, Geräteverbindung,
  WLAN-Einstellungen und KEY1 funktionieren weiter.
- [ ] Falsche Signatur, anderer Schlüssel, falsches Panel, manipuliertes
  Byte, falsche Grösse und ältere/gleiche Version: kein Wechsel des Boot-Slots.
- [ ] Bei einem **gutartigen Testpaket** während des Downloads die Verbindung
  unterbrechen. Neustart zeigt die bisherige Version, erneut bereitstellen
  ist möglich. Nicht während eines Erst-Flashs die Stromversorgung trennen.
- [ ] Ein absichtlich nicht bestätigter, gültig signierter **Labortest**
  (nicht für Veröffentlichung) muss beim nächsten Neustart über den
  Rollback-fähigen Bootloader zur vorherigen Version zurückkehren. Vor dem
  echten Test die USB-Wiederherstellung vorbereiten. Ein abgelehntes Paket
  nach dem Test im Dashboard entfernen.
- [ ] Erfolgreiches signiertes OTA: Neustart, Fotoabruf, altes WLAN/Token,
  normale Deep-Sleep-Rotation und KEY1. Normales Aufwachen ohne Wartung
  darf ein bereitgestelltes Paket nicht installieren.
- [ ] Geräte-Listener lehnt Update-Verwaltung ab; ohne Gerätetoken keine
  Binärdatei. Begleit-App für 13.3 nicht aktualisierbar über diesen Pilot.

Im Notfall zuerst das bereitgestellte Paket im Dashboard entfernen, dann
bekannte funktionierende USB-Firmware mit den bisherigen Einstellungen
erneut flashen. Flash nicht unnötig komplett löschen; dabei gehen NVS-Daten
verloren. Der Pilot ist für das vertrauenswürdige Heimnetz. Die Signatur
schützt die Firmware vor Veränderungen; die existierende HTTP-Geräte-API
verschlüsselt weder das Token noch den Netzwerkverkehr. Der Prüfschlüssel in
der Firmware ist kein Ersatz für Secure Boot, Flash-Verschlüsselung und einen
definierten Freigabeprozess für ein späteres Serienprodukt.
