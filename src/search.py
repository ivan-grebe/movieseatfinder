"""Framework-free showtime discovery, seat-map searching, and share-link refresh."""

import logging
import sys
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from itertools import islice
from typing import Annotated, Literal

from pydantic import StringConstraints

from .fandango import (
    UPSTREAM_ERRORS,
    fandango_theatres,
    fandango_theatres_by_date,
    format_matches,
    movie_matches,
    normalized_text,
    safe_fandango_url,
    safe_poster_url,
    seat_map,
)
from .location import NoZipCodeError, ZipNotFoundError, resolve_search_location
from .seat_matching import GRID_CELL_COUNT, MAX_ADJACENT_SEATS, parse_seat_grid, seat_map_match
from .share_links import decode_share_link

PUBLIC_SITE_URL = "https://movieseatfinder.com"
# A search checks at most this many seat maps, so one search can't flood Fandango or outrun the
# function timeout.
SEAT_MAP_LIMIT = 150
MAX_DATE_RANGE_DAYS = 14
MAX_DAYS_AHEAD = 180
# Hawaii Standard Time (UTC-10) so no U.S. state is locked out of today's evening showtimes.
US_TIMEZONE = timezone(timedelta(hours=-10))
MAX_TEXT_PARAM_LENGTH = 120
# Longest valid grid is all 225 cells formatted as "14:14," (~1350 chars).
MAX_SEAT_GRID_LENGTH = GRID_CELL_COUNT * 6
MAX_RADIUS_MILES = 100

ShortText = Annotated[
    str,
    StringConstraints(strip_whitespace=True, max_length=MAX_TEXT_PARAM_LENGTH),
]
RequiredShortText = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=MAX_TEXT_PARAM_LENGTH,
    ),
]
TimeText = Annotated[
    str,
    StringConstraints(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$"),
]
SeatGridText = Annotated[str, StringConstraints(max_length=MAX_SEAT_GRID_LENGTH)]
SearchSort = Literal["earliest", "latest", "nearest"]

LOGGER = logging.getLogger("movieseatfinder")
LOGGER.addHandler(logging.StreamHandler(sys.stdout))
LOGGER.setLevel(logging.INFO)
LOGGER.propagate = False


class SearchError(Exception):
    """Error with a user-facing message, returned as HTTP JSON or an MCP ToolError."""

    status_code = 400

    def __init__(self, message, *, code=None):
        super().__init__(message)
        self.message = message
        self.code = code


class InputError(SearchError):
    status_code = 400


class NotFoundError(SearchError):
    status_code = 404


class UpstreamUnavailableError(SearchError):
    status_code = 502


@dataclass(frozen=True)
class Area:
    """Where and when to look.

    No `start_date` means today in the US; no `end_date` means just the start date. Theatre
    names match exactly in any case, and empty means every theatre. `theatre_query` is a
    case-insensitive substring of a theatre's name (MCP only).
    """

    radius: float
    zip_code: str = ""
    start_date: date | None = None
    end_date: date | None = None
    included_theatres: tuple[str, ...] = ()
    excluded_theatres: tuple[str, ...] = ()
    lat: float | None = None
    lon: float | None = None
    theatre_query: str = ""


@dataclass(frozen=True)
class ResolvedArea:
    """An `Area` with its dates validated and its location looked up.

    `zip_code` is the ZIP searched: the one given, or the one nearest `lat`/`lon`. `origin` is
    the (lat, lon) distances are measured from, and `dates` are ISO dates, start to end.
    """

    area: Area
    zip_code: str
    origin: tuple[float, float]
    place: str
    dates: list[str]


@dataclass(frozen=True)
class Search:
    """One showtime and seat search.

    Times are 24-hour "HH:MM". `seat_grid` is the site's "row:column,..." cells; empty means
    anywhere.
    """

    area: Area
    movie: str
    requested_format: str = "any"
    start_time: str = "00:00"
    end_time: str = "23:59"
    adjacent_seats: int = 1
    seat_grid: str = ""
    exclude_accessible: bool = True
    sort: str = "earliest"


@contextmanager
def upstream_errors(upstream_message):
    """Log upstream failures as UpstreamUnavailableError and map ValueError to InputError."""
    try:
        yield
    except SearchError:
        raise
    except UPSTREAM_ERRORS as error:
        LOGGER.warning("Upstream error: %s: %r", upstream_message, error)
        raise UpstreamUnavailableError(f"{upstream_message}. Please try again.") from error
    except ValueError as error:
        raise InputError(str(error)) from error


def us_today():
    return datetime.now(US_TIMEZONE).date()


def date_range(start, end):
    today = us_today()
    if start < today:
        raise ValueError(f"{start.isoformat()} has already passed; today is {today.isoformat()}.")
    if end > today + timedelta(days=MAX_DAYS_AHEAD):
        raise ValueError(f"Dates must be within {MAX_DAYS_AHEAD} days from today.")
    if end < start:
        raise ValueError("End date must be on or after start date.")
    if (end - start).days > MAX_DATE_RANGE_DAYS:
        raise ValueError(f"End date must be within {MAX_DATE_RANGE_DAYS} days of the start date.")
    return [
        (start + timedelta(days=offset)).isoformat() for offset in range((end - start).days + 1)
    ]


def search_sort_key(distance, show_date, show_time, theatre_name, sort_order):
    chronology = int(show_date.replace("-", "") + show_time.replace(":", ""))
    if sort_order == "nearest":
        return (distance, chronology, theatre_name)
    if sort_order == "latest":
        return (-chronology, distance, theatre_name)
    return (chronology, distance, theatre_name)


def resolve_location(zip_code, lat, lon):
    """Resolve a location, tagging errors with code="location"."""
    try:
        return resolve_search_location(zip_code, lat, lon)
    except (ZipNotFoundError, NoZipCodeError, ValueError) as error:
        raise InputError(str(error), code="location") from error
    except UPSTREAM_ERRORS as error:
        LOGGER.warning("Upstream error: Location lookup failed: %r", error)
        message = (
            "Location lookup is temporarily unavailable. Try again or enter a ZIP code."
            if lat is not None
            else "ZIP lookup is temporarily unavailable. Try again."
        )
        raise UpstreamUnavailableError(message, code="location") from error


def resolve_area(area):
    start = area.start_date or us_today()
    dates = date_range(start, area.end_date or start)
    zip_code, origin, place = resolve_location(area.zip_code, area.lat, area.lon)
    return ResolvedArea(area=area, zip_code=zip_code, origin=origin, place=place, dates=dates)


def dated_theatres(resolved):
    """Yield (date, theatre) pairs for every date in the area, filtered by theatre name."""
    area = resolved.area
    theatres_by_date = fandango_theatres_by_date(
        resolved.zip_code, area.radius, resolved.dates, resolved.origin
    )
    theatre_query = area.theatre_query.lower()
    included_names = {name.lower() for name in area.included_theatres}
    excluded_names = {name.lower() for name in area.excluded_theatres}
    for show_date in resolved.dates:
        for theatre in theatres_by_date[show_date]:
            name = theatre["name"].lower()
            if theatre_query and theatre_query not in name:
                continue
            if (included_names and name not in included_names) or name in excluded_names:
                continue
            yield show_date, theatre


def available_theatres(zip_code, radius, lat=None, lon=None):
    with upstream_errors("Could not load real theatre data"):
        search_zip, origin, _ = resolve_location(zip_code, lat, lon)
        theatres = fandango_theatres(search_zip, radius, origin)
    return [{"name": theatre["name"]} for theatre in theatres]


def available_movies(area):
    with upstream_errors("Could not load real movie data"):
        resolved = resolve_area(area)
        allowed_dates = set(resolved.dates)
        seen = set()
        movies = []
        for _, theatre in dated_theatres(resolved):
            for movie in theatre["movies"]:
                if not any(showtime["date"] in allowed_dates for showtime in movie["showtimes"]):
                    continue
                title = movie["title"]
                key = normalized_text(title)
                if key in seen:
                    continue
                seen.add(key)
                movies.append({"title": title})
    return sorted(movies, key=lambda movie: movie["title"])


def available_formats(area, movie_query):
    with upstream_errors("Could not load real format data"):
        resolved = resolve_area(area)
        allowed_dates = set(resolved.dates)
        formats = set()
        for _, theatre in dated_theatres(resolved):
            for movie in theatre["movies"]:
                if not movie_matches(movie["title"], movie_query):
                    continue
                for showtime in movie["showtimes"]:
                    if showtime["date"] in allowed_dates:
                        formats.add(showtime["format"])
    return sorted(formats)


def location_movie_info(area, movie_query="", format_query=""):
    """Collect theatres, movies, and formats for the MCP discovery tool."""
    with upstream_errors("Could not load real theatre and movie data"):
        resolved = resolve_area(area)
        allowed_dates = set(resolved.dates)
        theatres = {}
        movies = {}

        for _, theatre_item in dated_theatres(resolved):
            theatre_name = theatre_item["name"]
            theatre_key = normalized_text(theatre_name)
            canonical_theatre = theatres.setdefault(
                theatre_key,
                {"name": theatre_name, "distanceMiles": theatre_item["distanceMiles"]},
            )["name"]
            for movie in theatre_item["movies"]:
                in_range = [
                    showtime for showtime in movie["showtimes"] if showtime["date"] in allowed_dates
                ]
                if not in_range:
                    continue
                title = movie["title"]
                movie_info = movies.setdefault(
                    normalized_text(title),
                    {
                        "title": title,
                        "dates": set(),
                        "formats": set(),
                        "formatTheatres": {},
                        "theatres": set(),
                    },
                )
                movie_info["theatres"].add(canonical_theatre)
                for showtime in in_range:
                    movie_info["dates"].add(showtime["date"])
                    format_label = showtime["format"]
                    movie_info["formats"].add(format_label)
                    movie_info["formatTheatres"].setdefault(format_label, set()).add(
                        canonical_theatre
                    )

    movie_needle = normalized_text(movie_query)
    format_needle = normalized_text(format_query)
    filtered_movies = []
    relevant_theatres = set()
    for movie in movies.values():
        if movie_needle and movie_needle not in normalized_text(movie["title"]):
            continue
        formats = sorted(
            value
            for value in movie["formats"]
            if not format_needle
            or format_matches(value, format_query)
            or format_needle in normalized_text(value)
        )
        if format_needle and not formats:
            continue
        movie_theatres = movie["theatres"]
        if format_needle:
            movie_theatres = set().union(*(movie["formatTheatres"][value] for value in formats))
        relevant_theatres.update(movie_theatres)
        filtered_movies.append(
            {
                "title": movie["title"],
                "dates": sorted(movie["dates"]),
                "formats": formats,
                "theatres": sorted(movie_theatres),
            }
        )

    return {
        "place": resolved.place,
        "startDate": resolved.dates[0],
        "endDate": resolved.dates[-1],
        "theatres": sorted(
            (
                item
                for item in theatres.values()
                if not (movie_needle or format_needle) or item["name"] in relevant_theatres
            ),
            key=lambda item: (item["distanceMiles"], item["name"]),
        ),
        "movies": sorted(filtered_movies, key=lambda movie: movie["title"]),
    }


def collect_candidate_showtimes(resolved, search):
    """Gather unique (theatre, showtime) pairs that pass every non-seat filter."""
    allowed_dates = set(resolved.dates)
    seen_showtimes = set()
    candidates = []
    for _, theatre in dated_theatres(resolved):
        for movie in theatre["movies"]:
            if not movie_matches(movie["title"], search.movie):
                continue
            for showtime in movie["showtimes"]:
                if showtime["date"] not in allowed_dates:
                    continue
                hash_code = showtime["showtimeHashCode"]
                if hash_code in seen_showtimes:
                    continue
                if not format_matches(showtime["format"], search.requested_format):
                    continue
                if showtime["time"] < search.start_time or showtime["time"] > search.end_time:
                    continue
                seen_showtimes.add(hash_code)
                candidates.append((theatre, showtime))
    return candidates


# Seat-map checks from every search share one pool, so concurrent searches can't each start
# their own threads; each search keeps SEAT_MAP_WINDOW of its checks in flight.
SEAT_MAP_POOL = ThreadPoolExecutor(max_workers=32)
SEAT_MAP_WINDOW = 12
MAX_BUFFERED_CHECKS = SEAT_MAP_WINDOW * 2
SEAT_MAP_FAILED = object()


class SeatCheck:
    """Checks one showtime's seat map; returns a match dict, None, or SEAT_MAP_FAILED."""

    def __init__(self, adjacent_seats, selected_cells, exclude_accessible, *, include_layout=True):
        self.adjacent_seats = adjacent_seats
        self.selected_cells = selected_cells
        self.exclude_accessible = exclude_accessible
        self.include_layout = include_layout

    def __call__(self, candidate):
        theatre_item, showtime = candidate
        try:
            seat_match = seat_map_match(
                seat_map(showtime["showtimeHashCode"]),
                self.adjacent_seats,
                self.selected_cells,
                self.exclude_accessible,
                include_layout=self.include_layout,
            )
        except UPSTREAM_ERRORS:
            return SEAT_MAP_FAILED
        if not seat_match:
            return None
        return {
            "theatre": {
                "name": theatre_item["name"],
                "address": theatre_item["address"],
                "distanceMiles": theatre_item["distanceMiles"],
            },
            "movieTitle": showtime["movieTitle"],
            "date": showtime["date"],
            "time": showtime["time"],
            "displayTime": showtime["displayTime"],
            "format": showtime["format"],
            "amenities": showtime["amenities"],
            "ticketUrl": safe_fandango_url(showtime["ticketUrl"]),
            "poster": safe_poster_url(showtime["poster"]),
            "rating": showtime["rating"],
            "runtime": showtime["runtime"],
            "genres": showtime["genres"],
            "seatMap": seat_match,
            "showtimeHashCode": showtime["showtimeHashCode"],
        }


def checked_candidates(candidates, check):
    """Seat-check candidates in parallel, yielding (match or None, checked, failed) in candidate
    order, where the counts cover exactly the candidates yielded so far.

    Completed futures immediately free a slot for the next candidate (up to a bounded buffer),
    so one slow seat map doesn't stall the rest of the window. Candidates must be pre-sorted,
    so stopping early never skips a better match.
    """
    remaining = enumerate(candidates)
    in_flight = {}
    ready = {}
    next_index = 0
    checked = 0
    failed = 0

    def refill():
        while (
            len(in_flight) < SEAT_MAP_WINDOW
            and len(in_flight) + len(ready) < MAX_BUFFERED_CHECKS
            and (next_item := next(remaining, None)) is not None
        ):
            index, item = next_item
            in_flight[SEAT_MAP_POOL.submit(check, item)] = index

    for index, item in islice(remaining, SEAT_MAP_WINDOW):
        in_flight[SEAT_MAP_POOL.submit(check, item)] = index

    try:
        while in_flight:
            done, _ = wait(in_flight, return_when=FIRST_COMPLETED)
            for future in done:
                ready[in_flight.pop(future)] = future.result()

            refill()

            while next_index in ready:
                match = ready.pop(next_index)
                next_index += 1
                checked += 1
                if match is SEAT_MAP_FAILED:
                    failed += 1
                    match = None
                yield match, checked, failed

            refill()
    finally:
        # A caller that stops early shouldn't keep queued checks it no longer needs.
        for future in in_flight:
            future.cancel()


def prepare_search(search, *, include_layout=True):
    """Validate a search and return its ZIP, its candidates in result order, and its seat check."""
    if search.start_time > search.end_time:
        raise ValueError("Latest time must be on or after earliest time.")
    selected_cells = parse_seat_grid(search.seat_grid)
    resolved = resolve_area(search.area)
    candidates = collect_candidate_showtimes(resolved, search)
    candidates.sort(
        key=lambda candidate: search_sort_key(
            candidate[0]["distanceMiles"],
            candidate[1]["date"],
            candidate[1]["time"],
            candidate[0]["name"],
            search.sort,
        )
    )
    check = SeatCheck(
        search.adjacent_seats,
        selected_cells,
        search.exclude_accessible,
        include_layout=include_layout,
    )
    return resolved.zip_code, candidates, check


def find_seat_matches(search, page_size, page=1, *, include_layout=True):
    """Run the live showtime and seat-map search for one page of results, checking at most
    SEAT_MAP_LIMIT seat maps."""
    page_start = (page - 1) * page_size
    page_end = page_start + page_size
    with upstream_errors("Could not search real showtimes/seats"):
        search_zip, candidates, check = prepare_search(search, include_layout=include_layout)
        matches = []
        checked_seat_maps = 0
        failed_seat_maps = 0
        with closing(checked_candidates(candidates[:SEAT_MAP_LIMIT], check)) as checks:
            for match, checked_seat_maps, failed_seat_maps in checks:
                if match:
                    matches.append(match)
                    if len(matches) > page_end:
                        break

    if failed_seat_maps and failed_seat_maps == checked_seat_maps:
        raise UpstreamUnavailableError("Seat availability could not be checked. Please try again.")
    return {
        "matches": matches[page_start:page_end],
        "zipCode": search_zip,
        "page": page,
        "pageSize": page_size,
        "hasPreviousPage": page > 1,
        "hasNextPage": len(matches) > page_end,
        "checkedShowtimes": len(candidates),
        "checkedSeatMaps": checked_seat_maps,
        "failedSeatMaps": failed_seat_maps,
        "capped": len(matches) <= page_end and len(candidates) > SEAT_MAP_LIMIT,
        "accessibleSeatsExcluded": check.exclude_accessible,
    }


def load_shared_showtime(token, *, require_match=False):
    """Decode a share link, refresh its live seat map, and return (shared, seat_match)."""
    with upstream_errors("Could not refresh this showtime’s seat map"):
        shared = decode_share_link(token)
        selected_cells = parse_seat_grid(shared.seat_grid)
        raw_map = seat_map.uncached(shared.showtime)
        if not raw_map["seats"]:
            raise NotFoundError("This showtime’s seat map is no longer available.")
        seat_match = seat_map_match(
            raw_map,
            shared.adjacent_seats,
            selected_cells,
            shared.exclude_accessible,
            require_match=require_match,
        )
    if not seat_match:
        raise NotFoundError(
            "Those seats are no longer available for that showtime. Run find_movie_seats again."
        )
    return shared, seat_match


__all__ = [
    "Area",
    "InputError",
    "LOGGER",
    "MAX_ADJACENT_SEATS",
    "MAX_DATE_RANGE_DAYS",
    "MAX_DAYS_AHEAD",
    "MAX_RADIUS_MILES",
    "MAX_SEAT_GRID_LENGTH",
    "MAX_TEXT_PARAM_LENGTH",
    "NotFoundError",
    "PUBLIC_SITE_URL",
    "RequiredShortText",
    "ResolvedArea",
    "SEAT_MAP_FAILED",
    "SEAT_MAP_LIMIT",
    "Search",
    "SearchError",
    "SearchSort",
    "SeatCheck",
    "SeatGridText",
    "ShortText",
    "TimeText",
    "UpstreamUnavailableError",
    "available_formats",
    "available_movies",
    "available_theatres",
    "checked_candidates",
    "collect_candidate_showtimes",
    "date_range",
    "dated_theatres",
    "find_seat_matches",
    "load_shared_showtime",
    "location_movie_info",
    "prepare_search",
    "resolve_area",
    "resolve_location",
    "search_sort_key",
    "upstream_errors",
    "us_today",
]
