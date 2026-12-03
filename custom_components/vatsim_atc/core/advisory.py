"""Which frequency to use at an airport with no ATC online. No Home Assistant imports.

The VATSIM Code of Conduct (B5) says pilots in unstaffed airspace use the designated advisory
frequency, and 122.800 where no discrete advisory frequencies are in use. Most of the network
uses 122.800, not the real-world CTAF: other pilots will not be listening on the real one. The
Australia Pacific division has used published aerodrome CTAFs since 1 June 2026. The full
list of places with discrete frequencies is in a Code of Conduct companion document that is
not published as data, so DISCRETE_CTAF_PREFIXES holds only what has been confirmed. Anywhere
else gets 122.800 and the real-world CTAF as information only.

"ATC online" for an airport means a delivery, ground or tower controller for it, or an
approach or centre controller whose area covers it (VATSIM staffs top-down). The area part is
worked out by the engine, which owns the boundaries; this module takes its answer as input.
"""
import csv
import io
from typing import Dict, FrozenSet, Iterable, List, Mapping, NamedTuple, Optional, Tuple

UNICOM_MHZ = "122.800"
# ICAO prefixes where VATSIM uses the published CTAF. "Y": Australia (VATPAC, from 1 June 2026).
DISCRETE_CTAF_PREFIXES: Tuple[str, ...] = ("Y",)
# VATSIM feed facility numbers for positions at one airport.
FACILITY_DEL, FACILITY_GND, FACILITY_TWR = 2, 3, 4
LOCAL_FACILITIES = frozenset({FACILITY_DEL, FACILITY_GND, FACILITY_TWR})
FACILITY_APP_DEP = 5

ATC_ONLINE, ATC_OFFLINE, ATC_UNKNOWN = "online", "offline", "unknown"
SOURCE_UNICOM = "vatsim_unicom"
SOURCE_CTAF = "published_ctaf"
# In a CTAF region with no CTAF in the data: no frequency is shown rather than a guess.
SOURCE_CTAF_UNKNOWN = "published_ctaf_unknown"


class Airport(NamedTuple):
    """One airport from VATSpy.dat's [Airports] section."""
    lat: float
    lon: float
    prefixes: FrozenSet[str]    # callsign prefixes for its own positions: ICAO and FAA code


def parse_vatspy_airports(dat_text: str) -> Tuple[Dict[str, Airport], Dict[str, FrozenSet[str]]]:
    """VATSpy.dat [Airports] lines are ICAO|name|lat|lon|IATA or FAA code|FIR|pseudo.

    Real airports (pseudo 0) give the airport and its own callsign prefixes (KJFK and JFK, as
    in JFK_TWR). Pseudo lines (pseudo 1) name an approach prefix that serves that airport
    (A90 for KBOS); they are returned separately as ICAO -> approach prefixes."""
    airports: Dict[str, Airport] = {}
    approach: Dict[str, set] = {}
    section = ""
    for raw in dat_text.splitlines():
        line = raw.strip()
        if not line or line.startswith(";"):
            continue
        if line.startswith("["):
            section = line.upper()
            continue
        if section != "[AIRPORTS]":
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 7 or not parts[0]:
            continue
        icao, code, pseudo = parts[0].upper(), parts[4].upper(), parts[6]
        if pseudo == "1":
            if code:
                approach.setdefault(icao, set()).add(code)
            continue
        try:
            lat, lon = float(parts[2]), float(parts[3])
        except ValueError:
            continue
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            continue
        prefixes = {icao} | ({code} if code else set())
        airports.setdefault(icao, Airport(lat, lon, frozenset(prefixes)))
    return airports, {k: frozenset(v) for k, v in approach.items()}


def parse_ctaf_table(text: str) -> Dict[str, str]:
    """The bundled table (tools/build_ctaf.py): '#' comments, a 'code,mhz' header, then rows.
    Raises ValueError on a file with no usable row, so a broken file is reported, not used."""
    table: Dict[str, str] = {}
    rows = csv.reader(io.StringIO(text))
    for row in rows:
        if not row or row[0].startswith("#") or row[0] == "code":
            continue
        if len(row) < 2:
            continue
        freq = normalise_mhz(row[1])
        if freq is not None and row[0].strip():
            table[row[0].strip().upper()] = freq
    if not table:
        raise ValueError("the CTAF table has no usable rows")
    return table


def normalise_mhz(text) -> Optional[str]:
    """'122.8' -> '122.800'. None outside the VHF airband (118.000 to 136.975)."""
    try:
        value = float(text)
    except (TypeError, ValueError):
        return None
    if not 118.0 <= value <= 136.975:
        return None
    return f"{value:.3f}"


def local_controller(icao: str, controllers: Iterable[Mapping], airports: Mapping[str, Airport],
                     approach_prefixes: Mapping[str, FrozenSet[str]]) -> Optional[str]:
    """Callsign of a controller who works this airport by name: DEL, GND or TWR with one of its
    prefixes, or APP/DEP with one of its prefixes or a pseudo approach prefix that VATSpy
    assigns to it. Ignores ATIS, which is not a controller. Sorted, so the answer is stable."""
    icao = icao.upper()
    airport = airports.get(icao)
    own = set(airport.prefixes) if airport else {icao}
    if not airport and len(icao) == 4 and icao.startswith("K"):
        own.add(icao[1:])       # an airport VATSpy does not list: US callsigns drop the K
    app = own | set(approach_prefixes.get(icao, ()))
    found: List[str] = []
    for c in controllers:
        callsign = str(c.get("callsign") or "").upper()
        first = callsign.split("_", 1)[0]
        facility = c.get("facility")
        if facility in LOCAL_FACILITIES and first in own:
            found.append(callsign)
        elif facility == FACILITY_APP_DEP and first in app:
            found.append(callsign)
    return sorted(found)[0] if found else None


def in_ctaf_region(icao: str) -> bool:
    return icao.upper().startswith(DISCRETE_CTAF_PREFIXES)


def advisory(icao: str, atc_callsign: Optional[str], area_known: bool,
             ctaf: Mapping[str, str]) -> Dict[str, Optional[str]]:
    """The attributes for one airport.

    atc_callsign is who covers it (local_controller, else the engine's area check), None for
    nobody. area_known is False while the boundaries are not loaded: nobody found then proves
    nothing, so the state is unknown and no frequency is given (a wrong "offline" would send a
    pilot to UNICOM under a controller)."""
    real = ctaf.get(icao.upper())
    out: Dict[str, Optional[str]] = {"airport_atc": ATC_UNKNOWN, "airport_atc_callsign": None,
                                     "advisory_frequency": None, "advisory_source": None,
                                     "real_world_ctaf": real}
    if atc_callsign:
        out.update(airport_atc=ATC_ONLINE, airport_atc_callsign=atc_callsign)
        return out
    if not area_known:
        return out
    out["airport_atc"] = ATC_OFFLINE
    if in_ctaf_region(icao):
        out["advisory_source"] = SOURCE_CTAF if real else SOURCE_CTAF_UNKNOWN
        out["advisory_frequency"] = real
    else:
        out["advisory_source"] = SOURCE_UNICOM
        out["advisory_frequency"] = UNICOM_MHZ
    return out
