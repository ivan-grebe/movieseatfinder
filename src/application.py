"""Website routes and JSON API endpoints."""

import html
import json
from contextlib import closing
from datetime import date
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles

from .fandango import safe_fandango_url, safe_poster_url
from .search import (
    LOGGER,
    MAX_ADJACENT_SEATS,
    MAX_RADIUS_MILES,
    PUBLIC_SITE_URL,
    SEAT_MAP_LIMIT,
    Area,
    RequiredShortText,
    Search,
    SearchError,
    SearchSort,
    SeatGridText,
    ShortText,
    TimeText,
    available_formats,
    available_movies,
    available_theatres,
    checked_candidates,
    find_seat_matches,
    load_shared_showtime,
    prepare_search,
    upstream_errors,
)
from .share_links import decode_share_link

SITE_NAME = "Movie Seat Finder"
SITE_DESCRIPTION = "Find real Fandango showtimes with reserved seating and preview live seat maps before you buy movie tickets."
STATIC_METADATA_HEADERS = {"Cache-Control": "public, max-age=3600"}
SRC_DIR = Path(__file__).resolve().parent
WEB_DIR = SRC_DIR / "web"
STATIC_DIR = SRC_DIR / "dist"
TEMPLATE_DIR = WEB_DIR / "templates"
INDEX_TEMPLATE = (TEMPLATE_DIR / "index.html").read_text(encoding="utf-8")
FAQ_TEMPLATE = (TEMPLATE_DIR / "faq.html").read_text(encoding="utf-8")
LLMS_TXT = (WEB_DIR / "llms.txt").read_text(encoding="utf-8")
# Fandango lists U.S. theatres only; these territories use U.S. ZIP codes too.
US_COUNTRY_CODES = {"US", "PR", "GU", "VI", "AS", "MP"}
REGION_NOTICE_COOKIE = "regionNoticeDismissed"
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 50
# Fandango returns at most 100 theatres per search, so a filter never needs more names.
MAX_THEATRE_FILTERS = 100

Radius = Annotated[float, Query(ge=1, le=MAX_RADIUS_MILES)]
PageNumber = Annotated[int, Query(ge=1)]
PageSize = Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)]
AdjacentSeatCount = Annotated[int, Query(ge=1, le=MAX_ADJACENT_SEATS)]
Latitude = Annotated[float | None, Query(ge=-90, le=90)]
Longitude = Annotated[float | None, Query(ge=-180, le=180)]
IncludedTheatres = Annotated[
    list[ShortText], Query(alias="includeTheatre", max_length=MAX_THEATRE_FILTERS)
]
ExcludedTheatres = Annotated[
    list[ShortText], Query(alias="excludeTheatre", max_length=MAX_THEATRE_FILTERS)
]

app = FastAPI(title=SITE_NAME)


@app.exception_handler(SearchError)
async def search_error_handler(_request, exc: SearchError):
    content = {"error": exc.message}
    if exc.code:
        content["code"] = exc.code
    return JSONResponse(status_code=exc.status_code, content=content)


@app.exception_handler(RequestValidationError)
async def request_validation_handler(_request, _exc):
    return JSONResponse(
        status_code=400,
        content={"error": "One of the search values is invalid. Adjust the form and try again."},
    )


@app.exception_handler(Exception)
async def unexpected_exception_handler(request, exc):
    LOGGER.error(
        "Unhandled request error for %s",
        request.url.path,
        exc_info=(type(exc), exc, exc.__traceback__),
    )
    return JSONResponse(
        status_code=500,
        content={"error": "We could not complete that search. Please try again."},
    )


def render_index(
    shared,
    show_region_notice=False,
    *,
    title=SITE_NAME,
    description=SITE_DESCRIPTION,
    headers=None,
):
    return HTMLResponse(
        INDEX_TEMPLATE.replace("__PAGE_TITLE__", html.escape(title, quote=True))
        .replace("__PAGE_DESCRIPTION__", html.escape(description, quote=True))
        .replace("__SHARED_SEARCH_CLASS__", "shared-search shared-loading" if shared else "")
        .replace("__INITIAL_SUMMARY__", "Loading shared showtime…" if shared else "")
        .replace("__REGION_NOTICE_OPEN__", " data-show" if show_region_notice else ""),
        headers=headers,
    )


def shared_page_meta(token):
    try:
        shared = decode_share_link(token)
    except ValueError:
        return SITE_NAME, SITE_DESCRIPTION
    nice_date = f"{shared.show_date:%a, %b} {shared.show_date.day}"
    title = f"{shared.movie} · {shared.theatre} | {SITE_NAME}"
    description = (
        f"Live seat map for {shared.movie} ({shared.format}) at {shared.theatre} "
        f"on {nice_date} at {shared.time}."
    )
    return title, description


def should_show_region_notice(request):
    """Vercel sends the visitor's IP country; local servers send none and never show the notice."""
    country = request.headers.get("x-vercel-ip-country")
    if country is None or country in US_COUNTRY_CODES:
        return False
    return REGION_NOTICE_COOKIE not in request.cookies


@app.head("/", include_in_schema=False)
@app.get("/", include_in_schema=False)
def index(request: Request):
    return render_index(shared=False, show_region_notice=should_show_region_notice(request))


@app.get("/index.html", include_in_schema=False)
def index_html():
    return RedirectResponse("/", status_code=308)


@app.get("/s/{token}", include_in_schema=False)
def shared_showtime(token: str):
    title, description = shared_page_meta(token)
    return render_index(
        shared=True,
        title=title,
        description=description,
        headers={"X-Robots-Tag": "noindex"},
    )


@app.get("/api/shared-showtime/{token}", include_in_schema=False)
def api_shared_showtime(token: str):
    shared, preview = load_shared_showtime(token, require_match=False)
    match = {
        "movieTitle": shared.movie,
        "theatre": {"name": shared.theatre, "address": shared.address},
        "date": shared.show_date.isoformat(),
        "displayTime": shared.time,
        "format": shared.format,
        "showtimeHashCode": shared.showtime,
        "ticketUrl": safe_fandango_url(shared.ticket),
        "poster": safe_poster_url(shared.poster),
        "rating": shared.rating,
        "runtime": shared.runtime,
        "genres": shared.genres.split(", ") if shared.genres else [],
        "amenities": shared.amenities,
        "seatMap": preview,
    }
    return {
        "matches": [match],
        "accessibleSeatsExcluded": shared.exclude_accessible,
        "preferences": {
            "adjacentSeats": shared.adjacent_seats,
            "excludeAccessible": "1" if shared.exclude_accessible else "0",
            "seatGrid": shared.seat_grid,
        },
    }


@app.head("/faq", include_in_schema=False)
@app.get("/faq", include_in_schema=False)
def faq():
    return HTMLResponse(FAQ_TEMPLATE, headers=STATIC_METADATA_HEADERS)


@app.get("/faq.html", include_in_schema=False)
def faq_html():
    return RedirectResponse("/faq", status_code=308)


@app.get("/robots.txt", include_in_schema=False)
def robots():
    return PlainTextResponse(
        "\n".join(
            [
                "User-agent: *",
                "Allow: /",
                "Disallow: /api/",
                "Disallow: /s/",
                "",
                f"Sitemap: {PUBLIC_SITE_URL}/sitemap.xml",
            ]
        )
        + "\n",
        headers=STATIC_METADATA_HEADERS,
    )


@app.get("/llms.txt", include_in_schema=False)
def llms_txt():
    return PlainTextResponse(LLMS_TXT, headers=STATIC_METADATA_HEADERS)


@app.get("/.well-known/poppy.json", include_in_schema=False)
def poppy_manifest():
    return JSONResponse(
        {
            "protocol_version": "1.0",
            "organization": {
                "name": SITE_NAME,
                "domain": urlsplit(PUBLIC_SITE_URL).netloc,
                "logo_uri": f"{PUBLIC_SITE_URL}/web-app-manifest-512x512.png",
            },
            "apis": [
                {
                    "type": "mcp",
                    "url": f"{PUBLIC_SITE_URL}/mcp",
                    "description": (
                        "Discover nearby US movie showtimes and formats, find showtimes with "
                        "enough adjacent available seats in a preferred auditorium area, and "
                        "render live seat maps."
                    ),
                }
            ],
        },
        headers=STATIC_METADATA_HEADERS,
    )


@app.get("/sitemap.xml", include_in_schema=False)
def sitemap():
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url>
    <loc>{PUBLIC_SITE_URL}/</loc>
    <changefreq>weekly</changefreq>
    <priority>1.0</priority>
  </url>
  <url>
    <loc>{PUBLIC_SITE_URL}/faq</loc>
    <changefreq>monthly</changefreq>
    <priority>0.5</priority>
  </url>
</urlset>
"""
    return Response(content=xml, media_type="application/xml", headers=STATIC_METADATA_HEADERS)


@app.get("/site.webmanifest", include_in_schema=False)
def webmanifest():
    return JSONResponse(
        {
            "name": SITE_NAME,
            "short_name": "Seat Finder",
            "description": SITE_DESCRIPTION,
            "start_url": "/",
            "display": "standalone",
            "background_color": "#fff7f6",
            "theme_color": "#0b0b0c",
            "icons": [
                {
                    "src": "/web-app-manifest-192x192.png",
                    "sizes": "192x192",
                    "type": "image/png",
                },
                {
                    "src": "/web-app-manifest-512x512.png",
                    "sizes": "512x512",
                    "type": "image/png",
                },
            ],
        },
        headers=STATIC_METADATA_HEADERS,
    )


@app.post("/api/events/ticket-click", status_code=204)
def ticket_click():
    LOGGER.info("event=ticket_click")


@app.post("/api/events/shared-link-visit", status_code=204)
def shared_link_visit():
    LOGGER.info("event=shared_link_visit")


@app.get("/api/theatres")
def api_theatres(
    radius: Radius,
    zip_code: Annotated[ShortText, Query(alias="zip")] = "",
    lat: Latitude = None,
    lon: Longitude = None,
):
    return {"theatres": available_theatres(zip_code, radius, lat=lat, lon=lon)}


def area_criteria(
    radius: Radius,
    zip_code: Annotated[ShortText, Query(alias="zip")] = "",
    startDate: date | None = None,
    endDate: date | None = None,
    included_theatres: IncludedTheatres = [],
    excluded_theatres: ExcludedTheatres = [],
    lat: Latitude = None,
    lon: Longitude = None,
):
    """Where and when to look: the query parameters every listing and search shares."""
    return Area(
        radius=radius,
        zip_code=zip_code,
        start_date=startDate,
        end_date=endDate,
        included_theatres=tuple(included_theatres),
        excluded_theatres=tuple(excluded_theatres),
        lat=lat,
        lon=lon,
    )


AreaCriteria = Annotated[Area, Depends(area_criteria)]


@app.get("/api/movies")
def api_movies(area: AreaCriteria):
    return {"movies": available_movies(area)}


@app.get("/api/formats")
def api_formats(area: AreaCriteria, movie: RequiredShortText):
    return {"formats": available_formats(area, movie)}


def search_criteria(
    area: AreaCriteria,
    movie: RequiredShortText,
    requested_format: Annotated[RequiredShortText, Query(alias="format")] = "any",
    startTime: TimeText = "00:00",
    endTime: TimeText = "23:59",
    adjacentSeats: AdjacentSeatCount = 1,
    seatGrid: SeatGridText = "",
    excludeAccessible: bool = True,
    sort: SearchSort = "earliest",
):
    return Search(
        area=area,
        movie=movie,
        requested_format=requested_format,
        start_time=startTime,
        end_time=endTime,
        adjacent_seats=adjacentSeats,
        seat_grid=seatGrid,
        exclude_accessible=excludeAccessible,
        sort=sort,
    )


SearchCriteria = Annotated[Search, Depends(search_criteria)]


@app.get("/api/search")
def api_search(
    search: SearchCriteria,
    page: PageNumber = 1,
    pageSize: PageSize = DEFAULT_PAGE_SIZE,
):
    return find_seat_matches(search, page=page, page_size=pageSize)


class EventStreamResponse(StreamingResponse):
    """Stream newline-delimited JSON and close the generator when the client disconnects."""

    def __init__(self, events):
        self.events = events
        super().__init__(
            (json.dumps(event, separators=(",", ":")) + "\n" for event in events),
            media_type="application/x-ndjson",
        )

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.events.close()


@app.get("/api/search/stream")
def api_search_stream(search: SearchCriteria):
    """Stream matches as newline-delimited JSON events, in result order, so the first page can
    show while the rest load. Checks at most SEAT_MAP_LIMIT seat maps."""
    with upstream_errors("Could not search real showtimes/seats"):
        search_zip, candidates, check = prepare_search(search)

    def events():
        yield {
            "type": "start",
            "zipCode": search_zip,
            "checkedShowtimes": len(candidates),
            "accessibleSeatsExcluded": search.exclude_accessible,
        }
        checked = 0
        failed = 0
        with closing(checked_candidates(candidates[:SEAT_MAP_LIMIT], check)) as checks:
            for match, checked, failed in checks:
                # A line per check lets the server notice a client that has gone away.
                event = {"type": "progress", "checkedSeatMaps": checked, "failedSeatMaps": failed}
                if match:
                    event = {**event, "type": "match", "match": match}
                yield event
        yield {
            "type": "done",
            "complete": len(candidates) <= SEAT_MAP_LIMIT,
            "checkedSeatMaps": checked,
            "failedSeatMaps": failed,
        }

    return EventStreamResponse(events())


# `npm run build` puts bundles, fonts and images in dist/. Vercel promotes a plain StaticFiles
# mount to its CDN at build time, so these requests never invoke the function there.
app.mount("/", StaticFiles(directory=STATIC_DIR, check_dir=False), name="static")
