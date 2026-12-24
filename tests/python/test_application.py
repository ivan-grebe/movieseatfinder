import json
import unittest
from datetime import date
from unittest.mock import patch

from fastapi.testclient import TestClient

from src import application, search
from src.share_links import encode_share_link
from tests.python.fandango_payloads import (
    amenity_group,
    movie,
    normalized_theatre,
    seat,
    seat_map,
    showtime,
)


class SearchStreamTests(unittest.TestCase):
    def stream(self, candidate_count, matching=lambda _value: True):
        def check(candidate):
            return {"candidate": candidate} if matching(candidate) else None

        check.exclude_accessible = True
        client = TestClient(application.app)
        with patch.object(
            application,
            "prepare_search",
            return_value=("10001", list(range(candidate_count)), check),
        ):
            response = client.get("/api/search/stream", params={"radius": 5, "movie": "Test"})
        return [json.loads(line) for line in response.text.splitlines()]

    def test_stream_reports_progress_for_every_check(self):
        events = self.stream(4, lambda value: value % 2 == 0)
        self.assertEqual(
            [event["type"] for event in events],
            ["start", "match", "progress", "match", "progress", "done"],
        )

    def test_stream_sends_matches_in_order_then_reports_full_coverage(self):
        events = self.stream(30)
        matches = [event["match"]["candidate"] for event in events if event["type"] == "match"]

        self.assertEqual(events[0]["checkedShowtimes"], 30)
        self.assertEqual(matches, list(range(30)))
        self.assertEqual(
            events[-1],
            {"type": "done", "complete": True, "checkedSeatMaps": 30, "failedSeatMaps": 0},
        )

    def test_stream_stops_at_the_seat_map_cap(self):
        events = self.stream(search.SEAT_MAP_LIMIT + 50)
        matches = [event for event in events if event["type"] == "match"]

        self.assertEqual(len(matches), search.SEAT_MAP_LIMIT)
        self.assertEqual(events[-1]["checkedSeatMaps"], search.SEAT_MAP_LIMIT)
        self.assertFalse(events[-1]["complete"])


class SearchApiTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(application.app)
        self.params = {
            "zip": "10001",
            "radius": 25,
            "movie": "Test Movie",
            "startDate": "2026-07-20",
            "endDate": "2026-07-20",
            "adjacentSeats": 2,
        }
        imax_movie = movie(
            "Test Movie",
            "Premium Format",
            [
                amenity_group(["IMAX"], [showtime("plain", "19:00", film_formats=["IMAX"])]),
                amenity_group(
                    ["IMAX with Laser"], [showtime("laser", "20:00", film_formats=["IMAX"])]
                ),
            ],
        )
        cinema = normalized_theatre("Cinema", [imax_movie], address="Main St")
        seats = [
            seat("A1", 0, 1, 0),
            seat("A2", 0, 2, 10),
            seat("A3", 0, 3, 20, kind="wheelchair"),
        ]
        self.enterContext(patch.object(search, "us_today", return_value=date(2026, 7, 1)))
        self.enterContext(
            patch.object(
                search, "resolve_search_location", return_value=("10001", (40, -75), "Testville")
            )
        )
        self.enterContext(
            patch.object(search, "fandango_theatres_by_date", return_value={"2026-07-20": [cinema]})
        )
        self.enterContext(patch.object(search, "seat_map", return_value=seat_map(seats)))

    def test_search_returns_the_requested_adjacent_seats(self):
        response = self.client.get("/api/search", params={**self.params, "format": "IMAX"})
        self.assertEqual(response.status_code, 200)
        matches = response.json()["matches"]
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["seatMap"]["bestGroup"], ["A1", "A2"])
        self.assertEqual(matches[0]["showtimeHashCode"], "plain")

    def test_format_picker_and_search_distinguish_plain_and_laser_imax(self):
        formats = self.client.get("/api/formats", params=self.params)
        self.assertEqual(formats.json()["formats"], ["IMAX", "IMAX with Laser"])

        for format_name, code in [("IMAX", "plain"), ("IMAX with Laser", "laser")]:
            with self.subTest(format=format_name):
                response = self.client.get(
                    "/api/search", params={**self.params, "format": format_name}
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(
                    [(m["format"], m["showtimeHashCode"]) for m in response.json()["matches"]],
                    [(format_name, code)],
                )

    def test_theatre_include_and_exclude_lists_filter_every_endpoint(self):
        cases = [
            ("excludeTheatre", ["Other Place", "cinema"], False),
            ("excludeTheatre", ["Cinema Two"], True),
            ("includeTheatre", ["CINEMA"], True),
            ("includeTheatre", ["Cinema Two"], False),
        ]
        for name, value, kept in cases:
            with self.subTest(name=name, value=value):
                params = {**self.params, "format": "IMAX", name: value}
                movies = self.client.get("/api/movies", params=params).json()["movies"]
                formats = self.client.get("/api/formats", params=params).json()["formats"]
                found = self.client.get("/api/search", params=params).json()
                self.assertEqual(bool(movies), kept)
                self.assertEqual(bool(formats), kept)
                self.assertEqual(len(found["matches"]), 1 if kept else 0)

    def test_latest_sort_returns_later_showtimes_first(self):
        response = self.client.get("/api/search", params={**self.params, "sort": "latest"})
        self.assertEqual(response.status_code, 200)
        codes = [match["showtimeHashCode"] for match in response.json()["matches"]]
        self.assertEqual(codes, ["laser", "plain"])


class RegionNoticeTests(unittest.TestCase):
    def notice_hidden(self, headers=None, cookies=None):
        page = TestClient(application.app, cookies=cookies).get("/", headers=headers or {})
        self.assertEqual(page.status_code, 200)
        self.assertIn('id="regionNotice"', page.text)
        return 'aria-labelledby="regionNoticeTitle" data-show>' not in page.text

    def test_notice_shows_only_for_visitors_outside_the_us(self):
        self.assertFalse(self.notice_hidden({"x-vercel-ip-country": "IN"}))
        self.assertTrue(self.notice_hidden({"x-vercel-ip-country": "US"}))
        self.assertTrue(self.notice_hidden({"x-vercel-ip-country": "PR"}))
        self.assertTrue(self.notice_hidden())

    def test_dismissed_notice_stays_hidden(self):
        dismissed = {application.REGION_NOTICE_COOKIE: "1"}
        self.assertTrue(self.notice_hidden({"x-vercel-ip-country": "IN"}, dismissed))


class SiteMetadataTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(application.app)

    def test_poppy_manifest_advertises_the_mcp_server(self):
        response = self.client.get("/.well-known/poppy.json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "public, max-age=3600")
        body = response.json()
        self.assertEqual(body["protocol_version"], "1.0")
        self.assertEqual(body["organization"]["domain"], "movieseatfinder.com")
        self.assertEqual(body["apis"][0]["type"], "mcp")
        self.assertEqual(body["apis"][0]["url"], "https://movieseatfinder.com/mcp")

    def test_static_metadata_endpoints_set_cache_headers_and_robots_rules(self):
        robots = self.client.get("/robots.txt")
        self.assertEqual(robots.status_code, 200)
        self.assertIn("Disallow: /api/", robots.text)
        self.assertIn("Disallow: /s/", robots.text)
        self.assertEqual(robots.headers["cache-control"], "public, max-age=3600")

        for path in ("/faq", "/llms.txt", "/sitemap.xml", "/site.webmanifest"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["cache-control"], "public, max-age=3600")

    def test_shared_showtime_page_sets_noindex_and_escaped_social_preview(self):
        token = encode_share_link(
            {
                "adjacentSeats": 2,
                "date": "2026-08-04",
                "excludeAccessible": 1,
                "format": "IMAX",
                "movie": 'The "Odyssey" <Test>',
                "seatGrid": "",
                "showtime": "showtime-123",
                "theatre": "AMC Lincoln Square",
                "time": "7:30 PM",
            }
        )
        valid = self.client.get(f"/s/{token}")
        self.assertEqual(valid.status_code, 200)
        self.assertEqual(valid.headers["x-robots-tag"], "noindex")
        self.assertIn(
            "<title>The &quot;Odyssey&quot; &lt;Test&gt; · AMC Lincoln Square | Movie Seat Finder</title>",
            valid.text,
        )
        self.assertIn("Tue, Aug 4 at 7:30 PM", valid.text)

        invalid = self.client.get("/s/not-a-valid-token")
        self.assertEqual(invalid.status_code, 200)
        self.assertEqual(invalid.headers["x-robots-tag"], "noindex")
        self.assertIn("<title>Movie Seat Finder</title>", invalid.text)
