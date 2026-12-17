from __future__ import annotations

import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
EE02 = ROOT / "firmware" / "ee02_photo_frame"
EE04 = ROOT / "firmware" / "ee04_photo_frame"


class FirmwareSourceTests(unittest.TestCase):
    def test_drivers_target_exact_supported_panel_combinations(self) -> None:
        profiles = (
            (EE02, "510", "EE02", "spectra_13_3_ee02", "1200", "1600"),
        )
        for folder, combo, board, model, width, height in profiles:
            with self.subTest(board=board):
                source = (folder / "driver.h").read_text(encoding="utf-8")
                self.assertIn(f"#define BOARD_SCREEN_COMBO {combo}", source)
                self.assertIn(f"#define USE_XIAO_EPAPER_DISPLAY_BOARD_{board}", source)
                self.assertIn(f'#define PHOTO_FRAME_DISPLAY_MODEL "{model}"', source)
                self.assertIn(f"#define PHOTO_FRAME_PORTRAIT_WIDTH {width}", source)
                self.assertIn(f"#define PHOTO_FRAME_PORTRAIT_HEIGHT {height}", source)

    def test_ee04_uses_explicit_seeed_gfx2_panel_profile(self) -> None:
        driver = (EE04 / "driver.h").read_text(encoding="utf-8")
        source = (EE04 / "ee04_photo_frame.ino").read_text(encoding="utf-8")
        self.assertIn("Seeed_Product::Seeed_ePaper_7INCH3_C", source)
        self.assertIn("epaper.begin(kPanel)", source)
        for declaration in (
            '#define PHOTO_FRAME_DISPLAY_MODEL "spectra_7_3_ee04"',
            "#define PHOTO_FRAME_PORTRAIT_WIDTH 480",
            "#define PHOTO_FRAME_PORTRAIT_HEIGHT 800",
        ):
            self.assertIn(declaration, driver)

    def test_ee04_reads_battery_on_existing_wake_only_if_enabled(self) -> None:
        source = (EE04 / "ee04_photo_frame.ino").read_text(encoding="utf-8")
        defaults = (EE04 / "secrets.example.h").read_text(encoding="utf-8")
        self.assertIn("#define ENABLE_BATTERY_TELEMETRY false", defaults)
        self.assertIn("if (!gSettings.batteryTelemetry && !gSettings.lowBatteryBadgeMv) return 0;", source)
        acquire = source.index("const auto batteryMv = readBatteryVoltage();")
        wifi = source.index("if (!connectWifi())")
        self.assertLess(acquire, wifi)
        self.assertIn('gSettings.batteryTelemetry ? batteryMv : 0', source)
        self.assertNotIn('"battery_percent"', source)

    def test_ee04_routes_key1_wake_and_usb_press_through_the_same_cycle(self) -> None:
        source = (EE04 / "ee04_photo_frame.ino").read_text(encoding="utf-8")
        self.assertIn("kNextButtonPin = GPIO_NUM_2", source)
        self.assertIn("esp_sleep_get_ext1_wakeup_status() & kNextButtonMask", source)
        self.assertIn("esp_sleep_enable_timer_wakeup", source)
        self.assertIn("else if (esp_sleep_enable_ext1_wakeup_io", source)
        self.assertIn("gNextButton.update", source)
        self.assertIn("runCycle(photo_frame::FrameTrigger::nextButton)", source)
        self.assertIn("photo_frame::shouldAdvance(trigger, gHasDisplayedFrame)", source)
        self.assertLess(source.index("if (!trial && isNightNow(config, sleepSeconds))"),
                        source.index("const FrameResult frame = downloadFrame(config, advance,"))

    def test_ee04_badge_defaults_off_and_shares_normal_refresh(self) -> None:
        source = (EE04 / "ee04_photo_frame.ino").read_text(encoding="utf-8")
        defaults = (EE04 / "secrets.example.h").read_text(encoding="utf-8")
        for file in ((EE04 / "local_config.h").read_text(encoding="utf-8"), defaults):
            self.assertIn("#define LOW_BATTERY_BADGE_MV 0", file)
        self.assertIn("if (!gSettings.batteryTelemetry && !gSettings.lowBatteryBadgeMv) return 0;", source)
        self.assertIn("batteryMv, gSettings.lowBatteryBadgeMv", source)
        size_check = source.index("received != config.rawSize")
        badge = source.index("photo_frame::drawLowBatteryBadge(")
        refresh = source.index("epaper.refresh()")
        self.assertLess(size_check, badge)
        self.assertLess(badge, refresh)
        self.assertEqual(source.count("epaper.refresh()"), 1)

    def test_all_device_api_routes_are_present(self) -> None:
        for folder in (EE02, EE04):
            source = (folder / f"{folder.name}.ino").read_text(encoding="utf-8")
            for route in (
                "/api/device/config",
                "/api/device/current.raw",
                "/api/device/next.raw",
                "/api/device/report",
            ):
                self.assertIn(route, source)

    def test_display_refresh_happens_only_after_complete_frame_check(self) -> None:
        for folder in (EE02, EE04):
            source = (folder / f"{folder.name}.ino").read_text(encoding="utf-8")
            size_check = source.index("received != config.rawSize")
            refresh = "epaper.refresh()" if folder == EE04 else "epaper.update()"
            update = source.index(refresh)
            self.assertLess(size_check, update)

    def test_palette_order_matches_server_protocol(self) -> None:
        source = (EE02 / "ee02_photo_frame.ino").read_text(encoding="utf-8")
        expected = "TFT_WHITE, TFT_BLACK, TFT_RED, TFT_YELLOW, TFT_BLUE, TFT_GREEN"
        self.assertIn(expected, source)

    def test_firmware_rejects_a_server_profile_for_the_other_panel(self) -> None:
        source = (EE04 / "ee04_photo_frame.ino").read_text(encoding="utf-8")
        self.assertIn('document["display_model"]', source)
        self.assertIn("config.displayModel != PHOTO_FRAME_DISPLAY_MODEL", source)
        self.assertIn("PHOTO_FRAME_PORTRAIT_WIDTH", source)

    def test_controller_core_headers_stay_in_sync(self) -> None:
        self.assertEqual(
            (EE02 / "firmware_core.h").read_bytes(),
            (EE04 / "firmware_core.h").read_bytes(),
        )

    def test_real_secrets_file_is_ignored(self) -> None:
        ignores = (ROOT / ".gitignore").read_text(encoding="utf-8")
        for folder in (EE02, EE04):
            relative = f"firmware/{folder.name}/secrets.h"
            self.assertIn(relative, ignores.splitlines())
            self.assertFalse((folder / "secrets.h").exists())


if __name__ == "__main__":
    unittest.main()
