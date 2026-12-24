import base64
import json
import subprocess
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

import requests
from fastapi.testclient import TestClient

from src import application, search
from src.share_links import decode_share_link, encode_share_link
from tests.python.fandango_payloads import seat, seat_map


def token_for(query):
    return base64.urlsafe_b64encode(zlib.compress(query.encode())).decode().rstrip("=")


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
        }
        self.seats = [seat("A1", 0, 1, 0), seat("A2", 0, 2, 10)]

    def test_shared_view_refreshes_one_seat_map_without_a_location_search(self):
        token = token_for(urlencode(self.details))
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
                decode_share_link(token_for(urlencode({**self.details, field: "12345"})))

    def test_seat_preferences_decode_without_a_search_origin(self):
        params = {
            **self.details,
            "seatGrid": "1:2,1:3",
            "adjacentSeats": 3,
            "excludeAccessible": "0",
        }
        snapshot = dict(params)
        token = encode_share_link(params)
        self.assertEqual(params, snapshot)

        shared = decode_share_link(token)
        self.assertEqual(shared.seat_grid, "1:2,1:3")
        self.assertEqual(shared.adjacent_seats, 3)
        self.assertFalse(shared.exclude_accessible)

    def test_js_share_link_roundtrips_through_python_decoder(self):
        repo_root = Path(__file__).resolve().parents[2]
        script = (
            "import { compactShareUrl } from './web/scripts/sharing.js';"
            "const match = {"
            "  amenities: 'Reserved seating', date: '2026-10-25', displayTime: '7:30 PM',"
            "  format: 'IMAX with Laser', genres: ['Sci-Fi', 'Drama'],"
            "  movieTitle: 'Spirited Away — 千と千尋', poster: 'https://images.fandango.com/p.jpg',"
            "  rating: 'PG', runtime: '2h 5m', showtimeHashCode: 'showtime-42',"
            "  theatre: { address: '1 Main St', name: 'Cinema' },"
            "  ticketUrl: 'https://tickets.fandango.com/order'"
            "};"
            "const url = 'https://movieseatfinder.com/?adjacentSeats=3&excludeAccessible=0&seatGrid=0:0,7:7,14:14';"
            "console.log(JSON.stringify(compactShareUrl(url, match)));"
        )
        output = subprocess.check_output(
            ["node", "--input-type=module", "-e", script],
            cwd=repo_root,
            text=True,
        )
        share_url = json.loads(output)
        token = share_url.rsplit("/", 1)[1]
        shared = decode_share_link(token)
        self.assertEqual(shared.movie, "Spirited Away — 千と千尋")
        self.assertEqual(shared.showtime, "showtime-42")
        self.assertEqual(shared.adjacent_seats, 3)
        self.assertFalse(shared.exclude_accessible)
        self.assertEqual(shared.seat_grid, "0:0,7:7,14:14")
        self.assertEqual(shared.ticket, "https://tickets.fandango.com/order")

    def test_malformed_and_oversized_links_are_rejected(self):
        for token in ("bad!", "abc", "a" * 4097, token_for("x" * 100_000), token_for("movie=Test")):
            with self.subTest(token=token[:20]), self.assertRaises(ValueError):
                decode_share_link(token)

    def test_no_matching_seats_still_returns_the_live_map(self):
        for unavailable in self.seats:
            unavailable["status"] = "U"
        with patch.object(search.seat_map, "uncached", return_value=seat_map(self.seats)):
            response = self.client.get(f"/api/shared-showtime/{token_for(urlencode(self.details))}")
        self.assertEqual(response.status_code, 200)
        preview = response.json()["matches"][0]["seatMap"]
        self.assertEqual(preview["bestGroup"], [])
        self.assertEqual(len(preview["layout"]["seats"]), 2)

    def test_a_seat_map_without_totals_counts_its_seats(self):
        self.seats[0]["status"] = "R"
        raw_map = seat_map(self.seats)
        del raw_map["totalAvailableSeatCount"], raw_map["totalSeatCount"]
        with patch.object(search.seat_map, "uncached", return_value=raw_map):
            response = self.client.get(f"/api/shared-showtime/{token_for(urlencode(self.details))}")
        self.assertEqual(response.status_code, 200)
        preview = response.json()["matches"][0]["seatMap"]
        self.assertEqual(preview["availableSeatCount"], 1)
        self.assertEqual(preview["totalSeatCount"], 2)

    def test_unavailable_seat_map_is_an_error_instead_of_a_match(self):
        with patch.object(search.seat_map, "uncached", side_effect=requests.Timeout()):
            response = self.client.get(f"/api/shared-showtime/{token_for(urlencode(self.details))}")
        self.assertEqual(response.status_code, 502)

    def test_shared_metadata_cannot_link_to_untrusted_sites(self):
        details = {
            **self.details,
            "ticket": "https://evil.test/pay",
            "poster": "https://evil.test/track",
        }
        with patch.object(search.seat_map, "uncached", return_value=seat_map(self.seats)):
            response = self.client.get(f"/api/shared-showtime/{token_for(urlencode(details))}")
        match = response.json()["matches"][0]
        self.assertEqual(match["ticketUrl"], "")
        self.assertEqual(match["poster"], "")
