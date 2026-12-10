import hid
import struct
import time
import sys

VID, PID = 0x1BBB, 0xAF50
USAGE_PAGE = 0xFFA0

MAGIC_OUT = 0x66
MAGIC_IN = 0x99
CMD_IMU_ON = 0x01
ACK_IMU = 0x65


def find_path():
    for d in hid.enumerate(VID, PID):
        if d.get("usage_page") == USAGE_PAGE:
            return d["path"]
    return None


def build(cmd, value=0, payload=b""):
    f = bytearray(64)
    f[0] = MAGIC_OUT
    f[1] = cmd
    f[2] = value
    f[3:3 + len(payload[:52])] = payload[:52]
    return bytes(f)


def send(dev, frame):
    # try with report id 0 first, then raw
    for attempt in (b"\x00" + frame, frame):
        try:
            n = dev.write(list(attempt))
            if n and n > 0:
                return n
        except Exception as e:
            pass
    return -1


path = find_path()
if not path:
    print("device not found")
    sys.exit(1)

dev = hid.device()
dev.open_path(path)
dev.set_nonblocking(1)
print("opened")

n = send(dev, build(CMD_IMU_ON, 0x00))
print(f"IMU ON sent, bytes={n}")

start = time.time()
count = 0
shown = 0
while time.time() - start < 5.0:
    data = dev.read(64)
    if not data:
        time.sleep(0.001)
        continue
    b = bytes(data)
    count += 1
    if shown < 8:
        shown += 1
        print(f"[{count}] len={len(b)} {b[:24].hex(' ')}")
    if len(b) >= 56 and b[0] == MAGIC_IN and b[1] == ACK_IMU:
        acc = struct.unpack_from("<3f", b, 4)
        gyro = struct.unpack_from("<3f", b, 16)
        temp = struct.unpack_from("<f", b, 28)[0]
        mag = struct.unpack_from("<2f", b, 32)
        tick = struct.unpack_from("<I", b, 40)[0]
        mag2 = struct.unpack_from("<f", b, 52)[0]
        if count <= 5:
            print(f"    acc={acc[0]:+.2f},{acc[1]:+.2f},{acc[2]:+.2f} "
                  f"gyro={gyro[0]:+.2f},{gyro[1]:+.2f},{gyro[2]:+.2f} dps "
                  f"t={temp:.1f}C tick={tick}")

el = time.time() - start
print(f"\npackets: {count} (~{count/el:.0f}/s)")
dev.close()
