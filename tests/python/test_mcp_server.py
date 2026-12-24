import base64
import unittest
from datetime import date
from unittest.mock import patch

from fastapi.testclient import TestClient

from src import search
from src import server as entrypoint
from src.mcp_server import server
from src.search import Area, InputError, Search
from src.share_links import decode_share_link
from tests.python.fandango_payloads import (
    amenity_group,
    layout_seat,
    movie,
    normalized_theatre,
    seat,
    seat_map,
    showtime,
)


def sample_seat_layout():
    return {
        "width": 100,
        "height": 100,
        "backgroundSvg": "<svg>large payload</svg>",
        "seats": [
            layout_seat("H10", 40, matched=True),
            layout_seat("H11", 50, matched=True),
            layout_seat("A1", 10, y=10, status="S"),
        ],
    }


def sample_search_result(**overrides):
    result = {
        "matches": [
            {
                "theatre": {"name": "Test Cinema", "address": "1 Main St", "distanceMiles": 2.5},
                "movieTitle": "The Odyssey",
                "date": "2026-08-04",
                "displayTime": "7:30 PM",
                "format": "IMAX",
                "amenities": "IMAX with Laser",
                "ticketUrl": "https://tickets.fandango.com/order",
                "showtimeHashCode": "showtime-123",
                "seatMap": {
                    "availableSeatCount": 42,
                    "totalSeatCount": 100,
                    "matchingGroups": [["H10", "H11"]],
                    "bestGroup": ["H10", "H11"],
                    "layout": sample_seat_layout(),
                },
            }
        ],
        "checkedShowtimes": 7,
        "checkedSeatMaps": 3,
        "failedSeatMaps": 0,
        "capped": False,
        "hasNextPage": False,
    }
    return {**result, **overrides}


def sample_search():
    return Search(
        area=Area(radius=25, zip_code="10023"),
        movie="The Odyssey",
        adjacent_seats=2,
        seat_grid="6:6,6:7",
    )


def sample_movie_info(movie_count):
    return {
        "place": "New York, NY 10023",
        "startDate": "2026-08-04",
        "endDate": "2026-08-04",
        "theatres": [{"name": "Test Cinema", "distanceMiles": 2.54}],
        "movies": [
            {
                "title": f"Movie {number}",
                "dates": ["2026-08-04"],
                "formats": ["Standard"],
                "theatres": ["Test Cinema"],
            }
            for number in range(movie_count)
        ],
    }


class McpProtocolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client_context = TestClient(entrypoint.app)
        cls.client = cls.client_context.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client_context.__exit__(None, None, None)

    def mcp_headers(self, **extra):
        return {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "MCP-Protocol-Version": "2025-06-18",
            **extra,
        }

    def post_rpc(self, method, params=None, *, request_id=1, headers=None):
        return self.client.post(
            "/mcp",
            headers=headers or self.mcp_headers(),
            json={"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}},
        )

    def call_tool(self, name, arguments):
        response = self.post_rpc("tools/call", {"name": name, "arguments": arguments})
        self.assertEqual(response.status_code, 200)
        return response.json()["result"]

    def modern_request(self, method, params):
        meta = {
            "io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "1"},
            "io.modelcontextprotocol/clientCapabilities": {},
        }
        return self.post_rpc(
            method,
            {**params, "_meta": meta},
            request_id=5,
            headers=self.mcp_headers(
                **{"MCP-Protocol-Version": "2026-07-28", "Mcp-Method": method}
            ),
        )

    def test_client_can_discover_the_discovery_and_search_tools(self):
        response = self.post_rpc("tools/list")
        self.assertEqual(response.status_code, 200)
        tool_names = {tool["name"] for tool in response.json()["result"]["tools"]}
        self.assertEqual(
            tool_names,
            {"get_location_and_movie_info", "find_movie_seats", "show_movie_seat_map"},
        )

    def test_change_notifications_are_neither_advertised_nor_served(self):
        discovery = self.modern_request("server/discover", {}).json()["result"]
        self.assertFalse(discovery["capabilities"]["tools"]["listChanged"])

        response = self.modern_request(
            "subscriptions/listen", {"notifications": {"toolsListChanged": True}}
        )
        self.assertEqual(response.json()["error"]["code"], -32601)

    def test_browser_and_non_browser_get_and_head_requests(self):
        stream_get = self.client.get("/mcp", headers={"Accept": "text/event-stream"})
        self.assertEqual(stream_get.status_code, 405)
        self.assertEqual(stream_get.headers["allow"], "POST")

        stream_head = self.client.head("/mcp", headers={"Accept": "text/event-stream"})
        self.assertEqual(stream_head.status_code, 405)

        browser_get = self.client.get("/mcp", headers={"Accept": "text/html"})
        self.assertEqual(browser_get.status_code, 200)
        self.assertEqual(browser_get.headers["x-robots-tag"], "noindex")
        self.assertIn('<meta name="robots" content="noindex">', browser_get.text)
        self.assertIn("Movie Seat Finder MCP", browser_get.text)

        browser_head = self.client.head("/mcp", headers={"Accept": "text/html"})
        self.assertEqual(browser_head.status_code, 200)
        self.assertEqual(browser_head.text, "")

    def test_security_headers_apply_to_both_website_and_mcp(self):
        responses = [
            self.client.get("/"),
            self.client.get("/mcp", headers={"Accept": "text/html"}),
            self.client.get("/mcp", headers={"Accept": "text/event-stream"}),
            self.post_rpc("tools/list"),
        ]
        for response in responses:
            self.assertEqual(response.headers["x-content-type-options"], "nosniff")
            self.assertEqual(response.headers["referrer-policy"], "no-referrer")
            self.assertEqual(response.headers["cross-origin-opener-policy"], "same-origin")
            self.assertIn(
                "require-trusted-types-for 'script'",
                response.headers["content-security-policy"],
            )

    def test_discovery_format_query_matches_all_imax_variants(self):
        odyssey = movie(
            "The Odyssey",
            "Premium Format",
            [
                amenity_group(
                    ["IMAX"], [showtime("plain", "18:00", film_formats=["IMAX"], date="2026-08-04")]
                ),
                amenity_group(
                    ["IMAX with Laser"],
                    [showtime("laser", "19:00", film_formats=["IMAX"], date="2026-08-04")],
                ),
                amenity_group(
                    ["IMAX 70mm"],
                    [showtime("imax70", "20:00", film_formats=["IMAX"], date="2026-08-04")],
                ),
                amenity_group(
                    ["Dolby Cinema"],
                    [showtime("dolby", "21:00", film_formats=["Dolby Cinema"], date="2026-08-04")],
                ),
            ],
        )
        lincoln = normalized_theatre(
            "Lincoln Square", [odyssey], address="1998 Broadway", distance=0.4
        )
        with (
            patch.object(search, "us_today", return_value=date(2026, 7, 1)),
            patch.object(
                search,
                "resolve_search_location",
                return_value=("10023", (40.77, -73.98), "New York, NY 10023"),
            ),
            patch.object(
                search, "fandango_theatres_by_date", return_value={"2026-08-04": [lincoln]}
            ),
        ):
            result = self.call_tool(
                "get_location_and_movie_info",
                {"zip_code": "10023", "start_date": "2026-08-04", "format_query": "IMAX"},
            )

        self.assertFalse(result["isError"])
        self.assertEqual(
            result["structuredContent"]["movies"][0]["formats"],
            ["IMAX", "IMAX 70mm", "IMAX with Laser"],
        )

    @patch.object(search, "find_seat_matches", return_value=sample_search_result())
    def test_client_can_call_the_tool_and_receive_structured_ticket_options(
        self, find_seat_matches
    ):
        result = self.call_tool(
            "find_movie_seats",
            {
                "movie": "The Odyssey",
                "start_date": "2026-08-04",
                "end_date": "2026-08-06",
                "zip_code": "10023",
                "movie_formats": ["IMAX", "IMAX 70mm"],
                "seat_region": {"row_min": 11, "row_max": 12, "column_min": 6, "column_max": 8},
                "adjacent_seats": 2,
            },
        )

        self.assertFalse(result["isError"])
        option = result["structuredContent"]["options"][0]
        self.assertEqual(option["bestGroup"], ["H10", "H11"])
        self.assertEqual(option["matchingSeatCount"], 2)
        self.assertEqual(option["ticketUrl"], "https://tickets.fandango.com/order")

        shared = decode_share_link(option["seatMapUrl"].rsplit("/", 1)[1])
        self.assertEqual(shared.showtime, "showtime-123")
        self.assertEqual(shared.seat_grid, "10:5,10:6,10:7,11:5,11:6,11:7")
        self.assertEqual(shared.ticket, "")
        self.assertEqual(shared.address, "")
        self.assertEqual(shared.amenities, "")

        passed_search = find_seat_matches.call_args.args[0]
        self.assertEqual(passed_search.seat_grid, "10:5,10:6,10:7,11:5,11:6,11:7")
        self.assertEqual(passed_search.requested_format, "IMAX,IMAX 70mm")
        self.assertFalse(find_seat_matches.call_args.kwargs["include_layout"])

    @patch.object(
        search,
        "find_seat_matches",
        side_effect=InputError("Latest time must be on or after earliest time."),
    )
    def test_expected_search_errors_reach_the_model_without_logging_a_crash(
        self, _find_seat_matches
    ):
        with self.assertNoLogs(level="ERROR"):
            result = self.call_tool(
                "find_movie_seats",
                {
                    "movie": "The Odyssey",
                    "start_date": "2026-08-04",
                    "zip_code": "10023",
                    "movie_formats": [],
                    "seat_region": None,
                    "adjacent_seats": 2,
                },
            )

        self.assertTrue(result["isError"])
        self.assertIn(
            "Latest time must be on or after earliest time.", result["content"][0]["text"]
        )

    @patch.object(search, "seat_map")
    @patch.object(
        search,
        "seat_map_match",
        return_value=sample_search_result()["matches"][0]["seatMap"],
    )
    def test_client_receives_an_image_and_structured_seat_map_fallback(self, match_mock, seat_mock):
        seat_mock.uncached.return_value = seat_map([seat("H10", 0, 1, 0)])
        seat_map_url = server.seat_map_url(sample_search_result()["matches"][0], sample_search())

        result = self.call_tool("show_movie_seat_map", {"seat_map_url": seat_map_url})

        self.assertFalse(result["isError"])
        self.assertEqual([item["type"] for item in result["content"]], ["image", "text"])
        self.assertEqual(result["content"][0]["mimeType"], "image/png")
        self.assertTrue(base64.b64decode(result["content"][0]["data"]).startswith(b"\x89PNG"))
        self.assertIn("Best matching group: H10-H11", result["content"][1]["text"])
        self.assertEqual(result["structuredContent"]["matchingGroups"], [["H10", "H11"]])
        match_mock.assert_called_once_with(
            seat_mock.uncached.return_value,
            2,
            frozenset({(6, 6), (6, 7)}),
            True,
            require_match=True,
        )

    def test_an_invalid_seat_map_url_asks_for_the_exact_link(self):
        for bad_url in ("https://movieseatfinder.com/s/not-a-link", "https://evil.test/s/abc"):
            with self.subTest(bad_url=bad_url):
                result = self.call_tool("show_movie_seat_map", {"seat_map_url": bad_url})
                self.assertTrue(result["isError"])
                self.assertIn("That seatMapUrl is invalid", result["content"][0]["text"])

    @patch.object(search, "seat_map")
    @patch.object(
        search,
        "seat_map_match",
        return_value=sample_search_result()["matches"][0]["seatMap"],
    )
    @patch.object(server, "render_svg_png", side_effect=RuntimeError("renderer failed"))
    def test_render_failure_returns_a_tool_error(self, _render, _match, seat_mock):
        seat_mock.uncached.return_value = seat_map([seat("H10", 0, 1, 0)])
        seat_map_url = server.seat_map_url(sample_search_result()["matches"][0], sample_search())

        result = self.call_tool("show_movie_seat_map", {"seat_map_url": seat_map_url})
        self.assertTrue(result["isError"])
        self.assertIn("Could not render the seat map image", result["content"][0]["text"])


class CompactSearchResultsTests(unittest.TestCase):
    def test_a_complete_search_has_no_message(self):
        compact = server.compact_search_results(sample_search_result(), sample_search())
        self.assertNotIn("message", compact)

    def test_capped_search_says_how_much_was_checked(self):
        result = sample_search_result(capped=True, checkedSeatMaps=150, checkedShowtimes=400)
        compact = server.compact_search_results(result, sample_search())
        self.assertIn(
            "Only the first 150 of 400 candidate showtimes were checked", compact["message"]
        )

    def test_failed_seat_maps_still_reports_cap_and_uses_singular_noun(self):
        result = sample_search_result(
            failedSeatMaps=1, capped=True, checkedSeatMaps=150, checkedShowtimes=400
        )
        compact = server.compact_search_results(result, sample_search())
        self.assertIn("1 seat map couldn't be checked", compact["message"])
        self.assertIn(
            "Only the first 150 of 400 candidate showtimes were checked", compact["message"]
        )

    def test_a_full_page_says_more_showtimes_exist(self):
        compact = server.compact_search_results(
            sample_search_result(hasNextPage=True), sample_search()
        )
        self.assertIn("More matching showtimes exist", compact["message"])

    def test_a_search_with_no_showtimes_points_back_to_discovery(self):
        compact = server.compact_search_results(
            sample_search_result(matches=[], checkedShowtimes=0), sample_search()
        )
        self.assertEqual(compact["options"], [])
        self.assertIn("No The Odyssey showtimes match", compact["message"])
        self.assertIn("get_location_and_movie_info", compact["message"])


class CompactMovieInfoTests(unittest.TestCase):
    def test_a_short_list_names_each_movies_theatres(self):
        compact = server.compact_movie_info(
            sample_movie_info(2), Area(radius=25, zip_code="10023"), "", ""
        )
        self.assertEqual(compact["theatres"], [{"name": "Test Cinema", "distanceMiles": 2.5}])
        self.assertEqual(
            compact["movies"][0],
            {"title": "Movie 0", "formats": ["Standard"], "theatres": ["Test Cinema"]},
        )

    def test_a_long_list_counts_theatres_instead(self):
        compact = server.compact_movie_info(
            sample_movie_info(6), Area(radius=25, zip_code="10023"), "", ""
        )
        self.assertEqual(compact["movies"][0]["theatreCount"], 1)
        self.assertNotIn("theatres", compact["movies"][0])

    def test_no_match_says_what_was_not_found(self):
        compact = server.compact_movie_info(
            sample_movie_info(0), Area(radius=25, zip_code="10023"), "wicked", ""
        )
        self.assertIn('Nothing matching "wicked" is showing within 25 miles', compact["message"])
