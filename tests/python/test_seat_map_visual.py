import unittest

from src.mcp_server.seat_map_visual import render_seat_map_svg, render_svg_png
from tests.python.fandango_payloads import layout_seat


class SeatMapVisualTests(unittest.TestCase):
    def test_svg_groups_seat_glows_and_renders_fallback_screen(self):
        layout = {
            "width": 100,
            "height": 80,
            "seats": [
                layout_seat("A1", 20, y=20, matched=True, kind="wheelchair"),
                layout_seat("A2", 32, y=20, kind="companion"),
            ],
        }
        svg = render_seat_map_svg(
            layout, available_count=2, total_count=2, accessible_seats_excluded=False
        )

        self.assertIn("SCREEN", svg)
        self.assertIn("Accessible", svg)
        self.assertEqual(svg.count('filter="url(#seat-glow)"'), 1)
        self.assertTrue(render_svg_png(svg).startswith(b"\x89PNG"))

    def test_svg_embeds_background_and_notes_excluded_accessible_seats(self):
        layout = {
            "width": 100,
            "height": 80,
            "backgroundSvg": "<svg/>",
            "seats": [layout_seat("A1", 20, y=20, matched=True)],
        }
        svg = render_seat_map_svg(
            layout, available_count=1, total_count=1, accessible_seats_excluded=True
        )

        self.assertNotIn("SCREEN", svg)
        self.assertIn("Unavailable / excluded", svg)
        self.assertIn("data:image/svg+xml;base64,", svg)
        self.assertTrue(render_svg_png(svg).startswith(b"\x89PNG"))

    def test_svg_rejects_empty_or_non_positive_layouts(self):
        with self.assertRaises(ValueError):
            render_seat_map_svg(
                {"width": 100, "height": 80, "seats": []},
                available_count=0,
                total_count=0,
                accessible_seats_excluded=True,
            )
        with self.assertRaises(ValueError):
            render_seat_map_svg(
                {
                    "width": 0,
                    "height": 0,
                    "seats": [
                        {
                            **layout_seat("A1", 0, y=0),
                            "width": 0,
                            "height": 0,
                        }
                    ],
                },
                available_count=1,
                total_count=1,
                accessible_seats_excluded=True,
            )
