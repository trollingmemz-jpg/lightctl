#!/usr/bin/env python3
"""
Run this from inside the lightctl project folder, after `tinytuya wizard`
has created devices.json there. Generates ~/.config/lightctl/config.yaml
directly from that data - no manual copy-pasting of the local_key.
"""

import json
import os

with open("devices.json") as f:
    devices = json.load(f)

if len(devices) == 1:
    dev = devices[0]
else:
    print("Multiple devices found:")
    for i, d in enumerate(devices):
        print(f"  {i}: {d.get('name')} ({d.get('id')})")
    idx = int(input("Which one is the bulb? Enter number: "))
    dev = devices[idx]

config = f"""device:
  id: "{dev['id']}"
  ip: "{dev['ip']}"
  local_key: "{dev['key']}"
  version: {dev['version']}
  bulb_type: ""

brightness:
  step_percent: 10
  min_percent: 1
  max_percent: 100
  osd:
    enabled: true
    timeout_ms: 1500

cups:
  enabled: true
  poll_interval_seconds: 2
  printers: []
"""

out_path = os.path.expanduser("~/.config/lightctl/config.yaml")
os.makedirs(os.path.dirname(out_path), exist_ok=True)
with open(out_path, "w") as f:
    f.write(config)

print(f"Wrote {out_path}:\n")
print(config)
