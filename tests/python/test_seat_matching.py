"""Tests for seat-grid parsing, adjacency, ranking, and layout normalization."""

import unittest

from src import seat_matching
from tests.python.fandango_payloads import seat, seat_map


def linked_seat(seat_id, column, left, right):
    """An available row-0 seat with Fandango's neighbor links ("" means none)."""
    return seat(seat_id, 0, column, column * 10, left=left, right=right)


class SeatGridParsingTests(unittest.TestCase):
    def test_empty_grid_returns_empty_frozenset(self):
        self.assertEqual(seat_matching.parse_seat_grid(""), frozenset())

    def test_valid_grid_deduplicates_cells_into_frozenset(self):
        parsed = seat_matching.parse_seat_grid("1:2,3:4,1:2")
        self.assertIsInstance(parsed, frozenset)
        self.assertEqual(parsed, frozenset({(1, 2), (3, 4)}))

    def test_malformed_or_out_of_range_cells_are_rejected(self):
        for bad in ("15:0", "0:15", "-1:0", "1:2:3", "abc"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                seat_matching.parse_seat_grid(bad)


class SeatSelectionTests(unittest.TestCase):
    def setUp(self):
        self.seats = [
            seat("A1", 0, 1, 10),
            seat("A2", 0, 2, 20),
            seat("A3", 0, 3, 30, status="U"),
            seat("B1", 1, 1, 10, kind="wheelchair"),
            seat("B2", 1, 2, 20),
            seat("B3", 1, 3, 30, kind="companion"),
        ]

    def test_adjacent_blocks_require_available_contiguous_seats(self):
        blocks = seat_matching.adjacent_blocks(self.seats, 2, frozenset(), False)
        self.assertIn(["A1", "A2"], blocks)

    def test_seats_on_either_side_of_an_aisle_are_not_adjacent(self):
        seats = [
            linked_seat("A5", 12, "A6", ""),
            linked_seat("A4", 13, "", "A3"),
            linked_seat("A3", 14, "A4", "A2"),
            linked_seat("A2", 15, "A3", ""),
        ]
        blocks = seat_matching.adjacent_blocks(seats, 2, frozenset(), False)
        self.assertEqual(blocks, [["A4", "A3", "A2"]])

    def test_empty_neighbor_links_fall_back_to_consecutive_columns(self):
        seats = [linked_seat(f"A{column}", column, "", "") for column in (1, 2, 3)]
        blocks = seat_matching.adjacent_blocks(seats, 2, frozenset(), False)
        self.assertEqual(blocks, [["A1", "A2", "A3"]])

    def test_accessible_seats_can_be_excluded(self):
        blocks = seat_matching.adjacent_blocks(self.seats, 1, frozenset(), True)
        seat_ids = {seat_id for block in blocks for seat_id in block}
        self.assertNotIn("B1", seat_ids)
        self.assertNotIn("B3", seat_ids)
        self.assertIn("B2", seat_ids)

    def test_only_seats_in_the_selected_region_can_match(self):
        blocks = seat_matching.adjacent_blocks(self.seats, 1, frozenset({(14, 7)}), False)
        self.assertEqual(blocks, [["B2"]])

    def test_groups_are_ranked_closest_to_the_target_first(self):
        seats = [seat(f"A{column}", 0, column, column * 10) for column in range(1, 5)]

        center_groups = seat_matching.ranked_adjacent_groups(
            seats, [["A1", "A2", "A3", "A4"]], 2, frozenset()
        )
        self.assertEqual(center_groups[0], ["A2", "A3"])
        self.assertCountEqual(center_groups, [["A1", "A2"], ["A2", "A3"], ["A3", "A4"]])

        right_groups = seat_matching.ranked_adjacent_groups(
            seats, [["A1", "A2", "A3", "A4"]], 2, frozenset({(0, 14)})
        )
        self.assertEqual(right_groups, [["A3", "A4"], ["A2", "A3"], ["A1", "A2"]])


class SeatLayoutAndMatchTests(unittest.TestCase):
    def test_layout_without_background_svg_computes_padded_bounds(self):
        raw = {"seats": [seat("A1", 0, 1, 10), seat("A2", 0, 2, 26)]}
        layout = seat_matching.normalized_seat_layout(raw, [["A1", "A2"]])

        self.assertNotIn("backgroundSvg", layout)
        self.assertGreater(layout["width"], 24)
        self.assertGreater(layout["height"], 8)
        self.assertTrue(all(item["matched"] for item in layout["seats"]))

    def test_seat_map_match_can_omit_layout_or_allow_zero_matches(self):
        raw = seat_map([seat("A1", 0, 1, 10), seat("A2", 0, 2, 20)])
        compact = seat_matching.seat_map_match(raw, 2, frozenset(), True, include_layout=False)
        self.assertEqual(compact["bestGroup"], ["A1", "A2"])
        self.assertNotIn("layout", compact)

        sold_out = seat_map([seat("A1", 0, 1, 10, status="U")])
        self.assertIsNone(seat_matching.seat_map_match(sold_out, 1, frozenset(), True))
        preview = seat_matching.seat_map_match(sold_out, 1, frozenset(), True, require_match=False)
        self.assertEqual(preview["bestGroup"], [])
        self.assertEqual(len(preview["layout"]["seats"]), 1)
