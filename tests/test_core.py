"""Быстрые проверки ядра без очков и без OpenGL-окна.

Запуск из корня проекта:
    python -m unittest discover -s tests -v
"""

import ctypes
import math
import os
import struct
import sys
import unittest

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "app"))

from rayneo.orientation import MadgwickAHRS, Recenter
from rayneo.protocol import (ACK_IMU, CMD_IMU_ON, MAGIC_IN, MAGIC_OUT,
                             build_frame, parse_frame)
from launcher import (App, BLUR_MODES, FRAME_COLORS, build_add_tile,
                      build_hint_tile, build_hud_clock, build_hud_icon,
                      build_setting_row, build_settings_tile,
                      build_text_tile, build_tile, build_window_tile,
                      hex_to_rgb, load_config)
from multiwindow import (DEFAULT_ANGLES, PANEL_MAX_SCALE, PANEL_MIN_SCALE,
                         SNAP_ANGLES, clamp_angles, clamp_scale, panel_size,
                         ray_panel_uv, sphere_axes, sphere_position)
from wininput import vk_from_scancode
from wincursor import make_cursor_sprite
from wincapture import is_valid_window, list_windows, window_rect


def imu_frame(acc=(0.0, 0.0, 9.81), gyro_dps=(0.0, 0.0, 0.0),
              temp=36.5, mag=(1.0, 2.0, 3.0), tick=1):
    buf = bytearray(64)
    buf[0] = MAGIC_IN
    buf[1] = ACK_IMU
    for offset, value in zip((4, 8, 12), acc):
        struct.pack_into("<f", buf, offset, value)
    for offset, value in zip((16, 20, 24), gyro_dps):
        struct.pack_into("<f", buf, offset, value)
    struct.pack_into("<f", buf, 28, temp)
    for offset, value in zip((32, 36, 52), mag):
        struct.pack_into("<f", buf, offset, value)
    struct.pack_into("<I", buf, 40, tick)
    return bytes(buf)


class ProtocolTests(unittest.TestCase):
    def test_build_frame(self):
        frame = build_frame(CMD_IMU_ON, 1, b"\x01\x02")
        self.assertEqual(len(frame), 64)
        self.assertEqual(frame[0], MAGIC_OUT)
        self.assertEqual(frame[1], CMD_IMU_ON)
        self.assertEqual(frame[2], 1)
        self.assertEqual(frame[3:5], b"\x01\x02")

    def test_payload_truncated_to_52(self):
        frame = build_frame(CMD_IMU_ON, 0, b"\xff" * 80)
        self.assertEqual(frame[3:55], b"\xff" * 52)
        self.assertEqual(frame[55:], b"\x00" * 9)

    def test_parse_frame(self):
        imu = parse_frame(imu_frame(acc=(1.0, 2.0, 3.0), gyro_dps=(90.0, 0.0, 0.0)))
        self.assertIsNotNone(imu)
        self.assertEqual(imu.acc, (1.0, 2.0, 3.0))
        self.assertAlmostEqual(imu.gyro_dps[0], 90.0)
        self.assertAlmostEqual(imu.gyro_rad[0], math.pi / 2, places=5)
        self.assertEqual(imu.mag, (1.0, 2.0, 3.0))
        self.assertEqual(imu.tick, 1)

    def test_parse_rejects_bad_frames(self):
        self.assertIsNone(parse_frame(b""))
        self.assertIsNone(parse_frame(b"\x00" * 64))
        bad = bytearray(imu_frame())
        bad[1] = 0x00
        self.assertIsNone(parse_frame(bytes(bad)))


class OrientationTests(unittest.TestCase):
    def test_stationary_stays_level(self):
        ahrs = MadgwickAHRS(beta=0.06)
        for _ in range(500):
            ahrs.update((0.0, 0.0, 0.0), (0.0, 0.0, 9.81), 0.002)
        np.testing.assert_allclose(ahrs.rotation_matrix(), np.eye(3), atol=1e-3)
        roll, pitch, yaw = ahrs.euler_deg
        self.assertAlmostEqual(roll, 0.0, delta=0.5)
        self.assertAlmostEqual(pitch, 0.0, delta=0.5)

    def test_yaw_integrates(self):
        ahrs = MadgwickAHRS(beta=0.0)
        for _ in range(500):
            ahrs.update((0.0, 0.0, 0.0), (0.0, 0.0, 9.81), 0.002)
        for _ in range(500):
            ahrs.update((0.0, 0.0, math.pi / 2), (0.0, 0.0, 9.81), 0.002)
        self.assertAlmostEqual(ahrs.euler_deg[2], 90.0, delta=2.0)

    def test_rotation_matrix_is_orthonormal(self):
        ahrs = MadgwickAHRS(beta=0.0)
        for _ in range(100):
            ahrs.update((0.5, -0.2, 0.1), (1.0, 2.0, 9.0), 0.01)
        r = ahrs.rotation_matrix()
        np.testing.assert_allclose(r @ r.T, np.eye(3), atol=1e-6)
        self.assertAlmostEqual(float(np.linalg.det(r)), 1.0, places=6)

    def test_recenter(self):
        recenter = Recenter()
        recenter.set_zero(350.0)
        self.assertAlmostEqual(recenter.apply(350.0), 0.0)
        self.assertAlmostEqual(recenter.apply(10.0), 20.0)


class GeometryTests(unittest.TestCase):
    def test_panel_size_keeps_aspect(self):
        width, height = panel_size(16 / 9)
        self.assertAlmostEqual(width / height, 16 / 9, places=6)
        self.assertLessEqual(width, 0.9)

    def test_panel_size_wide_is_capped(self):
        width, height = panel_size(5.0)
        self.assertAlmostEqual(width, 0.9)
        self.assertLess(height, 0.55)


class SphereTests(unittest.TestCase):
    def test_position_forward(self):
        x, y, z = sphere_position(0.0, 0.0)
        self.assertAlmostEqual(x, 0.0)
        self.assertAlmostEqual(y, 0.0)
        self.assertAlmostEqual(z, -2.1)

    def test_position_sides_and_poles(self):
        right = sphere_position(90.0, 0.0)
        self.assertAlmostEqual(right[0], 2.1)
        self.assertAlmostEqual(right[2], 0.0)
        top = sphere_position(0.0, 90.0)
        self.assertAlmostEqual(top[1], 2.1)
        self.assertAlmostEqual(top[2], 0.0)
        back = sphere_position(180.0, 0.0)
        self.assertAlmostEqual(back[2], 2.1)

    def test_position_keeps_radius(self):
        for az, el in ((0.0, 0.0), (45.0, 30.0), (-120.0, -60.0), (90.0, 90.0)):
            x, y, z = sphere_position(az, el)
            self.assertAlmostEqual(math.sqrt(x * x + y * y + z * z), 2.1, places=6)

    def test_axes_are_orthonormal_and_face_center(self):
        for az, el in ((0.0, 0.0), (45.0, 0.0), (-90.0, 30.0), (0.0, 90.0)):
            right, up, normal = sphere_axes(az, el)
            pos = sphere_position(az, el)
            self.assertAlmostEqual(sum(a * b for a, b in zip(right, up)), 0.0, places=6)
            self.assertAlmostEqual(sum(a * b for a, b in zip(right, normal)), 0.0, places=6)
            self.assertAlmostEqual(sum(a * b for a, b in zip(up, normal)), 0.0, places=6)
            self.assertAlmostEqual(math.sqrt(sum(a * a for a in right)), 1.0, places=6)
            self.assertAlmostEqual(math.sqrt(sum(a * a for a in up)), 1.0, places=6)
            # нормаль смотрит в центр сферы
            dot = sum(a * b for a, b in zip(normal, pos))
            self.assertLess(dot, 0.0)
            self.assertAlmostEqual(dot / 2.1, -1.0, places=6)


class RayUvTests(unittest.TestCase):
    F = 2.356
    IDENTITY = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
    AXES = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
    POS = (0.0, 0.0, -2.1)

    def test_center_hit(self):
        uv = ray_panel_uv(0.0, 0.0, self.F, self.F, self.IDENTITY,
                          self.POS, self.AXES, 1.0, 0.6)
        self.assertIsNotNone(uv)
        self.assertAlmostEqual(uv[0], 0.5, places=6)
        self.assertAlmostEqual(uv[1], 0.5, places=6)

    def test_offset_right_and_up(self):
        uv = ray_panel_uv(0.2, 0.2, self.F, self.F, self.IDENTITY,
                          self.POS, self.AXES, 1.0, 0.6)
        self.assertIsNotNone(uv)
        self.assertGreater(uv[0], 0.5)   # мышка правее центра
        self.assertLess(uv[1], 0.5)      # мышка выше центра (v=0 — верх)

    def test_outside_panel(self):
        self.assertIsNone(ray_panel_uv(1.0, 0.0, self.F, self.F, self.IDENTITY,
                                       self.POS, self.AXES, 1.0, 0.6))
        self.assertIsNone(ray_panel_uv(0.0, 0.0, self.F, self.F, self.IDENTITY,
                                       self.POS, self.AXES, 0.0, 0.6))

    def test_rotated_camera_hits_side_panel(self):
        # камера повёрнута на +90° к панели, которая стоит справа на сфере
        cam_to_world = ((0.0, 0.0, -1.0), (0.0, 1.0, 0.0), (1.0, 0.0, 0.0))
        pos = (2.1, 0.0, 0.0)
        axes = ((0.0, 0.0, 1.0), (0.0, 1.0, 0.0), (-1.0, 0.0, 0.0))
        uv = ray_panel_uv(0.0, 0.0, self.F, self.F, cam_to_world,
                          pos, axes, 1.0, 0.6)
        self.assertIsNotNone(uv)
        self.assertAlmostEqual(uv[0], 0.5, places=6)
        self.assertAlmostEqual(uv[1], 0.5, places=6)


class WinInputTests(unittest.TestCase):
    def test_scancode_to_vk(self):
        self.assertEqual(vk_from_scancode(0x1E), 0x41)   # A
        self.assertEqual(vk_from_scancode(0x1C), 0x0D)   # Enter
        self.assertEqual(vk_from_scancode(0x39), 0x20)   # Space


class PlacementTests(unittest.TestCase):
    def test_clamp_scale(self):
        self.assertEqual(clamp_scale(0.0), PANEL_MIN_SCALE)
        self.assertEqual(clamp_scale(99.0), PANEL_MAX_SCALE)
        self.assertAlmostEqual(clamp_scale(1.3), 1.3)
        self.assertAlmostEqual(PANEL_MAX_SCALE, 4.0)

    def test_clamp_angles(self):
        self.assertEqual(clamp_angles(190.0, 0.0)[0], -170.0)
        self.assertEqual(clamp_angles(-190.0, 0.0)[0], 170.0)
        self.assertEqual(clamp_angles(0.0, 120.0)[1], 90.0)
        self.assertEqual(clamp_angles(0.0, -120.0)[1], -90.0)
        self.assertEqual(clamp_angles(45.0, 30.0), (45.0, 30.0))

    def test_snap_angles_full_sphere(self):
        self.assertEqual(SNAP_ANGLES["left"], (-90.0, 0.0))
        self.assertEqual(SNAP_ANGLES["right"], (90.0, 0.0))
        self.assertEqual(SNAP_ANGLES["top"], (0.0, 90.0))
        self.assertEqual(SNAP_ANGLES["bottom"], (0.0, -90.0))
        self.assertEqual(SNAP_ANGLES["center"], (0.0, 0.0))

    def test_default_angles_unique(self):
        self.assertEqual(len(set(DEFAULT_ANGLES)), len(DEFAULT_ANGLES))
        self.assertIn((0.0, 0.0), DEFAULT_ANGLES)


class TileTests(unittest.TestCase):
    def test_tiles(self):
        app = App("Проверка", r"C:\Windows\notepad.exe")
        self.assertEqual(build_tile(app).size, (256, 256))
        self.assertEqual(build_tile(app).mode, "RGBA")
        self.assertEqual(build_add_tile().size, (256, 256))
        self.assertEqual(build_text_tile("Тест").size, (512, 112))
        self.assertEqual(build_window_tile("Окно", "app.exe").size, (512, 96))
        self.assertEqual(build_hint_tile("Подсказка").size, (1200, 64))
        self.assertEqual(build_settings_tile().size, (256, 256))
        self.assertEqual(build_setting_row("Ярлыки", "Выкл").size, (640, 96))

    def test_long_window_title_fits(self):
        img = build_window_tile("Очень длинное название окна " * 10, "app.exe")
        self.assertEqual(img.size, (512, 96))

    def test_cursor_sprite(self):
        sprite = make_cursor_sprite(2)
        self.assertEqual(sprite.ndim, 3)
        self.assertEqual(sprite.shape[2], 4)
        self.assertGreater(sprite.shape[0], sprite.shape[1] // 2)


class SettingsTests(unittest.TestCase):
    def test_config_has_settings(self):
        cfg = load_config()
        self.assertIn("settings", cfg)
        settings = cfg["settings"]
        self.assertIsInstance(settings["scan_start_menu"], bool)
        self.assertIsInstance(settings["soft_edges"], bool)
        self.assertGreaterEqual(settings["max_tiles"], 4)
        self.assertLessEqual(settings["max_tiles"], 20)
        self.assertGreater(settings["edge_width"], 0.0)
        self.assertLess(settings["edge_width"], 0.2)
        self.assertGreater(settings["blur_radius"], 0.0)
        self.assertGreater(settings["corner_radius"], 0.0)
        self.assertIn(settings["blur_mode"], BLUR_MODES)
        self.assertTrue(settings["frame_color"].startswith("#"))
        self.assertGreater(settings["hud_lag_tau"], 0.0)
        self.assertGreater(settings["hud_lag_max"], 0.0)

    def test_hex_to_rgb(self):
        self.assertEqual(hex_to_rgb("#ffffff"), (1.0, 1.0, 1.0))
        self.assertEqual(hex_to_rgb("#000000"), (0.0, 0.0, 0.0))
        self.assertEqual(hex_to_rgb("#ff0000"), (1.0, 0.0, 0.0))
        self.assertEqual(hex_to_rgb("bad", (0.5, 0.5, 0.5)), (0.5, 0.5, 0.5))

    def test_frame_colors_valid(self):
        for _name, code in FRAME_COLORS:
            self.assertRegex(code, r"^#[0-9a-f]{6}$")
        self.assertEqual(len({code for _name, code in FRAME_COLORS}),
                         len(FRAME_COLORS))

    def test_hud_widgets(self):
        clock = build_hud_clock("12:34", "07.12.2026 · вс")
        self.assertEqual(clock.size, (460, 150))
        icon = build_hud_icon(None, "A")
        self.assertEqual(icon.size, (96, 96))
        self.assertEqual(icon.mode, "RGBA")


class WindowCaptureTests(unittest.TestCase):
    def test_invalid_window(self):
        self.assertFalse(is_valid_window(0))
        self.assertIsNone(window_rect(0))

    def test_list_windows_shape(self):
        windows = list_windows()
        self.assertIsInstance(windows, list)
        for info in windows[:5]:
            self.assertIsInstance(info.hwnd, int)
            self.assertTrue(info.title)
            self.assertGreater(info.width, 0)
            self.assertGreater(info.height, 0)

    def test_client_origin_shared_point(self):
        # virtual_screen задаёт общие Win32-прототипы; POINT должен остаться
        # тем же типом, что использует wininput (иначе ctypes.ArgumentError)
        import virtual_screen  # noqa: F401
        from wininput import client_origin

        hwnd = ctypes.windll.user32.GetDesktopWindow()
        self.assertEqual(client_origin(hwnd), (0, 0))

    def test_sendinput_structs(self):
        import wininput

        # на 64-битной Windows INPUT = 40 байт (DWORD + выравненный union)
        self.assertEqual(ctypes.sizeof(wininput.INPUT), 40)
        self.assertEqual(ctypes.sizeof(wininput.KEYBDINPUT), 24)


if __name__ == "__main__":
    unittest.main()
