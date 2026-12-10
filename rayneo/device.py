"""Доступ к очкам RayNeo через HID (vendor usage page 0xFFA0)."""

import time
import hid

from .protocol import (
    build_frame,
    parse_frame,
    CMD_IMU_ON,
    CMD_IMU_OFF,
    CMD_DEVICE_INFO,
    CMD_DISPLAY_2D,
    CMD_DISPLAY_3D,
    MAGIC_IN,
)

VID = 0x1BBB
PID = 0xAF50
USAGE_PAGE = 0xFFA0


class GlassesNotFound(RuntimeError):
    pass


class RayNeoGlasses:
    def __init__(self):
        self.dev = None
        self._device_info = None

    # --- обнаружение / открытие ---
    @staticmethod
    def find_path():
        for d in hid.enumerate(VID, PID):
            if d.get("usage_page") == USAGE_PAGE:
                return d["path"]
        return None

    def open(self):
        path = self.find_path()
        if not path:
            raise GlassesNotFound(
                "RayNeo не найден. Проверь, что очки подключены по USB-C (DisplayPort)."
            )
        self.dev = hid.device()
        self.dev.open_path(path)
        self.dev.set_nonblocking(1)
        return self

    def close(self):
        if self.dev:
            try:
                self.send(CMD_IMU_OFF)
            except Exception:
                pass
            try:
                # вернуть обычный 2D-режим панели
                self.send(CMD_DISPLAY_2D)
            except Exception:
                pass
            self.dev.close()
            self.dev = None

    def __enter__(self):
        return self.open()

    def __exit__(self, *exc):
        self.close()

    # --- транспорт ---
    def _raw_write(self, frame: bytes):
        # hidapi на Windows: report id 0 идёт первым байтом
        return self.dev.write(list(b"\x00" + frame))

    def send(self, command: int, value: int = 0, payload: bytes = b""):
        if not self.dev:
            raise RuntimeError("устройство не открыто")
        return self._raw_write(build_frame(command, value, payload))

    # --- данные ---
    def enable_imu(self):
        return self.send(CMD_IMU_ON)

    def disable_imu(self):
        return self.send(CMD_IMU_OFF)

    def request_device_info(self):
        return self.send(CMD_DEVICE_INFO)

    def read_raw(self, timeout_ms: int = 0):
        return bytes(self.dev.read(64, timeout_ms) or b"")

    def frames(self, timeout_ms: int = 100):
        """Генератор кадров IMU."""
        while True:
            raw = self.dev.read(64, timeout_ms)
            if not raw:
                continue
            imu = parse_frame(bytes(raw))
            if imu is not None:
                yield imu

    def read_for(self, seconds: float = 1.0):
        """Быстрый синхронный сбор."""
        out = []
        deadline = time.perf_counter() + seconds
        while time.perf_counter() < deadline:
            raw = self.dev.read(64, 100)
            if raw:
                imu = parse_frame(bytes(raw))
                if imu is not None:
                    out.append(imu)
        return out


def set_display_mode(three_d: bool, settle: float = 0.6) -> bool:
    """Переключает панель очков в 3D (3840x1080) или обычный 2D режим.

    Открывает HID на время команды и закрывает: можно вызывать до создания
    окна, чтобы Windows успела увидеть новое разрешение дисплея.
    """
    path = RayNeoGlasses.find_path()
    if not path:
        return False
    dev = None
    try:
        dev = hid.device()
        dev.open_path(path)
        dev.set_nonblocking(1)
        command = CMD_DISPLAY_3D if three_d else CMD_DISPLAY_2D
        dev.write(list(b"\x00" + build_frame(command)))
        time.sleep(settle)
        return True
    except Exception:
        return False
    finally:
        if dev is not None:
            try:
                dev.close()
            except Exception:
                pass
