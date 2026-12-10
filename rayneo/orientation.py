"""Ориентация из IMU: фильтр Маджвика (6-осевой, без магнитометра)."""

import math
import numpy as np


def quat_mul(a, b):
    w1, x1, y1, z1 = a
    w2, x2, y2, z2 = b
    return np.array([
        w1 * w2 - x1 * x2 - y1 * y2 - z1 * z2,
        w1 * x2 + x1 * w2 + y1 * z2 - z1 * y2,
        w1 * y2 - x1 * z2 + y1 * w2 + z1 * x2,
        w1 * z2 + x1 * y2 - y1 * x2 + z1 * w2,
    ])


class MadgwickAHRS:
    """6-осевой фильтр: гироскоп + акселерометр.

    Курс (yaw) по магнитометру не корректируется — он есть не у всех моделей,
    поэтому yaw будет медленно дрейфовать. Это нормально, лечится ре-центровкой.
    """

    def __init__(self, beta: float = 0.08):
        self.beta = beta
        self.q = np.array([1.0, 0.0, 0.0, 0.0])
        self.gyro_bias = np.zeros(3)
        self._bias_samples = []

    def calibrate_gyro(self, gyro_rad):
        """Добавить образец для оценки смещения нуля (делать в покое)."""
        self._bias_samples.append(np.array(gyro_rad, dtype=float))
        if len(self._bias_samples) >= 100:
            self.gyro_bias = np.mean(self._bias_samples[-100:], axis=0)

    def update(self, gyro_rad, acc, dt: float):
        gx, gy, gz = (np.asarray(gyro_rad, dtype=float) - self.gyro_bias)
        ax, ay, az = acc

        q0, q1, q2, q3 = self.q

        qdot0 = 0.5 * (-q1 * gx - q2 * gy - q3 * gz)
        qdot1 = 0.5 * (q0 * gx + q2 * gz - q3 * gy)
        qdot2 = 0.5 * (q0 * gy - q1 * gz + q3 * gx)
        qdot3 = 0.5 * (q0 * gz + q1 * gy - q2 * gx)

        norm = math.sqrt(ax * ax + ay * ay + az * az)
        if norm > 1e-6:
            ax, ay, az = ax / norm, ay / norm, az / norm

            _2q0, _2q1, _2q2, _2q3 = 2 * q0, 2 * q1, 2 * q2, 2 * q3
            _4q0, _4q1, _4q2 = 4 * q0, 4 * q1, 4 * q2
            _8q1, _8q2 = 8 * q1, 8 * q2

            q0q0, q1q1, q2q2, q3q3 = q0 * q0, q1 * q1, q2 * q2, q3 * q3

            s0 = _4q0 * q2q2 + _2q2 * ax + _4q0 * q1q1 - _2q1 * ay
            s1 = (_4q1 * q3q3 - _2q3 * ax + 4 * q0q0 * q1 - _2q0 * ay
                  - _4q1 + _8q1 * q1q1 + _8q1 * q2q2 + _4q1 * az)
            s2 = (4 * q0q0 * q2 + _2q0 * ax + _4q2 * q3q3 - _2q3 * ay
                  - _4q2 + _8q2 * q1q1 + _8q2 * q2q2 + _4q2 * az)
            s3 = 4 * q1q1 * q3 - _2q1 * ax + 4 * q2q2 * q3 - _2q2 * ay

            snorm = math.sqrt(s0 * s0 + s1 * s1 + s2 * s2 + s3 * s3)
            if snorm > 1e-6:
                s0, s1, s2, s3 = s0 / snorm, s1 / snorm, s2 / snorm, s3 / snorm
                qdot0 -= self.beta * s0
                qdot1 -= self.beta * s1
                qdot2 -= self.beta * s2
                qdot3 -= self.beta * s3

        q0 += qdot0 * dt
        q1 += qdot1 * dt
        q2 += qdot2 * dt
        q3 += qdot3 * dt

        qn = math.sqrt(q0 * q0 + q1 * q1 + q2 * q2 + q3 * q3) or 1.0
        self.q = np.array([q0 / qn, q1 / qn, q2 / qn, q3 / qn])
        return self.q

    @property
    def euler_deg(self):
        w, x, y, z = self.q
        roll = math.atan2(2 * (w * x + y * z), 1 - 2 * (x * x + y * y))
        pitch = math.asin(max(-1.0, min(1.0, 2 * (w * y - z * x))))
        yaw = math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z))
        return math.degrees(roll), math.degrees(pitch), math.degrees(yaw)

    def rotation_matrix(self):
        """Матрица поворота 3x3 из кватерниона (device -> world)."""
        w, x, y, z = self.q
        return np.array([
            [1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
            [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
            [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)],
        ])


class Recenter:
    """Точка отсчёта курса: можно «обнулить» направление в любой момент."""

    def __init__(self):
        self.offset = 0.0

    def apply(self, yaw_deg: float) -> float:
        return (yaw_deg - self.offset + 180.0) % 360.0 - 180.0

    def set_zero(self, yaw_deg: float):
        self.offset = yaw_deg
