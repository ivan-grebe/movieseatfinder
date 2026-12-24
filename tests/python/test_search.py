import threading
import unittest
from datetime import date
from unittest.mock import patch

import httpx2
from fastapi.testclient import TestClient

from src import application, fandango, search
from src.share_links import encode_share_link
from tests.python.fandango_payloads import (
    amenity_group,
    movie,
    normalized_theatre,
    seat,
    seat_map,
    showtime,
)


def candidate_check(matching):
    def check(candidate):
        return {"candidate": candidate} if matching(candidate) else None

    check.exclude_accessible = True
    return check


class CandidateSearchTests(unittest.TestCase):
    def find_matches(self, candidates, check, *, page_size=5):
        with patch.object(search, "prepare_search", return_value=("10001", candidates, check)):
            return search.find_seat_matches(
                search.Search(search.Area(radius=5), movie="Test"), page_size=page_size
            )

    def test_exactly_full_page_keeps_checking_for_a_next_match(self):
        result = self.find_matches(
            list(range(100)), candidate_check(lambda value: value < 5 or value == 99)
        )

        self.assertEqual(result["matches"], [{"candidate": value} for value in range(5)])
        self.assertTrue(result["hasNextPage"])
        self.assertEqual(result["checkedSeatMaps"], 100)
        self.assertFalse(result["capped"])

    def test_search_stops_at_the_seat_map_cap(self):
        candidates = list(range(search.SEAT_MAP_LIMIT + 50))
        result = self.find_matches(candidates, candidate_check(lambda value: value == 0))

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

        candidates = list(range(search.SEAT_MAP_WINDOW + 2))
        results = [
            match["candidate"] for match, _, _ in search.checked_candidates(candidates, check)
        ]

        self.assertTrue(second_wave_started.is_set())
        self.assertEqual(results, candidates)

    def test_failures_past_the_last_needed_check_are_not_counted(self):
        def check(candidate):
            return {"candidate": candidate} if candidate < 6 else search.SEAT_MAP_FAILED

        check.exclude_accessible = True
        result = self.find_matches(list(range(40)), check)

        self.assertEqual(result["checkedSeatMaps"], 6)
        self.assertEqual(result["failedSeatMaps"], 0)
        self.assertTrue(result["hasNextPage"])

    def test_collect_candidates_filters_out_of_range_dates_and_deduplicates(self):
        day1_movie = movie(
            "Test Movie",
            "Standard",
            [
                amenity_group(
                    ["Standard"],
                    [
                        showtime("d1-evening", "21:00", date="2026-07-20"),
                        showtime("midnight", "00:15", date="2026-07-21"),
                    ],
                )
            ],
        )
        day2_movie = movie(
            "Test Movie",
            "Standard",
            [
                amenity_group(
                    ["Standard"],
                    [
                        showtime("midnight", "00:15", date="2026-07-21"),
                        showtime("d2-evening", "19:00", date="2026-07-21"),
                    ],
                )
            ],
        )
        day1_cinema = normalized_theatre("Cinema", [day1_movie])
        day2_cinema = normalized_theatre("Cinema", [day2_movie])

        single_day = search.ResolvedArea(
            area=search.Area(radius=5),
            zip_code="10001",
            origin=(40, -75),
            place="Test",
            dates=["2026-07-20"],
        )
        multi_day = search.ResolvedArea(
            area=search.Area(radius=5),
            zip_code="10001",
            origin=(40, -75),
            place="Test",
            dates=["2026-07-20", "2026-07-21"],
        )
        query = search.Search(area=search.Area(radius=5), movie="Test Movie")

        with patch.object(
            search, "fandango_theatres_by_date", return_value={"2026-07-20": [day1_cinema]}
        ):
            one_day_codes = [
                item["showtimeHashCode"]
                for _, item in search.collect_candidate_showtimes(single_day, query)
            ]
        self.assertEqual(one_day_codes, ["d1-evening"])

        with patch.object(
            search,
            "fandango_theatres_by_date",
            return_value={"2026-07-20": [day1_cinema], "2026-07-21": [day2_cinema]},
        ):
            two_day_codes = [
                item["showtimeHashCode"]
                for _, item in search.collect_candidate_showtimes(multi_day, query)
            ]
        self.assertEqual(two_day_codes, ["d1-evening", "midnight", "d2-evening"])

    def test_us_timezone_uses_hawaii_offset(self):
        self.assertEqual(search.US_TIMEZONE.utcoffset(None).total_seconds(), -10 * 3600)

    def test_load_shared_showtime_maps_malformed_upstream_payload_to_502(self):
        token = encode_share_link(
            {
                "adjacentSeats": 2,
                "date": "2026-08-04",
                "excludeAccessible": 1,
                "format": "IMAX",
                "movie": "The Odyssey",
                "seatGrid": "",
                "showtime": "showtime-123",
                "theatre": "Test Cinema",
                "time": "7:30 PM",
            }
        )
        with (
            patch.object(search.seat_map, "uncached", return_value={}),
            self.assertRaises(search.UpstreamUnavailableError),
        ):
            search.load_shared_showtime(token)


class SearchFailureTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(application.app)
        self.params = {"zip": "10001", "radius": 25, "movie": "Test Movie"}
        self.enterContext(patch.object(search, "us_today", return_value=date(2026, 7, 1)))
        self.location = self.enterContext(
            patch.object(search, "resolve_location", return_value=("10001", (0, 0), "Test"))
        )

    def test_a_past_date_is_rejected(self):
        response = self.client.get("/api/search", params={**self.params, "startDate": "2026-06-30"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("2026-06-30 has already passed", response.text)

    def test_backwards_time_window_is_rejected_before_location_lookup(self):
        response = self.client.get(
            "/api/search", params={**self.params, "startTime": "21:00", "endTime": "17:00"}
        )
        self.assertEqual(response.status_code, 400)
        self.location.assert_not_called()

    def test_a_failed_date_is_not_silently_returned_as_an_empty_day(self):
        def theatres(_zip, _radius, _origin, show_date):
            if show_date == "2026-09-07":
                raise httpx2.TimeoutException("upstream timeout")
            return []

        with patch.object(fandango, "fandango_theatres", side_effect=theatres):
            response = self.client.get(
                "/api/search",
                params={**self.params, "startDate": "2026-09-06", "endDate": "2026-09-07"},
            )
        self.assertEqual(response.status_code, 502)

    def search_with_seat_check(self, check):
        raw_movie = movie(
            "Test Movie",
            "Standard",
            [
                amenity_group(
                    ["Standard"],
                    [
                        showtime("first", "19:00", date="2026-09-06"),
                        showtime("second", "19:30", date="2026-09-06"),
                    ],
                )
            ],
        )
        cinema = normalized_theatre("Cinema", [raw_movie], address="Main St")
        candidates = [(cinema, item) for item in cinema["movies"][0]["showtimes"]]
        with (
            patch.object(search, "collect_candidate_showtimes", return_value=candidates),
            patch.object(search, "seat_map", side_effect=check),
        ):
            return self.client.get("/api/search", params=self.params)

    def test_total_seat_map_failure_returns_an_error(self):
        def unavailable(*_args):
            raise httpx2.TimeoutException("upstream timeout")

        response = self.search_with_seat_check(unavailable)
        self.assertEqual(response.status_code, 502)

    def test_successful_checks_with_no_matches_are_not_failures(self):
        response = self.search_with_seat_check(lambda *_args: seat_map([]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["matches"], [])
        self.assertEqual(response.json()["failedSeatMaps"], 0)

    def test_partial_failure_preserves_confirmed_matches_and_reports_failed_checks(self):
        def check(showtime_hash):
            if showtime_hash == "first":
                raise httpx2.TimeoutException("upstream timeout")
            return seat_map([seat("H1", 0, 1, 0)])

        response = self.search_with_seat_check(check)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["matches"][0]["showtimeHashCode"], "second")
        self.assertEqual(response.json()["failedSeatMaps"], 1)
