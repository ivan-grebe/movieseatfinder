"""Fandango upstream client: cached theatre/seat-map fetches and showtime normalization."""

import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache, wraps
from urllib.parse import quote, urlsplit

import httpx2
from cachetools import TLRUCache, cached

from .location import HTTP_CLIENT, UpstreamDataError, filter_theatres_within_radius

FANDANGO_USER_AGENT = "Mozilla/5.0 MovieSeatFinder/1.0"
FANDANGO_ORIGIN = "https://www.fandango.com"
FANDANGO_POSTER_PREFIX = "https://images.fandango.com/"
# Fandango payloads are untyped JSON, so a missing or reshaped field surfaces as one of these.
UPSTREAM_ERRORS = (
    httpx2.HTTPError,
    httpx2.InvalidURL,
    json.JSONDecodeError,
    UnicodeDecodeError,
    UpstreamDataError,
    KeyError,
    AttributeError,
    TypeError,
)

CACHE_SECONDS = 300
# Long enough for callers already waiting on a failed fetch to share its error.
FAILURE_CACHE_SECONDS = 2
THEATRE_FETCH_POOL = ThreadPoolExecutor(max_workers=16)


class UpstreamFailure:
    def __init__(self, error):
        self.error = error


def upstream_cache(maxsize):
    """Cache upstream payloads for five minutes; concurrent calls for one key share a fetch.

    A failed fetch is shared too, so callers queued behind it fail together instead of each
    retrying in turn. `uncached` fetches without the cache.
    """
    condition = threading.Condition()
    cache = TLRUCache(
        maxsize=maxsize,
        ttu=lambda _key, value, now: (
            now + (FAILURE_CACHE_SECONDS if isinstance(value, UpstreamFailure) else CACHE_SECONDS)
        ),
    )

    def decorate(fetch):
        @cached(cache, lock=condition, condition=condition)
        def shared(*args):
            try:
                return fetch(*args)
            except UPSTREAM_ERRORS as error:
                return UpstreamFailure(error)

        @wraps(fetch)
        def call(*args):
            result = shared(*args)
            if isinstance(result, UpstreamFailure):
                raise result.error
            return result

        call.cache_clear = shared.cache_clear
        call.uncached = fetch
        return call

    return decorate


def fandango_json(path, params=None, referer="https://www.fandango.com/movie-theaters"):
    response = HTTP_CLIENT.get(
        f"{FANDANGO_ORIGIN}{path}",
        params=params,
        headers={
            "User-Agent": FANDANGO_USER_AGENT,
            "Accept": "application/json",
            "Referer": referer,
            "X-Requested-With": "XMLHttpRequest",
        },
        timeout=30,
    )
    response.raise_for_status()
    return response.json()


def safe_fandango_url(value):
    try:
        parts = urlsplit(value)
    except ValueError:
        return ""
    if parts.scheme != "https":
        return ""
    if parts.netloc not in {"www.fandango.com", "tickets.fandango.com"}:
        return ""
    return value


def safe_poster_url(value):
    return value if value.startswith(FANDANGO_POSTER_PREFIX) else ""


def clean_title(value):
    return re.sub(r"\s+", " ", value).strip()


def normalized_text(value):
    return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()


def movie_matches(title, query):
    return normalized_text(title) == normalized_text(query)


FORMAT_LABEL_ALIASES = {
    "35 mm": "35mm",
    "35 mm film": "35mm",
    "35 mm presentation": "35mm",
    "35mm": "35mm",
    "35mm film": "35mm",
    "35mm presentation": "35mm",
    "70 mm": "70mm",
    "70 mm film": "70mm",
    "70 mm presentation": "70mm",
    "70mm": "70mm",
    "70mm film": "70mm",
    "70mm presentation": "70mm",
    "3d": "3D",
    "4dx": "4DX",
    "d box": "D-BOX",
    "dbox": "D-BOX",
    "dolby": "Dolby Cinema",
    "dolby atmos": "Dolby Atmos",
    "dolby cinema": "Dolby Cinema",
    "dolby cinema amc": "Dolby Cinema",
    "dolby cinema at amc": "Dolby Cinema",
    "imax": "IMAX",
    "imax 70": "IMAX 70mm",
    "imax70": "IMAX 70mm",
    "imax 70 mm": "IMAX 70mm",
    "imax 70mm": "IMAX 70mm",
    "imax 70 mm film": "IMAX 70mm",
    "imax 70mm film": "IMAX 70mm",
    "imax laser": "IMAX with Laser",
    "imax with laser": "IMAX with Laser",
    "prime at amc": "PRIME at AMC",
    "reald 3d": "RealD 3D",
    "rpx": "RPX",
    "screenx": "ScreenX",
    "xl at amc": "XL at AMC",
}


def canonical_format_label(value):
    """Map alias format names (like "IMAX 70") to one standard label."""
    cleaned = clean_title(value)
    return FORMAT_LABEL_ALIASES.get(normalized_text(cleaned), cleaned)


@lru_cache(maxsize=256)
def requested_format_names(requested):
    return frozenset(
        normalized_text(canonical_format_label(value)) for value in requested.split(",")
    )


def format_matches(format_name, requested):
    if requested == "any":
        return True
    return normalized_text(canonical_format_label(format_name)) in requested_format_names(requested)


GENERIC_FORMAT_NAMES = {"format", "premium format", "standard"}
FORMAT_AMENITY_TERMS = (
    "imax",
    "dolby",
    "4dx",
    "screenx",
    "rpx",
    "prime",
    "xl",
    "d box",
    "reald",
    "3d",
    "35mm",
    "70mm",
)
FORMAT_AMENITY_PATTERN = re.compile(
    r"\b(?:" + "|".join(re.escape(term) for term in FORMAT_AMENITY_TERMS) + r")\b"
)
FORMAT_PRIORITY = (
    "dolby cinema",
    "4dx",
    "screenx",
    "rpx",
    "prime at amc",
    "xl at amc",
    "d box",
    "reald 3d",
    "70mm",
    "35mm",
    "3d",
    "dolby atmos",
)


def group_amenity_names(group):
    return [clean_title(item["name"]) for item in group["amenities"]]


def _group_format_context(format_header, group, amenity_text=None):
    """Extract format labels shared by all showtimes in an amenity group."""
    if amenity_text is None:
        amenity_text = clean_title(group["amenityString"])
    amenity_names = [part.strip() for part in amenity_text.split(",")]
    amenity_names.extend(group_amenity_names(group))
    header_label = canonical_format_label(format_header)
    base_labels = {normalized_text(header_label): header_label}
    fallback_amenity = ""
    for name in amenity_names:
        label = canonical_format_label(name)
        normalized = normalized_text(label)
        base_labels[normalized] = label
        if not fallback_amenity and FORMAT_AMENITY_PATTERN.search(normalized):
            fallback_amenity = label
    return header_label, base_labels, fallback_amenity


def showtime_format(format_header, group, showtime, _group_context=None):
    """Resolve Fandango's overlapping format fields to one public label."""
    header_label, base_labels, fallback_amenity = (
        _group_context
        if _group_context is not None
        else _group_format_context(format_header, group)
    )
    showtime_labels = [
        canonical_format_label(item["filterName"]) for item in showtime["filmFormat"]
    ]
    labels_by_name = {
        **{normalized_text(label): label for label in showtime_labels},
        **base_labels,
    }
    if "imax 70mm" in labels_by_name:
        return "IMAX 70mm"

    has_imax = any(name == "imax" or name.startswith("imax ") for name in labels_by_name)
    if "imax with laser" in labels_by_name:
        return "IMAX with Laser"
    if has_imax:
        return "IMAX"

    for preferred in FORMAT_PRIORITY:
        if preferred in labels_by_name:
            return labels_by_name[preferred]

    for label in showtime_labels:
        if normalized_text(label) not in GENERIC_FORMAT_NAMES:
            return label

    if fallback_amenity:
        return fallback_amenity

    return header_label


def amenity_groups(movie):
    """Yield (format header, amenity group) for every reserved-seating showtime group of a movie.

    General-admission showtimes have no seat map: Fandango rejects seat-map requests for them.
    """
    for variant in movie["variants"]:
        format_name = clean_title(variant["filmFormatHeader"])
        for group in variant["amenityGroups"]:
            if "Reserved seating" in group_amenity_names(group):
                yield format_name, group


def fandango_theatres(zip_code, radius, origin, show_date=None):
    """Theatres within radius of origin, nearest first.

    Fandango only searches by ZIP, so this over-fetches around the ZIP and
    filters to the exact circle locally. The normalized payload is cached without
    the origin so nearby searches share it.
    """
    fetch_radius = min(max(radius * 2, 25), 100)
    theatres = _fetch_fandango_theatres(zip_code, fetch_radius, show_date)
    return filter_theatres_within_radius(theatres, origin[0], origin[1], radius)


def fandango_theatres_by_date(zip_code, radius, dates, origin):
    if len(dates) == 1:
        return {dates[0]: fandango_theatres(zip_code, radius, origin, dates[0])}
    futures = [
        THEATRE_FETCH_POOL.submit(fandango_theatres, zip_code, radius, origin, show_date)
        for show_date in dates
    ]
    try:
        return {
            show_date: future.result() for show_date, future in zip(dates, futures, strict=True)
        }
    except BaseException:
        for future in futures:
            future.cancel()
        raise


@upstream_cache(maxsize=240)
def _fetch_fandango_theatres(zip_code, radius, show_date):
    radius_value = int(radius) if float(radius).is_integer() else radius
    params = {"zipCode": zip_code, "radius": radius_value, "limit": 100}
    if show_date:
        params["date"] = show_date
    data = fandango_json("/napi/theaterswithshowtimes", params)
    theatres = []
    # With no theatres near the ZIP, Fandango sends an error payload without a theaters key.
    for theatre in data.get("theaters", []):
        movies = [
            normalized
            for movie in theatre.get("movies", [])
            if (normalized := normalize_movie(movie)) is not None
        ]
        theatres.append(
            {
                "name": theatre["name"],
                "address": theatre["fullAddress"],
                "latitude": theatre["geo"]["latitude"],
                "longitude": theatre["geo"]["longitude"],
                "movies": movies,
            }
        )
    return theatres


def format_runtime(total):
    if total <= 0:
        return ""
    hours, mins = divmod(total, 60)
    if hours and mins:
        return f"{hours}h {mins}m"
    return f"{hours}h" if hours else f"{mins}m"


def format_rating(rating):
    return {"PG13": "PG-13", "NC17": "NC-17"}.get(rating, rating)


def movie_meta(movie):
    return {
        "poster": safe_poster_url(movie["poster"]["size"]["300"]),
        "rating": format_rating(movie["rating"]),
        "runtime": format_runtime(movie["runtime"]),
        "genres": movie["genres"][:2],
    }


def display_showtime_time(value):
    hour, minute = (int(part) for part in value.split(":", 1))
    suffix = "AM" if hour < 12 else "PM"
    hour = hour % 12 or 12
    return f"{hour}:{minute:02d} {suffix}"


def normalize_movie(movie):
    title = clean_title(movie["title"])
    meta = movie_meta(movie)
    formats = set()
    seen_showtimes = set()
    showtimes = []
    for format_name, group in amenity_groups(movie):
        amenity_text = clean_title(group["amenityString"])
        group_context = _group_format_context(format_name, group, amenity_text)
        for showtime in group["showtimes"]:
            if showtime["type"] != "available" or showtime["expired"]:
                continue
            hash_code = showtime["showtimeHashCode"]
            if hash_code in seen_showtimes:
                continue
            seen_showtimes.add(hash_code)
            resolved_format = showtime_format(format_name, group, showtime, group_context)
            formats.add(resolved_format)
            try:
                show_date, show_time = showtime["ticketingDate"].split("+", 1)
                display_time = display_showtime_time(show_time)
            except ValueError as error:
                raise UpstreamDataError("Malformed Fandango showtime timestamp") from error
            showtimes.append(
                {
                    "movieTitle": title,
                    "date": show_date,
                    "time": show_time,
                    "displayTime": display_time,
                    "format": resolved_format,
                    "amenities": amenity_text,
                    "showtimeHashCode": hash_code,
                    "ticketUrl": safe_fandango_url(showtime["ticketingJumpPageURL"]),
                    **meta,
                }
            )
    if not showtimes:
        return None
    return {
        "title": title,
        "formats": sorted(formats),
        "showtimes": showtimes,
    }


@upstream_cache(maxsize=200)
def seat_map(showtime_hash):
    """A showtime's seat map. General-admission and sold-out showtimes, and auditoriums Fandango
    has no map for, have none; a few theatres list general-admission showtimes as reserved."""
    try:
        return fandango_json(
            f"/napi/seatMap/{quote(showtime_hash, safe='')}",
            referer="https://www.fandango.com/",
        )
    except httpx2.HTTPStatusError as error:
        response = error.response
        if response.status_code in {404, 410} or "GeneralAdmissionShowtimeError" in response.text:
            return {"seats": []}
        raise
