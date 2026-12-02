"""Spoken names for ATC positions ("Miami Center" for MIA_06_CTR). No Home Assistant imports.

Centre and FSS names come from the VAT-Spy data file the integration already downloads:
the [FIRs] section names each boundary ("KZMA|Miami|MIA|KZMA") and the [Countries] section
gives the word a country uses after it ("United Kingdom|EG|Control"). Many countries leave that
word blank, the United States has no line at all, and Canada's lines are blank, so a blank word
falls back to "Center". Approach names come from the SimAware file ("Miami Approach").

A name is only ever shown next to the callsign, never instead of it: the data is maintained for
a map, not for radio phraseology, and some names differ from what is said on frequency.
"""
from typing import Dict, Optional, Tuple

FALLBACK_CENTRE_WORD = "Center"
FSS_WORD = "Radio"
# A base name that already ends in one of these is a full name ("Shanwick Oceanic"): nothing is
# added after it.
_COMPLETE_ENDINGS = ("Oceanic", "Radio", "Control", "Center", "Centre", "Radar", "Centro", "Approach",
                     "Departure", "Information", "Area")
# Names longer than this are not something a speaker should read out.
MAX_NAME_LENGTH = 48


def parse_vatspy(dat_text: str) -> Dict[str, Tuple[str, str]]:
    """Boundary id -> (base name, country word) from VATSpy.dat. A boundary's own line (ICAO
    code equal to the boundary id) names it; otherwise the first line that uses it. The country
    word is looked up by the FIR's ICAO code, two letters, then one."""
    countries: Dict[str, str] = {}
    own: Dict[str, Tuple[str, str]] = {}       # boundary id -> (icao, name), from its own line
    firs: Dict[str, Tuple[str, str]] = {}      # from the first line that uses it
    section = ""
    for raw in dat_text.splitlines():
        line = raw.strip()
        if not line or line.startswith(";"):
            continue
        if line.startswith("["):
            section = line.upper()
            continue
        parts = [p.strip() for p in line.split("|")]
        if section == "[COUNTRIES]" and len(parts) >= 3 and parts[1]:
            countries.setdefault(parts[1].upper(), parts[2])
        elif section == "[FIRS]" and len(parts) >= 3 and parts[0] and parts[1]:
            boundary_id = parts[3] if len(parts) > 3 and parts[3] else parts[0]
            firs.setdefault(boundary_id, (parts[0].upper(), parts[1]))
            if parts[0].upper() == boundary_id.upper():
                own.setdefault(boundary_id, (parts[0].upper(), parts[1]))
    names: Dict[str, Tuple[str, str]] = {}
    for boundary_id, (icao, name) in {**firs, **own}.items():
        word = countries.get(icao[:2]) or countries.get(icao[:1]) or ""
        names[boundary_id] = (_tidy(name), word)
    return names


def _tidy(name: str) -> str:
    """'London ACC (Dover) - London' -> 'London': the part after the last ' - ' is the name the
    data uses for the unit itself; the part before describes the sector."""
    if " - " in name:
        name = name.rsplit(" - ", 1)[1]
    return " ".join(name.split())


def _with_word(base: str, word: str) -> str:
    if not base:
        return ""
    if base.split()[-1] in _COMPLETE_ENDINGS:
        return base
    return f"{base} {word}"


def position_name(facility: Optional[str], polygon_id: Optional[str],
                  centre_names: Dict[str, Tuple[str, str]],
                  approach_names: Dict[str, str]) -> Optional[str]:
    """The spoken name for a resolved position, or None when there is none to give."""
    if not polygon_id:
        return None
    name: Optional[str] = None
    if facility in ("APP", "DEP"):
        base = approach_names.get(polygon_id)
        if base:
            base = " ".join(base.split())
            if facility == "DEP" and base.endswith(" Approach"):
                base = base[: -len(" Approach")] + " Departure"
            name = base
    elif facility in ("CTR", "FSS"):
        entry = centre_names.get(polygon_id)
        if entry:
            base, word = entry
            name = _with_word(base, FSS_WORD if facility == "FSS" else (word or FALLBACK_CENTRE_WORD))
    if not name or len(name) > MAX_NAME_LENGTH:
        return None
    return name


def label(name: Optional[str], callsign: Optional[str]) -> Optional[str]:
    """What written text shows: 'Miami Center (MIA_06_CTR)', or the callsign alone."""
    if name and callsign:
        return f"{name} ({callsign})"
    return callsign or name
