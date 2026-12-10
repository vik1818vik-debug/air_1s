import hid
import sys

def s(v):
    if v is None:
        return "-"
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8", "replace")
        except Exception:
            return repr(v)
    return str(v)

devs = hid.enumerate()
print(f"Found {len(devs)} HID interfaces\n")
print(f"{'VID:PID':<12} {'usage':<12} {'if':<3} {'manufacturer':<18} {'product':<28} path")
print("-" * 130)
for d in sorted(devs, key=lambda x: (x.get("vendor_id") or 0, x.get("product_id") or 0)):
    vid = d.get("vendor_id") or 0
    pid = d.get("product_id") or 0
    usage = f"{(d.get('usage_page') or 0):04x}:{(d.get('usage') or 0):04x}"
    print(f"{vid:04x}:{pid:04x}   {usage:<12} {str(d.get('interface_number')):<3} "
          f"{s(d.get('manufacturer_string')):<18} {s(d.get('product_string')):<28} {s(d.get('path'))}")
