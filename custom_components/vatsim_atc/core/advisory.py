"""Which frequency to use at an airport with no ATC online. No Home Assistant imports.

VATSIM's own airport data (the AIP at my.vatsim.net, the same source a pilot client answers
`.ctaf` from) marks the station whose frequency is the CTAF there. Several divisions use the
published CTAF this way, the US among them since March 2024. An airport the AIP gives no CTAF
for uses UNICOM 122.800, the Code of Conduct (B5) default. No CTAF list ships with the
integration: a bundled real-world table gave frequencies VATSIM pilots are not on.

"ATC online" for an airport means a delivery, ground or tower controller for it, or an
approach or centre controller whose area covers it (VATSIM staffs top-down). The area part is
worked out by the engine, which owns the boundaries; this module takes its answer as input.
"""
import json
from typing import Dict, FrozenSet, Iterable, List, Mapping, NamedTuple, Optional, Tuple

UNICOM_MHZ = "122.800"
# An uncovered pilot this close to the airport is on its advisory frequency: the usual
# "report 10 miles out" for an uncontrolled field. Further out, 122.800 en route.
ADVISORY_RANGE_NM = 10.0
# VATSIM feed facility numbers for positions at one airport.
FACILITY_DEL, FACILITY_GND, FACILITY_TWR = 2, 3, 4
LOCAL_FACILITIES = frozenset({FACILITY_DEL, FACILITY_GND, FACILITY_TWR})
FACILITY_APP_DEP = 5

ATC_ONLINE, ATC_OFFLINE, ATC_UNKNOWN = "online", "offline", "unknown"
SOURCE_CTAF = "vatsim_ctaf"
SOURCE_UNICOM = "vatsim_unicom"
# VATSIM's airport data has not answered yet, or failed: no frequency rather than a guess.
SOURCE_UNKNOWN = "unknown"


class AipCtaf(NamedTuple):
    """What VATSIM's airport data says about one airport's CTAF."""
    frequency: Optional[str]    # None: the airport has no CTAF station, so 122.800
    station: Optional[str]      # the station that carries it, e.g. ZZAD_TWR


NO_CTAF = AipCtaf(None, None)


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


def parse_aip_stations(text: str) -> AipCtaf:
    """Body of GET /api/v2/aip/airports/{icao}/stations: {"data": [{"callsign", "name",
    "frequency", "ctaf"}, ...]}. The station flagged ctaf true carries the CTAF.

    Raises ValueError for a body of another shape, and for a flagged station whose frequency
    cannot be read: either would otherwise read as "no CTAF" and give 122.800 where VATSIM
    pilots are on something else. Two flagged stations give the first by callsign, so the
    answer does not depend on the order the API lists them in."""
    doc = json.loads(text)
    if not isinstance(doc, dict) or "data" not in doc:
        raise ValueError("not a VATSIM AIP stations answer")
    # Every row is checked before "none flagged" is believed: a null list or a row that is not
    # a station would otherwise read as no CTAF, and give 122.800 for six hours (R71).
    stations = doc["data"]
    if not isinstance(stations, list):
        raise ValueError("VATSIM AIP stations is not a list")
    flagged: List[Tuple[str, str]] = []
    for station in stations:
        if not isinstance(station, dict) or not isinstance(station.get("ctaf"), bool):
            raise ValueError("a VATSIM AIP station has no ctaf flag")
        if not station["ctaf"]:
            continue
        callsign = str(station.get("callsign") or "").strip().upper()
        freq = normalise_mhz(station.get("frequency"))
        if freq is None:
            raise ValueError(f"CTAF station {callsign or '?'} has no usable frequency")
        flagged.append((callsign, freq))
    if not flagged:
        return NO_CTAF
    callsign, freq = sorted(flagged)[0]
    return AipCtaf(freq, callsign or None)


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


def advisory(icao: str, atc_callsign: Optional[str], area_known: bool,
             aip: Optional[AipCtaf]) -> Dict[str, Optional[str]]:
    """The attributes for one airport.

    atc_callsign is who covers it (local_controller, else the engine's area check), None for
    nobody. area_known is False while the boundaries are not loaded: nobody found then proves
    nothing, so the state is unknown and no frequency is given (a wrong "offline" would send a
    pilot to UNICOM under a controller). aip is VATSIM's answer for the airport, None while
    it is not known (pending or failing): offline then gives no frequency, not 122.800."""
    out: Dict[str, Optional[str]] = {"airport_atc": ATC_UNKNOWN, "airport_atc_callsign": None,
                                     "advisory_frequency": None, "advisory_source": None,
                                     "ctaf_frequency": aip.frequency if aip else None,
                                     "ctaf_station": aip.station if aip else None}
    if atc_callsign:
        out.update(airport_atc=ATC_ONLINE, airport_atc_callsign=atc_callsign)
        return out
    if not area_known:
        return out
    out["airport_atc"] = ATC_OFFLINE
    if aip is None:
        out["advisory_source"] = SOURCE_UNKNOWN
    elif aip.frequency:
        out.update(advisory_source=SOURCE_CTAF, advisory_frequency=aip.frequency)
    else:
        out.update(advisory_source=SOURCE_UNICOM, advisory_frequency=UNICOM_MHZ)
    return out


def advisory_in_use(airport_atc: Optional[str], distance_nm: Optional[float]) -> str:
    """"on" when a pilot at distance_nm from the airport should be on its advisory frequency:
    the airport has no ATC and the pilot is within ADVISORY_RANGE_NM. On with no frequency
    means the frequency is not known yet: a reader must show that, not fall back to 122.800
    (R72). A string, because some hosts drop False."""
    near = distance_nm is not None and distance_nm <= ADVISORY_RANGE_NM
    return "on" if airport_atc == ATC_OFFLINE and near else "off"
