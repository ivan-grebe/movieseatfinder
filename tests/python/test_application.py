import json
import os
import threading
import unittest
from datetime import date
from unittest.mock import patch

from fastapi.testclient import TestClient

from src import application, fandango, search
from tests.python.fandango_payloads import amenity_group, movie, seat, seat_map, showtime


def search_with_candidates(candidates, matching):
    """Patch the search setup so `matching(candidate)` decides which candidates match."""

    def check(candidate):
        return {"candidate": candidate} if matching(candidate) else None

    check.exclude_accessible = True
    return patch.object(search, "prepare_search", return_value=("10001", candidates, check))


class CandidateSearchTests(unittest.TestCase):
    def test_exactly_full_page_keeps_checking_for_a_next_match(self):
        with search_with_candidates(list(range(100)), lambda value: value < 5 or value == 99):
            result = search.find_seat_matches(
                search.Search(search.Area(radius=5), movie="Test"), page_size=5
            )

        self.assertEqual(result["matches"], [{"candidate": value} for value in range(5)])
        self.assertTrue(result["hasNextPage"])
        self.assertEqual(result["checkedSeatMaps"], 100)
        self.assertFalse(result["capped"])

    def test_search_stops_at_the_seat_map_cap(self):
        candidates = list(range(search.SEAT_MAP_LIMIT + 50))
        with search_with_candidates(candidates, lambda value: value == 0):
            result = search.find_seat_matches(
                search.Search(search.Area(radius=5), movie="Test"), page_size=5
            )

        self.assertEqual(result["matches"], [{"candidate": 0}])
        self.assertEqual(result["checkedSeatMaps"], search.SEAT_MAP_LIMIT)
        self.assertTrue(result["capped"])

    def test_slow_head_candidate_does_not_stall_later_submissions(self):
        release_head = threading.Event()
        second_wave_started = threading.Event()

        def check(candidate):
            if candidate == 0:
                release_head.wait(timeout=2)
            elif candidate == search.SEAT_MAP_WINDOW:
                second_wave_started.set()
                release_head.set()
            return {"candidate": candidate}

        results = [
            match["candidate"]
            for match, _, _ in search.checked_candidates(
                list(range(search.SEAT_MAP_WINDOW + 2)), check
            )
        ]
        self.assertTrue(second_wave_started.is_set())
        self.assertEqual(results, list(range(search.SEAT_MAP_WINDOW + 2)))

    def stream(self, candidate_count, matching=lambda value: True):
        client = TestClient(application.app)
        with patch.object(
            application,
            "prepare_search",
            return_value=("10001", list(range(candidate_count)), self._check(matching)),
        ):
            response = client.get("/api/search/stream", params={"radius": 5, "movie": "Test"})
        return [json.loads(line) for line in response.text.splitlines()]

    def _check(self, matching):
        def check(candidate):
            return {"candidate": candidate} if matching(candidate) else None

        check.exclude_accessible = True
        return check

    def test_failures_past_the_last_needed_check_are_not_counted(self):
        def check(candidate):
            return {"candidate": candidate} if candidate < 6 else search.SEAT_MAP_FAILED

        check.exclude_accessible = True
        with patch.object(search, "prepare_search", return_value=("10001", list(range(40)), check)):
            result = search.find_seat_matches(
                search.Search(search.Area(radius=5), movie="Test"), page_size=5
            )

        self.assertEqual(result["checkedSeatMaps"], 6)
        self.assertEqual(result["failedSeatMaps"], 0)
        self.assertTrue(result["hasNextPage"])

    def test_stream_reports_progress_for_every_check(self):
        events = self.stream(4, lambda value: value % 2 == 0)
        self.assertEqual(
            [event["type"] for event in events],
            ["start", "match", "progress", "match", "progress", "done"],
        )

    def test_stream_sends_matches_in_order_then_reports_full_coverage(self):
        events = self.stream(30)
        self.assertEqual(events[0]["checkedShowtimes"], 30)
        matches = [event["match"]["candidate"] for event in events if event["type"] == "match"]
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


def showtime_group(format_name, code, time):
    return amenity_group([format_name], [showtime(code, time, film_formats=["IMAX"])])


class SearchTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(search, "us_today", return_value=date(2026, 7, 1)))
        self.client = TestClient(application.app)
        self.params = {
            "zip": "10001",
            "radius": 25,
            "movie": "Test Movie",
            "startDate": "2026-07-20",
            "endDate": "2026-07-20",
            "adjacentSeats": 2,
        }
        raw_movie = movie(
            "Test Movie",
            "Premium Format",
            [
                showtime_group("IMAX", "plain", "19:00"),
                showtime_group("IMAX with Laser", "laser", "20:00"),
            ],
        )
        theatre = {
            "name": "Cinema",
            "address": "Main St",
            "distanceMiles": 1,
            "movies": [fandango.normalize_movie(raw_movie)],
        }
        seats = [
            seat("A1", 0, 1, 0),
            seat("A2", 0, 2, 10),
            seat("A3", 0, 3, 20, kind="wheelchair"),
        ]
        patches = [
            patch.object(
                search,
                "resolve_search_location",
                return_value=("10001", (40, -75), "Testville"),
            ),
            patch.object(
                search, "fandango_theatres_by_date", return_value={"2026-07-20": [theatre]}
            ),
            patch.object(search, "seat_map", return_value=seat_map(seats)),
        ]
        for mock in patches:
            mock.start()
            self.addCleanup(mock.stop)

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
                    [
                        (match["format"], match["showtimeHashCode"])
                        for match in response.json()["matches"]
                    ],
                    [(format_name, code)],
                )

    def test_theatre_include_and_exclude_lists_filter_every_endpoint(self):
        for name, value, kept in [
            ("excludeTheatre", ["Other Place", "cinema"], False),
            ("excludeTheatre", ["Cinema Two"], True),
            ("includeTheatre", ["CINEMA"], True),
            ("includeTheatre", ["Cinema Two"], False),
        ]:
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
        client = TestClient(application.app, cookies=cookies)
        page = client.get("/", headers=headers or {})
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


@unittest.skipUnless(
    os.environ.get("LIVE_UPSTREAM_TESTS"), "set LIVE_UPSTREAM_TESTS=1 to call Fandango"
)
class LiveFandangoIntegrationTests(unittest.TestCase):
    """Contract check for the upstream endpoint used by production searches."""

    def test_theatre_endpoint_returns_live_theatre_payloads(self):
        payload = fandango.fandango_json(
            "/napi/theaterswithshowtimes",
            {"zipCode": "10001", "radius": 5, "limit": 5},
        )

        self.assertIsInstance(payload.get("theaters"), list)
        self.assertGreater(len(payload["theaters"]), 0)
        theatre = payload["theaters"][0]
        self.assertTrue(theatre.get("name"))
        self.assertIn("geo", theatre)
        self.assertIn("latitude", theatre["geo"])
        self.assertIn("longitude", theatre["geo"])
