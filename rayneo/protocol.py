"""Протокол RayNeo Air (VID 0x1BBB, PID 0xAF50).

Кадр наружу (хост -> очки), 64 байта:
    [0]      0x66  (магия)
    [1]      команда
    [2]      значение
    [3..54]  payload

Кадр внутрь (очки -> хост), 64 байта:
    [0]      0x99  (магия)
    [1]      тип: 0x65 = IMU, 0xC8 = ack/инфо об устройстве
"""

from dataclasses import dataclass
import struct

MAGIC_OUT = 0x66
MAGIC_IN = 0x99

# Команды (host -> device)
CMD_DEVICE_INFO = 0x00
CMD_IMU_ON = 0x01
CMD_IMU_OFF = 0x02
CMD_DISPLAY_3D = 0x06
CMD_DISPLAY_2D = 0x07
CMD_PANEL_POWER_ON = 0x0E
CMD_PANEL_POWER_OFF = 0x0F
CMD_VOLUME_UP = 0x51
CMD_VOLUME_DOWN = 0x52
CMD_LUMA_UP = 0x55
CMD_LUMA_DOWN = 0x56

# Типы входящих кадров
ACK_IMU = 0x65
ACK_COMMAND = 0xC8


def build_frame(command: int, value: int = 0, payload: bytes = b"") -> bytes:
    frame = bytearray(64)
    frame[0] = MAGIC_OUT
    frame[1] = command
    frame[2] = value
    if payload:
        chunk = payload[:52]
        frame[3:3 + len(chunk)] = chunk
    return bytes(frame)


@dataclass
class ImuFrame:
    acc: tuple[float, float, float]        # м/с²
    gyro_dps: tuple[float, float, float]   # °/с
    temp_c: float
    mag: tuple[float, float, float]
    tick: int
    psensor: float
    lsensor: float
    flag: int
    checksum: int

    @property
    def gyro_rad(self) -> tuple[float, float, float]:
        k = 0.017453292519943295
        return tuple(v * k for v in self.gyro_dps)


def parse_frame(buf: bytes) -> ImuFrame | None:
    """Возвращает ImuFrame, если кадр — данные IMU, иначе None."""
    if len(buf) < 64 or buf[0] != MAGIC_IN or buf[1] != ACK_IMU:
        return None

    def f32(off: int) -> float:
        return struct.unpack_from("<f", buf, off)[0]

    return ImuFrame(
        acc=(f32(4), f32(8), f32(12)),
        gyro_dps=(f32(16), f32(20), f32(24)),
        temp_c=f32(28),
        mag=(f32(32), f32(36), f32(52)),
        tick=struct.unpack_from("<I", buf, 40)[0],
        psensor=f32(44),
        lsensor=f32(48),
        flag=buf[56],
        checksum=buf[57],
    )
