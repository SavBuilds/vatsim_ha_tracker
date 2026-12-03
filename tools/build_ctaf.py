#!/usr/bin/env python3
"""Build custom_components/vatsim_atc/data/ctaf.csv from the OurAirports data.

    git clone --depth 1 https://github.com/davidmegginson/ourairports-data
    python tools/build_ctaf.py ourairports-data custom_components/vatsim_atc/data/ctaf.csv

One line per airport code: the real-world CTAF (or UNICOM where no CTAF is listed) in MHz.
A row of type CTAF wins over UNIC/UNICOM. An airport whose winning type lists two different
frequencies, or any frequency outside the VHF airband, is left out: guessing could name the
wrong one. Closed airports and heliports are left out too.

Airports are keyed by their OurAirports ident, and also by their ICAO and GPS codes where
those differ, because a flight plan may use either. A code that two airports share is dropped.

The output is deterministic (sorted, fixed header), so it changes only when the data does.
Run it again before a release to refresh.

Data: OurAirports, released into the public domain (Unlicense). The data is crowdsourced and
not for real-world navigation.
"""
import argparse
import csv
import hashlib
import os
import subprocess
import sys

AIRBAND_MHZ = (118.0, 136.975)
SKIPPED_TYPES = {"closed", "heliport", "balloonport"}


def _mhz(text):
    try:
        value = float(text)
    except (TypeError, ValueError):
        return None
    if not AIRBAND_MHZ[0] <= value <= AIRBAND_MHZ[1]:
        return None
    return f"{value:.3f}"


def build(clone):
    airports = {}
    with open(os.path.join(clone, "airports.csv"), encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            airports[row["ident"]] = row
    found = {}      # ident -> {"CTAF": set, "UNIC": set}
    with open(os.path.join(clone, "airport-frequencies.csv"), encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            kind = row["type"].strip().upper()
            kind = "CTAF" if kind == "CTAF" else ("UNIC" if kind in ("UNIC", "UNICOM") else None)
            if kind is None:
                continue
            found.setdefault(row["airport_ident"], {}).setdefault(kind, set()).add(row["frequency_mhz"].strip())
    chosen, ambiguous, invalid = {}, 0, 0
    for ident, kinds in found.items():
        airport = airports.get(ident)
        if airport is None or airport["type"] in SKIPPED_TYPES:
            continue
        values = {_mhz(v) for v in (kinds.get("CTAF") or kinds.get("UNIC"))}
        if None in values:
            invalid += 1        # a typo in one row casts doubt on the airport's other rows
            continue
        if len(values) != 1:
            ambiguous += 1
            continue
        chosen[ident] = values.pop()
    # Aliases: the ICAO and GPS codes, when they differ from the ident and nobody else uses them.
    codes = {}
    for ident, freq in chosen.items():
        airport = airports[ident]
        for code in {ident, airport.get("icao_code", ""), airport.get("gps_code", "")}:
            code = code.strip().upper()
            if code:
                codes.setdefault(code, set()).add(freq if code == ident else (ident, freq))
    out = {}
    for code, entries in codes.items():
        freqs = {e if isinstance(e, str) else e[1] for e in entries}
        if code in chosen:
            out[code] = chosen[code]
        elif len(freqs) == 1:
            out[code] = freqs.pop()
    return out, ambiguous, invalid


def main():
    ap = argparse.ArgumentParser(description="Build the bundled CTAF table from OurAirports.")
    ap.add_argument("clone", help="path to a clone of davidmegginson/ourairports-data")
    ap.add_argument("out")
    args = ap.parse_args()
    try:
        rev = subprocess.run(["git", "-C", args.clone, "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True).stdout.strip() or "unknown"
    except OSError:
        rev = "unknown"
    table, ambiguous, invalid = build(args.clone)
    lines = ["# Real-world CTAF/UNICOM frequencies (MHz), one airport code per line.",
             f"# Source: OurAirports (public domain, Unlicense), davidmegginson/ourairports-data@{rev}",
             "# Crowdsourced; not for real-world navigation. Rebuild with tools/build_ctaf.py.",
             "code,mhz"]
    lines += [f"{code},{freq}" for code, freq in sorted(table.items())]
    data = ("\n".join(lines) + "\n").encode("utf-8")
    with open(args.out, "wb") as fh:
        fh.write(data)
    print(f"{len(table)} codes, {ambiguous} ambiguous and {invalid} with an out-of-band frequency "
          f"left out; {len(data)} bytes; SHA256 {hashlib.sha256(data).hexdigest().upper()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
