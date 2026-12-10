import hid
import time
import sys

VID, PID = 0x1bbb, 0xaf50
USAGE_PAGE = 0xFFA0

def find():
    for d in hid.enumerate(VID, PID):
        if d.get("usage_page") == USAGE_PAGE:
            return d
    return None

dev_info = find()
if not dev_info:
    print("RayNeo vendor HID interface not found")
    sys.exit(1)

print("Opening:", dev_info["path"])
dev = hid.device()
dev.open_path(dev_info["path"])
dev.set_nonblocking(1)

print("Reading for 5 seconds...\n")
start = time.time()
packets = []
count = 0
while time.time() - start < 5.0:
    data = dev.read(128)
    if data:
        count += 1
        if len(packets) < 15:
            packets.append(bytes(data))
    else:
        time.sleep(0.0005)

elapsed = time.time() - start
print(f"packets: {count}  (~{count/elapsed:.0f}/s)\n")
for i, p in enumerate(packets):
    print(f"[{i:02d}] len={len(p):3d}  {p.hex(' ')}")

if packets:
    p = packets[0]
    print("\nFirst packet as int16 little-endian:")
    n = len(p) - (len(p) % 2)
    vals = [int.from_bytes(p[i:i+2], "little", signed=True) for i in range(0, n, 2)]
    for i in range(0, len(vals), 8):
        print("  ", " ".join(f"{v:7d}" for v in vals[i:i+8]))

dev.close()
