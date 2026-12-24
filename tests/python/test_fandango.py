import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

import requests

from src import fandango
from tests.python.fandango_payloads import amenity_group, movie, showtime, theatre


class UrlAllowlistTests(unittest.TestCase):
    def test_ticket_urls_are_allowlisted(self):
        self.assertEqual(
            fandango.safe_fandango_url("https://tickets.fandango.com/order"),
            "https://tickets.fandango.com/order",
        )
        self.assertEqual(fandango.safe_fandango_url("https://example.com"), "")
        self.assertEqual(fandango.safe_fandango_url("javascript:alert(1)"), "")

    def test_poster_urls_are_allowlisted(self):
        self.assertEqual(
            fandango.safe_poster_url("https://images.fandango.com/poster.jpg"),
            "https://images.fandango.com/poster.jpg",
        )
        self.assertEqual(fandango.safe_poster_url("https://evil.test/track.png"), "")


class MovieAndFormatTests(unittest.TestCase):
    def test_movie_matching_requires_the_selected_title(self):
        self.assertTrue(fandango.movie_matches("Spider-Man: Homecoming", "spider man homecoming"))
        self.assertFalse(fandango.movie_matches("Spider-Man: Homecoming", "spider man"))
        self.assertFalse(fandango.movie_matches("", "spider man"))

    def test_format_matching_distinguishes_imax_variants(self):
        self.assertTrue(fandango.format_matches("IMAX", "imax"))
        self.assertFalse(fandango.format_matches("IMAX", "IMAX with Laser"))
        self.assertFalse(fandango.format_matches("IMAX with Laser", "IMAX"))
        self.assertFalse(fandango.format_matches("IMAX 70mm", "IMAX"))
        self.assertTrue(fandango.format_matches("IMAX 70mm", "imax70"))
        self.assertTrue(fandango.format_matches("IMAX with Laser", "Dolby Cinema,IMAX with Laser"))

    def test_format_matching_collapses_only_equivalent_labels(self):
        self.assertTrue(fandango.format_matches("Dolby Cinema", "dolby"))
        self.assertTrue(fandango.format_matches("70mm", "70MM Film"))
        self.assertFalse(fandango.format_matches("IMAX 70mm", "70mm"))
        self.assertFalse(fandango.format_matches("Dolby Atmos", "Dolby Cinema"))
        self.assertFalse(fandango.format_matches("Standard", "dolby,imax"))


class SeatMapAvailabilityTests(unittest.TestCase):
    def test_general_admission_and_expired_showtimes_are_dropped_at_fetch_time(self):
        expired = {**showtime("old", "10:00"), "expired": True}
        reserved = amenity_group(["Standard Format"], [showtime("reserved", "19:00"), expired])
        general = amenity_group(["Standard Format"], [showtime("general", "20:00")], reserved=False)
        payload = {
            "theaters": [
                {
                    **theatre("Mixed", 40, -75),
                    "movies": [
                        movie("Both", "Standard", [reserved, general]),
                        movie("General only", "Standard", [general]),
                    ],
                }
            ]
        }
        fandango._fetch_fandango_theatres.cache_clear()
        with patch.object(fandango, "fandango_json", return_value=payload):
            theatres = fandango._fetch_fandango_theatres("10001", 25, "2026-07-20")

        movies = theatres[0]["movies"]
        self.assertEqual([item["title"] for item in movies], ["Both"])
        codes = [item["showtimeHashCode"] for item in movies[0]["showtimes"]]
        self.assertEqual(codes, ["reserved"])

    def upstream_status(self, status, body=""):
        error = requests.HTTPError(response=Mock(status_code=status, text=body))
        fandango.seat_map.cache_clear()
        with patch.object(fandango, "fandango_json", side_effect=error):
            return fandango.seat_map(f"showtime-{status}")

    def test_sold_out_unmapped_and_general_admission_showtimes_have_no_seats(self):
        general_admission = '[{"id":"GeneralAdmissionShowtimeError"}]'
        for status, body in [(404, ""), (410, ""), (400, general_admission)]:
            with self.subTest(status=status):
                self.assertEqual(self.upstream_status(status, body), {"seats": []})

    def test_other_upstream_errors_still_fail(self):
        with self.assertRaises(requests.HTTPError):
            self.upstream_status(400, '[{"id":"BadRequest"}]')


class UpstreamCacheTests(unittest.TestCase):
    def test_concurrent_callers_share_one_failed_fetch(self):
        calls = []

        @fandango.upstream_cache(maxsize=4)
        def fetch(key):
            calls.append(key)
            time.sleep(0.2)
            raise requests.Timeout("slow upstream")

        def outcome(_):
            try:
                fetch("same key")
            except requests.Timeout:
                return "failed"
            return "succeeded"

        with ThreadPoolExecutor(max_workers=4) as pool:
            outcomes = list(pool.map(outcome, range(4)))

        self.assertEqual(outcomes, ["failed"] * 4)
        self.assertEqual(calls, ["same key"])

    def test_single_date_fetch_skips_thread_pool(self):
        with (
            patch.object(fandango, "fandango_theatres", return_value=[{"name": "Cinema"}]) as fetch,
            patch.object(fandango.THEATRE_FETCH_POOL, "submit") as submit,
        ):
            result = fandango.fandango_theatres_by_date("10001", 25, ["2026-07-20"], (40, -75))
        self.assertEqual(result, {"2026-07-20": [{"name": "Cinema"}]})
        fetch.assert_called_once()
        submit.assert_not_called()
