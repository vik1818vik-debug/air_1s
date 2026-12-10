"""Живая проверка 3DoF: углы ориентации очков в реальном времени."""

import sys
import time

sys.path.insert(0, ".")

from rayneo import RayNeoGlasses, MadgwickAHRS, Recenter


def compass_bar(yaw_deg, width=41):
    pos = int((yaw_deg + 180.0) / 360.0 * (width - 1))
    pos = max(0, min(width - 1, pos))
    bar = ["-"] * width
    bar[pos] = "▲"
    return "".join(bar)


def main(seconds=8.0):
    with RayNeoGlasses() as g:
        g.enable_imu()
        time.sleep(0.2)

        ahrs = MadgwickAHRS(beta=0.08)
        recenter = Recenter()

        # 1 с покоя — оценка смещения нуля гироскопа
        print("Калибровка гироскопа (не двигай головой) ...")
        t0 = time.perf_counter()
        last = t0
        calibrated = False
        for imu in g.frames():
            now = time.perf_counter()
            dt = now - last
            last = now
            if dt <= 0:
                continue
            ahrs.update(imu.gyro_rad, imu.acc, dt)
            if not calibrated:
                ahrs.calibrate_gyro(imu.gyro_rad)
            if now - t0 > 1.0:
                calibrated = True
                break

        _, _, yaw0 = ahrs.euler_deg
        recenter.set_zero(yaw0)
        print(f"Готово. Смещение нуля: {ahrs.gyro_bias.round(4)} рад/с\n")

        start = time.perf_counter()
        last = start
        last_print = 0.0
        n = 0
        rate_t0 = start
        rate_n = 0
        print("  время   roll   pitch    yaw  | компас")
        while True:
            imu = next(g.frames())
            now = time.perf_counter()
            dt = now - last
            last = now
            n += 1
            rate_n += 1
            if dt <= 0:
                continue
            ahrs.update(imu.gyro_rad, imu.acc, dt)

            elapsed = now - start
            if elapsed - last_print >= 0.25:
                last_print = elapsed
                roll, pitch, yaw = ahrs.euler_deg
                yaw_rel = recenter.apply(yaw)
                rate = rate_n / (now - rate_t0) if now > rate_t0 else 0
                rate_t0, rate_n = now, 0
                print(f"{elapsed:6.2f}s {roll:+7.1f} {pitch:+7.1f} {yaw_rel:+7.1f}  | "
                      f"{compass_bar(yaw_rel)}  {rate:.0f} Гц")

            if elapsed >= seconds:
                break

        g.disable_imu()
        print(f"\nИтого кадров: {n}")


if __name__ == "__main__":
    secs = float(sys.argv[1]) if len(sys.argv) > 1 else 8.0
    main(secs)
