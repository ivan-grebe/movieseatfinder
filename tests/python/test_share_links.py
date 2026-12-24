import json
import subprocess
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

import httpx2
from fastapi.testclient import TestClient

from src import application, search
from src.share_links import base64_url, decode_share_link, encode_share_link
from tests.python.fandango_payloads import seat, seat_map

REPO_ROOT = Path(__file__).resolve().parents[2]


def raw_token(query):
    """Compress an arbitrary query string into a share token, even if invalid."""
    return base64_url(zlib.compress(query.encode()))


class ShareLinkTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(application.app)
        self.details = {
            "movie": "Test Movie",
            "theatre": "Cinema",
            "address": "Main St",
            "date": "2026-10-25",
            "time": "7 PM",
            "format": "IMAX",
            "showtime": "showtime-1",
            "seatGrid": "",
        }
        self.seats = [seat("A1", 0, 1, 0), seat("A2", 0, 2, 10)]

    def fetch_shared(self, details=None, *, raw_map=None, side_effect=None):
        token = encode_share_link(details or self.details)
        kwargs = {"side_effect": side_effect} if side_effect else {"return_value": raw_map}
        with patch.object(search.seat_map, "uncached", **kwargs):
            return self.client.get(f"/api/shared-showtime/{token}")

    def test_shared_view_refreshes_one_seat_map_without_a_location_search(self):
        token = encode_share_link(self.details)
        with (
            patch.object(search.seat_map, "uncached", return_value=seat_map(self.seats)) as fetch,
            patch.object(search, "resolve_location") as location,
            patch.object(search, "collect_candidate_showtimes") as collect,
        ):
            page = self.client.get(f"/s/{token}", follow_redirects=False)
            response = self.client.get(f"/api/shared-showtime/{token}")

        self.assertEqual(page.status_code, 200)
        self.assertNotIn("location", page.headers)
        self.assertIn('src="/app.bundle.js"', page.text)
        self.assertEqual(response.status_code, 200)
        match = response.json()["matches"][0]
        self.assertEqual(match["seatMap"]["bestGroup"], ["A1", "A2"])
        self.assertEqual(match["theatre"], {"name": "Cinema", "address": "Main St"})
        self.assertNotIn("zipCode", response.json())
        fetch.assert_called_once_with("showtime-1")
        location.assert_not_called()
        collect.assert_not_called()

    def test_sender_location_and_search_fields_are_rejected(self):
        for field in ("zip", "lat", "lon", "radius", "distanceMiles"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                decode_share_link(raw_token(urlencode({**self.details, field: "12345"})))

    def test_seat_preferences_decode_without_mutating_caller_params(self):
        params = {
            **self.details,
            "seatGrid": "1:2,1:3",
            "adjacentSeats": 3,
            "excludeAccessible": "0",
        }
        snapshot = dict(params)

        shared = decode_share_link(encode_share_link(params))
        self.assertEqual(params, snapshot)
        self.assertEqual(shared.seat_grid, "1:2,1:3")
        self.assertEqual(shared.adjacent_seats, 3)
        self.assertFalse(shared.exclude_accessible)

    def test_js_share_link_roundtrips_through_python_decoder(self):
        payload = {
            "url": (
                "https://movieseatfinder.com/"
                "?adjacentSeats=3&excludeAccessible=0&seatGrid=0:0,7:7,14:14"
            ),
            "match": {
                "amenities": "Reserved seating",
                "date": "2026-10-25",
                "displayTime": "7:30 PM",
                "format": "IMAX with Laser",
                "genres": ["Sci-Fi", "Drama"],
                "movieTitle": "Spirited Away — 千と千尋",
                "poster": "https://images.fandango.com/p.jpg",
                "rating": "PG",
                "runtime": "2h 5m",
                "showtimeHashCode": "showtime-42",
                "theatre": {"address": "1 Main St", "name": "Cinema"},
                "ticketUrl": "https://tickets.fandango.com/order",
            },
        }
        runner = (
            "import { compactShareUrl } from './src/web/scripts/sharing.js';"
            "const { url, match } = JSON.parse(process.argv[1]);"
            "console.log(compactShareUrl(url, match));"
        )
        share_url = subprocess.check_output(
            ["node", "--input-type=module", "-e", runner, json.dumps(payload)],
            cwd=REPO_ROOT,
            text=True,
        ).strip()

        shared = decode_share_link(share_url.rsplit("/", 1)[1])
        self.assertEqual(shared.movie, "Spirited Away — 千と千尋")
        self.assertEqual(shared.showtime, "showtime-42")
        self.assertEqual(shared.adjacent_seats, 3)
        self.assertFalse(shared.exclude_accessible)
        self.assertEqual(shared.seat_grid, "0:0,7:7,14:14")
        self.assertEqual(shared.ticket, "https://tickets.fandango.com/order")

    def test_malformed_and_oversized_links_are_rejected(self):
        bad_tokens = ("bad!", "abc", "a" * 4097, raw_token("x" * 100_000), raw_token("movie=Test"))
        for token in bad_tokens:
            with self.subTest(token=token[:20]), self.assertRaises(ValueError):
                decode_share_link(token)

    def test_no_matching_seats_still_returns_the_live_map(self):
        for unavailable in self.seats:
            unavailable["status"] = "U"
        response = self.fetch_shared(raw_map=seat_map(self.seats))
        self.assertEqual(response.status_code, 200)
        preview = response.json()["matches"][0]["seatMap"]
        self.assertEqual(preview["bestGroup"], [])
        self.assertEqual(len(preview["layout"]["seats"]), 2)

    def test_a_seat_map_without_totals_counts_its_seats(self):
        self.seats[0]["status"] = "R"
        raw_map = seat_map(self.seats)
        del raw_map["totalAvailableSeatCount"], raw_map["totalSeatCount"]

        response = self.fetch_shared(raw_map=raw_map)
        self.assertEqual(response.status_code, 200)
        preview = response.json()["matches"][0]["seatMap"]
        self.assertEqual(preview["availableSeatCount"], 1)
        self.assertEqual(preview["totalSeatCount"], 2)

    def test_unavailable_seat_map_is_an_error_instead_of_a_match(self):
        response = self.fetch_shared(side_effect=httpx2.TimeoutException("upstream timeout"))
        self.assertEqual(response.status_code, 502)

    def test_shared_metadata_cannot_link_to_untrusted_sites(self):
        untrusted = {
            **self.details,
            "ticket": "https://evil.test/pay",
            "poster": "https://evil.test/track",
        }
        response = self.fetch_shared(untrusted, raw_map=seat_map(self.seats))
        match = response.json()["matches"][0]
        self.assertEqual(match["ticketUrl"], "")
        self.assertEqual(match["poster"], "")

    def test_shared_page_sets_noindex_and_escaped_social_preview(self):
        token = encode_share_link({**self.details, "movie": 'The "Odyssey" <Test>'})
        valid = self.client.get(f"/s/{token}")
        self.assertEqual(valid.status_code, 200)
        self.assertEqual(valid.headers["x-robots-tag"], "noindex")
        self.assertIn(
            "<title>The &quot;Odyssey&quot; &lt;Test&gt; · Cinema | Movie Seat Finder</title>",
            valid.text,
        )
        self.assertIn("Sun, Oct 25 at 7 PM", valid.text)

        invalid = self.client.get("/s/not-a-valid-token")
        self.assertEqual(invalid.status_code, 200)
        self.assertEqual(invalid.headers["x-robots-tag"], "noindex")
        self.assertIn("<title>Movie Seat Finder</title>", invalid.text)
