"""Проверка IMU в покое: шум, смещение нуля, наклон по гравитации."""

import math
import sys
import time

import numpy as np

sys.path.insert(0, ".")

from rayneo import RayNeoGlasses

SECONDS = 4.0


def main():
    with RayNeoGlasses() as g:
        g.enable_imu()
        time.sleep(0.2)
        print(f"Сбор {SECONDS:.0f} с. НЕ ДВИГАЙ очки...\n")

        gyro = []
        acc = []
        t0 = time.perf_counter()
        n = 0
        last_t = t0
        dts = []
        for imu in g.frames():
            now = time.perf_counter()
            dts.append(now - last_t)
            last_t = now
            gyro.append(imu.gyro_dps)
            acc.append(imu.acc)
            n += 1
            if now - t0 >= SECONDS:
                break
        g.disable_imu()

    gyro = np.array(gyro)
    acc = np.array(acc)
    dts = np.array(dts[1:])

    el = time.perf_counter() - t0
    print(f"кадров: {n}, средняя частота: {n/el:.1f} Гц, "
          f"dt: {dts.mean()*1000:.2f} мс (min {dts.min()*1000:.2f}, max {dts.max()*1000:.2f})")

    print("\nГИРОСКОП (°/с):")
    print(f"  среднее : {gyro.mean(0).round(3)}   <- это смещение нуля (bias)")
    print(f"  ст.откл.: {gyro.std(0).round(3)}   <- шум")
    print(f"  размах  : {(gyro.max(0)-gyro.min(0)).round(3)}")

    print("\nАКСЕЛЕРОМЕТР (м/с²):")
    print(f"  среднее : {acc.mean(0).round(3)}")
    print(f"  ст.откл.: {acc.std(0).round(3)}")
    gmag = np.linalg.norm(acc.mean(0))
    print(f"  |g|     : {gmag:.3f}  (ожидается ~9.8)")

    # наклон из гравитации (как в телефоне: экран к себе = Z вверх)
    ax, ay, az = acc.mean(0)
    roll = math.degrees(math.atan2(ay, az))
    pitch = math.degrees(math.atan2(-ax, math.sqrt(ay * ay + az * az)))
    print(f"\nНаклон по гравитации: roll={roll:+.1f}°  pitch={pitch:+.1f}°")

    # дрейф курса за 4 с при покое = интеграл гироскопа по вертикальной оси
    yaw_drift = gyro[:, 2].sum() * dts.mean()
    print(f"Дрейф yaw за {el:.1f} с (по Z): {yaw_drift:+.2f}°  "
          f"({yaw_drift/el*60:+.1f}°/мин)")

    # оценка: очки неподвижны, если размах гироскопа мал
    movement = (gyro.max(0) - gyro.min(0)).max()
    if movement > 3.0:
        print(f"\n⚠ Похоже, очки двигались (размах {movement:.1f}°/с). "
              f"Для чистой проверки повтори, не трогая их.")
    else:
        print(f"\n✅ Очки были неподвижны (размах {movement:.1f}°/с).")


if __name__ == "__main__":
    main()
