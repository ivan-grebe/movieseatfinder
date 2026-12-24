"""Location resolution and radius calculations for theatre searches."""

import math
import re
import threading
from functools import lru_cache

import requests

USER_AGENT = "MovieSeatFinder/1.0 (location lookup)"
ZIP_CODE_PATTERN = r"^\d{5}$"
EARTH_RADIUS_MILES = 3958.7613
_HTTP_LOCAL = threading.local()


class ZipNotFoundError(ValueError):
    """The supplied five-digit ZIP does not identify a US location."""


class NoZipCodeError(ValueError):
    """The supplied coordinates do not resolve to a US ZIP code."""


def http_session():
    """Return a thread-local requests.Session for safe connection reuse across worker pools."""
    session = getattr(_HTTP_LOCAL, "session", None)
    if session is None:
        session = requests.Session()
        session.mount("https://", requests.adapters.HTTPAdapter(pool_maxsize=16))
        _HTTP_LOCAL.session = session
    return session


def distance_miles(lat1, lon1, lat2, lon2):
    """Great-circle distance in miles between two WGS-84 coordinates (haversine)."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)
    sin_phi = math.sin(d_phi / 2)
    sin_lambda = math.sin(d_lambda / 2)
    a = sin_phi * sin_phi + math.cos(phi1) * math.cos(phi2) * sin_lambda * sin_lambda
    return 2 * EARTH_RADIUS_MILES * math.asin(min(1.0, math.sqrt(a)))


@lru_cache(maxsize=512)
def geocode_zip(zip_code):
    """Resolve stable ZIP metadata once per process instead of once per MCP step."""
    response = http_session().get(
        f"https://api.zippopotam.us/us/{zip_code}",
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        timeout=20,
    )
    if response.status_code == 404:
        raise ZipNotFoundError("We couldn't find that ZIP code. Check it and try again.")
    response.raise_for_status()
    data = response.json()
    place = data["places"][0]
    return {
        "label": f"{place['place name']}, {place['state abbreviation']} {data['post code']}",
        "lat": float(place["latitude"]),
        "lon": float(place["longitude"]),
    }


def reverse_geocode_zip(lat, lon):
    """Find a ZIP for Fandango's ZIP-only API.

    Nominatim allows 1 request/second, so lookups are cached per ~100 m. Zoom 16
    is used because city-level results often omit the postcode.
    """
    return _reverse_geocode_zip_cached(round(lat, 3), round(lon, 3))


@lru_cache(maxsize=512)
def _reverse_geocode_zip_cached(lat, lon):
    response = http_session().get(
        "https://nominatim.openstreetmap.org/reverse",
        params={"format": "jsonv2", "lat": lat, "lon": lon, "zoom": 16},
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        timeout=10,
    )
    response.raise_for_status()
    address = response.json().get("address")
    postcode = address.get("postcode", "") if isinstance(address, dict) else ""
    zip_code = postcode[:5] if isinstance(postcode, str) else ""
    if not re.fullmatch(ZIP_CODE_PATTERN, zip_code):
        raise NoZipCodeError(
            "We couldn't determine a ZIP code for your location. Enter a ZIP code instead."
        )
    return zip_code


def resolve_search_location(zip_code, lat, lon):
    """Use opt-in browser coordinates, otherwise use the ZIP centroid."""
    if lat is not None:
        origin = (lat, lon)
        return reverse_geocode_zip(*origin), origin, "your current location"
    if not re.fullmatch(ZIP_CODE_PATTERN, zip_code):
        raise ValueError("Enter a valid 5 digit US ZIP code or use your location.")
    zip_location = geocode_zip(zip_code)
    return zip_code, (zip_location["lat"], zip_location["lon"]), zip_location["label"]


def filter_theatres_within_radius(theatres, origin_lat, origin_lon, radius):
    """Return only theatres whose coordinates are inside the requested circle."""
    filtered = []
    for theatre in theatres:
        exact_distance = distance_miles(
            origin_lat, origin_lon, theatre["latitude"], theatre["longitude"]
        )
        if exact_distance <= radius:
            filtered.append({**theatre, "distanceMiles": exact_distance})
    return sorted(filtered, key=lambda item: item["distanceMiles"])
