"""Location resolution and radius calculations for theatre searches."""

import logging
import math
import re
from functools import lru_cache

import httpx2

# Silence per-request INFO logs from httpx2 in server logs.
logging.getLogger("httpx2").setLevel(logging.WARNING)

USER_AGENT = "MovieSeatFinder/1.0 (location lookup)"
ZIP_CODE_PATTERN = r"^\d{5}$"
EARTH_RADIUS_MILES = 3958.7613
# One thread-safe process-wide client with room for seat-map, theatre, and direct lookup requests.
HTTP_CLIENT = httpx2.Client(
    follow_redirects=True,
    limits=httpx2.Limits(max_connections=64, max_keepalive_connections=48),
)


class ZipNotFoundError(ValueError):
    pass


class NoZipCodeError(ValueError):
    pass


class UpstreamDataError(Exception):
    pass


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
    """Look up a ZIP's city/state label and coordinates."""
    response = HTTP_CLIENT.get(
        f"https://api.zippopotam.us/us/{zip_code}",
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        timeout=20,
    )
    if response.status_code == 404:
        raise ZipNotFoundError("We couldn't find that ZIP code. Check it and try again.")
    response.raise_for_status()
    data = response.json()
    place = data["places"][0]
    try:
        lat = float(place["latitude"])
        lon = float(place["longitude"])
    except ValueError as error:
        raise UpstreamDataError("Malformed ZIP coordinates") from error
    return {
        "label": f"{place['place name']}, {place['state abbreviation']} {data['post code']}",
        "lat": lat,
        "lon": lon,
    }


def reverse_geocode_zip(lat, lon):
    """Find a ZIP for Fandango's ZIP-only API.

    Nominatim allows 1 request/second, so lookups are cached per ~100 m. Zoom 16
    is used because city-level results often omit the postcode.
    """
    return _reverse_geocode_zip_cached(round(lat, 3), round(lon, 3))


@lru_cache(maxsize=512)
def _reverse_geocode_zip_cached(lat, lon):
    response = HTTP_CLIENT.get(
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
    if (lat is None) != (lon is None):
        raise ValueError("Provide both latitude and longitude, or a 5 digit US ZIP code.")
    if lat is not None:
        origin = (lat, lon)
        return reverse_geocode_zip(*origin), origin, "your current location"
    if not re.fullmatch(ZIP_CODE_PATTERN, zip_code):
        raise ValueError("Enter a valid 5 digit US ZIP code or use your location.")
    zip_location = geocode_zip(zip_code)
    return zip_code, (zip_location["lat"], zip_location["lon"]), zip_location["label"]


def filter_theatres_within_radius(theatres, origin_lat, origin_lon, radius):
    filtered = []
    for theatre in theatres:
        exact_distance = distance_miles(
            origin_lat, origin_lon, theatre["latitude"], theatre["longitude"]
        )
        if exact_distance <= radius:
            filtered.append({**theatre, "distanceMiles": exact_distance})
    return sorted(filtered, key=lambda item: item["distanceMiles"])
