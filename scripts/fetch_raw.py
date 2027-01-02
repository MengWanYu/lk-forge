#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""scripts/fetch_raw.py -- raw fastboot-protocol client for the forge `fetch:` command.

The AOSP `fastboot fetch` CLI refuses without a `getvar:max-fetch-size` front-end, so this
sends the raw protocol command `fetch:<part>:0x<off>:0x<len>` directly over the bulk
endpoint (same channel `fastboot.exe` uses) and decodes `DATA<8 hex>` + raw body.

Usage:
  python scripts/fetch_raw.py --part lk --off 0 --len 8
  python scripts/fetch_raw.py --part lk --off 0 --len 0x100000 --out out/mt6797/lk-fetch.bin
"""
from __future__ import annotations

import argparse
import pathlib
import sys
import time

try:
    import usb.core
    import usb.util
except ImportError:  # pragma: no cover
    print("pyusb is required: pip install pyusb libusb-package")
    raise SystemExit(2)

FB_IDS = ((0x0BB4, 0x0C01), (0x18D1, 0x4EE0), (0x18D1, 0x0D02), (0x0E8D, 0x201D))


def find_fastboot():
    for vid, pid in FB_IDS:
        dev = usb.core.find(idVendor=vid, idProduct=pid)
        if dev is not None:
            return dev
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--part", default="lk")
    ap.add_argument("--off", default="0x0")
    ap.add_argument("--len", default="0x8")
    ap.add_argument("--out", default="")
    ap.add_argument("--timeout", type=int, default=20000)
    a = ap.parse_args(argv)
    off, ln = int(a.off, 0), int(a.len, 0)

    dev = find_fastboot()
    if dev is None:
        print("no fastboot device (18d1:4ee0 / 18d1:0d02 / 0e8d:201d) found")
        return 1
    try:
        dev.set_configuration()
    except usb.core.USBError:
        pass  # already configured
    cfg = dev.get_active_configuration()
    intf = cfg[(0, 0)]
    ep_out = ep_in = None
    for ep in intf:
        if usb.util.endpoint_direction(ep.bEndpointAddress) == usb.util.ENDPOINT_OUT:
            ep_out = ep
        else:
            ep_in = ep
    if ep_out is None or ep_in is None:
        print("bulk endpoints not found")
        return 1
    pkt = ep_in.wMaxPacketSize

    cmd = f"fetch:{a.part}:0x{off:x}:0x{ln:x}".encode()
    print(f"-> {cmd.decode()}")
    ep_out.write(cmd, timeout=a.timeout)
    resp = bytes(ep_in.read(pkt, timeout=a.timeout))
    text = resp.decode("ascii", "replace")
    print(f"<- {text!r}")
    if not text.startswith("DATA"):
        return 1
    want = int(text[4:12], 16)
    if want != ln:
        print(f"length mismatch: device says 0x{want:x}, asked 0x{ln:x}")
        return 1
    body = bytearray()
    while len(body) < want:
        body += bytes(ep_in.read(min(pkt, want - len(body)), timeout=a.timeout))
    print(f"body[0:16] = {bytes(body[:16]).hex()}")
    if a.out:
        pathlib.Path(a.out).write_bytes(bytes(body))
        print(f"wrote {a.out} ({len(body)} B)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
