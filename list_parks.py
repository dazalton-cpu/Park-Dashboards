#!/usr/bin/env python3
"""List the parks Queue-Times covers, optionally filtered by country.

  python list_parks.py                 # UK and France
  python list_parks.py Netherlands     # any country name Queue-Times uses
"""
import json
import sys
import urllib.request

countries = sys.argv[1:] or ["England", "Scotland", "Wales", "United Kingdom", "France", "Germany", "Italy"]
req = urllib.request.Request("https://queue-times.com/parks.json", headers={"User-Agent": "park-dashboards/1.0"})
with urllib.request.urlopen(req, timeout=30) as r:
    groups = json.load(r)

for g in groups:
    for p in g.get("parks", []):
        if p.get("country") in countries:
            print(f"{p['id']:>5}  {p['country']:<15} {p['name']}  ({g['name']})")
