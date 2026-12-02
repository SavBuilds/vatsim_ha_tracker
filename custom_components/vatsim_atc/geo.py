"""Plain-Python geometry for the VATSIM ATC tracker.

Everything the tracker needs from a geometry library, with no dependency:
great-circle distance and projection, point-in-polygon for sector boundaries,
the point where a track crosses a boundary, and outline simplification.

Polygon maths is planar in (longitude, latitude) degrees, the same model the
boundary data is drawn in. Distances and projections are spherical.
A boundary that crosses the antimeridian is not handled specially.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable, Optional, Sequence, Tuple

# Mean Earth radius (6371.0088 km) in nautical miles.
EARTH_RADIUS_NM = 3440.0695
_EDGE_EPS = 1e-12

Coord = tuple[float, float]          # (x, y) = (longitude, latitude)
Ring = tuple[Coord, ...]


def distance_nm(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in nautical miles (haversine)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_NM * math.asin(min(1.0, math.sqrt(h)))


def destination(lat: float, lon: float, bearing_deg: float, dist_nm: float) -> tuple[float, float]:
    """Point reached from (lat, lon) after dist_nm along an initial true bearing. Returns (lat, lon)."""
    d = dist_nm / EARTH_RADIUS_NM
    b, p1, l1 = math.radians(bearing_deg), math.radians(lat), math.radians(lon)
    p2 = math.asin(math.sin(p1) * math.cos(d) + math.cos(p1) * math.sin(d) * math.cos(b))
    l2 = l1 + math.atan2(math.sin(b) * math.sin(d) * math.cos(p1), math.cos(d) - math.sin(p1) * math.sin(p2))
    return math.degrees(p2), (math.degrees(l2) + 540.0) % 360.0 - 180.0


def _close(ring: Iterable[Sequence[float]]) -> Ring:
    pts = [(float(p[0]), float(p[1])) for p in ring]
    if len(pts) >= 2 and pts[0] != pts[-1]:
        pts.append(pts[0])
    return tuple(pts)


def _on_segment(x: float, y: float, ax: float, ay: float, bx: float, by: float) -> bool:
    cross = (bx - ax) * (y - ay) - (by - ay) * (x - ax)
    if abs(cross) > _EDGE_EPS * max(1.0, abs(bx - ax) + abs(by - ay)):
        return False
    return min(ax, bx) - _EDGE_EPS <= x <= max(ax, bx) + _EDGE_EPS and min(ay, by) - _EDGE_EPS <= y <= max(ay, by) + _EDGE_EPS


def ring_relation(x: float, y: float, ring: Ring) -> int:
    """1 inside, 0 on the edge, -1 outside (even-odd ray casting)."""
    inside = False
    for (ax, ay), (bx, by) in zip(ring, ring[1:]):
        if _on_segment(x, y, ax, ay, bx, by):
            return 0
        if (ay > y) != (by > y) and x < (bx - ax) * (y - ay) / (by - ay) + ax:
            inside = not inside
    return 1 if inside else -1


@dataclass(frozen=True)
class Polygon:
    exterior: Ring
    holes: tuple[Ring, ...]
    bbox: tuple[float, float, float, float]

    def covers(self, x: float, y: float) -> bool:
        """True for a point inside or on the edge (the edge of a hole included)."""
        x0, y0, x1, y1 = self.bbox
        if x1 > 180.0 and x < x0:
            x += 360.0          # an outline unwrapped past 180 (_continuous)
        if not (x0 <= x <= x1 and y0 <= y <= y1):
            return False
        rel = ring_relation(x, y, self.exterior)
        if rel <= 0:
            return rel == 0
        for hole in self.holes:
            rel = ring_relation(x, y, hole)
            if rel >= 0:
                return rel == 0
        return True


@dataclass(frozen=True)
class Boundary:
    """One or more polygons making up a sector."""
    polygons: tuple[Polygon, ...]
    bbox: tuple[float, float, float, float]

    def covers(self, x: float, y: float) -> bool:
        x0, y0, x1, y1 = self.bbox
        if not (y0 <= y <= y1 and (x0 <= x <= x1 or (x1 > 180.0 and x0 <= x + 360.0 <= x1))):
            return False
        return any(p.covers(x, y) for p in self.polygons)

    def rings(self) -> Iterable[Ring]:
        for p in self.polygons:
            yield p.exterior
            yield from p.holes


def _bbox(points: Iterable[Coord]) -> tuple[float, float, float, float]:
    xs, ys = zip(*points)
    return min(xs), min(ys), max(xs), max(ys)


def _continuous(ring: Ring) -> Ring:
    """The ring with no edge more than 180 degrees of longitude long. An outline drawn across
    the antimeridian (179.5 then -179.5) would otherwise have an edge running the long way
    round the globe, and both containment and crossings read it as the rest of the world.
    Such a ring is unwrapped to run past 180 (179.5 then 180.5); a ring that does not cross
    is unchanged (review pass 13, R65)."""
    out = [ring[0]]
    for x, y in ring[1:]:
        px = out[-1][0]
        while x - px > 180.0:
            x -= 360.0
        while px - x > 180.0:
            x += 360.0
        out.append((x, y))
    if min(p[0] for p in out) < -180.0:
        out = [(x + 360.0, y) for x, y in out]
    return tuple(out)


def _unwrapped(ring: Ring) -> Ring:
    """_continuous, unless that leaves the ring open: a ring that winds all the way round in
    longitude (one drawn round a pole) ends a revolution away from where it starts. That
    shape is not supported either way; it is kept as drawn, as before 2.0.0b18, rather than
    published unclosed (review pass 14, R70). Neither boundary source has one."""
    unwrapped = _continuous(ring)
    return unwrapped if unwrapped[0] == unwrapped[-1] else ring


def _polygon(coords: Sequence) -> Optional[Polygon]:
    if not coords:
        return None
    exterior = _unwrapped(_close(coords[0]))
    if len(exterior) < 4:
        return None
    holes = tuple(_unwrapped(h) for h in (_close(r) for r in coords[1:]) if len(h) >= 4)
    box = _bbox(exterior)
    if box[2] > 180.0:
        # A hole drawn west of the line, inside an outline now unwrapped east past 180.
        holes = tuple(tuple((x + 360.0, y) for x, y in h) if _bbox(h)[2] < box[0] else h for h in holes)
    return Polygon(exterior, holes, box)


def boundary_from_geojson(geometry: Optional[dict]) -> Optional[Boundary]:
    """Build a Boundary from a GeoJSON Polygon or MultiPolygon. None if it has no usable ring."""
    if not isinstance(geometry, dict):
        return None
    kind, coords = geometry.get("type"), geometry.get("coordinates") or []
    try:
        if kind == "Polygon":
            polys = [_polygon(coords)]
        elif kind == "MultiPolygon":
            polys = [_polygon(c) for c in coords]
        else:
            return None
    except (TypeError, ValueError, IndexError):
        return None
    polys = tuple(p for p in polys if p is not None)
    if not polys:
        return None
    boxes = [p.bbox for p in polys]
    return Boundary(polys, (min(b[0] for b in boxes), min(b[1] for b in boxes),
                            max(b[2] for b in boxes), max(b[3] for b in boxes)))


def first_crossing(boundary: Boundary, start: Coord, end: Coord) -> Optional[Coord]:
    """Where the segment start -> end first meets the boundary's outline, nearest to start. None if it does not.

    A segment whose ends are more than 180 degrees of longitude apart crosses the antimeridian:
    taken as drawn it would run the long way round the globe. Its end is unwrapped by 360 degrees
    so it runs the short way, and the boundary is tested as drawn and shifted 360 degrees each way,
    so an outline on either side of the line is met (review pass 12, R57)."""
    (px, py), (qx, qy) = start, end
    offsets: Tuple[float, ...] = (0.0,)
    if abs(qx - px) > 180.0:
        qx += -360.0 if qx > px else 360.0
        offsets = (0.0, 360.0, -360.0)
    elif boundary.bbox[2] > 180.0:
        offsets = (0.0, -360.0)     # an outline unwrapped past 180 (_continuous), met west of the line
    best: Optional[float] = None
    for offset in offsets:
        t = _first_crossing_t(boundary, px, py, qx, qy, offset)
        if t is not None and (best is None or t < best):
            best = t
    if best is None:
        return None
    x = px + best * (qx - px)
    if x > 180.0:
        x -= 360.0
    elif x < -180.0:
        x += 360.0
    return x, py + best * (qy - py)


def _first_crossing_t(boundary: Boundary, px: float, py: float, qx: float, qy: float,
                      offset: float) -> Optional[float]:
    """The smallest t in [0, 1] where start + t * (end - start) meets the outline shifted by
    offset degrees of longitude, or None."""
    rx, ry = qx - px, qy - py
    sx0, sx1, sy0, sy1 = min(px, qx), max(px, qx), min(py, qy), max(py, qy)
    bx0, by0, bx1, by1 = boundary.bbox
    if sx1 < bx0 + offset or sx0 > bx1 + offset or sy1 < by0 or sy0 > by1:
        return None
    best: Optional[float] = None
    for ring in boundary.rings():
        for (ax, ay), (bx, by) in zip(ring, ring[1:]):
            ax, bx = ax + offset, bx + offset
            if max(ax, bx) < sx0 or min(ax, bx) > sx1 or max(ay, by) < sy0 or min(ay, by) > sy1:
                continue
            ex, ey = bx - ax, by - ay
            denom = rx * ey - ry * ex
            if denom == 0.0:
                continue  # parallel: a track running along an edge has no single crossing point
            t = ((ax - px) * ey - (ay - py) * ex) / denom
            u = ((ax - px) * ry - (ay - py) * rx) / denom
            if 0.0 <= t <= 1.0 and 0.0 <= u <= 1.0 and (best is None or t < best):
                best = t
    return best


def simplify_ring(ring: Ring, tolerance: float) -> Ring:
    """Douglas-Peucker on a closed ring. Keeps at least a triangle."""
    if tolerance <= 0 or len(ring) <= 5:
        return ring
    pts = list(ring[:-1])
    # Split at the point farthest from the start so a closed ring has two open chains.
    far = max(range(len(pts)), key=lambda i: (pts[i][0] - pts[0][0]) ** 2 + (pts[i][1] - pts[0][1]) ** 2)
    keep = [False] * len(pts)
    keep[0] = keep[far] = True
    stack = [(0, far), (far, len(pts))]
    while stack:
        a, b = stack.pop()
        ax, ay = pts[a]
        bx, by = pts[b % len(pts)]
        dx, dy = bx - ax, by - ay
        norm = math.hypot(dx, dy)
        worst, index = 0.0, -1
        for i in range(a + 1, b):
            x, y = pts[i]
            d = abs(dx * (y - ay) - dy * (x - ax)) / norm if norm else math.hypot(x - ax, y - ay)
            if d > worst:
                worst, index = d, i
        if index >= 0 and worst > tolerance:
            keep[index] = True
            stack.extend(((a, index), (index, b)))
    out = [p for p, k in zip(pts, keep) if k]
    if len(out) < 3:
        return ring
    return tuple(out + [out[0]])


def boundary_to_geojson(boundary: Boundary, tolerance: float = 0.0) -> dict:
    def rings(p: Polygon) -> list:
        return [[list(c) for c in simplify_ring(r, tolerance)] for r in (p.exterior, *p.holes)]
    if len(boundary.polygons) == 1:
        return {"type": "Polygon", "coordinates": rings(boundary.polygons[0])}
    return {"type": "MultiPolygon", "coordinates": [rings(p) for p in boundary.polygons]}


def linestring_geojson(lat_lon_points: Iterable[tuple[float, float]]) -> dict:
    """GeoJSON LineString from (lat, lon) pairs. GeoJSON order is lon, lat."""
    return {"type": "LineString", "coordinates": [[lon, lat] for lat, lon in lat_lon_points]}
