"""Pure seat-map normalization and matching rules."""

GRID_SIZE = 15
GRID_CELL_COUNT = GRID_SIZE * GRID_SIZE
GRID_BITMAP_BYTES = (GRID_CELL_COUNT + 7) // 8
MAX_ADJACENT_SEATS = 10

ACCESSIBLE_SEAT_TYPES = {"wheelchair", "companion"}
NEIGHBOR_KEYS = ("leftNeighbor", "rightNeighbor")


def parse_seat_grid(value):
    if not value:
        return frozenset()
    cells = set()
    for part in value.split(","):
        pieces = part.split(":")
        if len(pieces) != 2:
            raise ValueError("Invalid seat grid cell.")
        row, col = int(pieces[0]), int(pieces[1])
        if not (0 <= row < GRID_SIZE and 0 <= col < GRID_SIZE):
            raise ValueError("Seat grid cell out of range.")
        cells.add((row, col))
    return frozenset(cells)


def seat_matches_grid(row_position, x_position, selected_cells):
    if not selected_cells:
        return True
    row = min(GRID_SIZE - 1, int(row_position * GRID_SIZE))
    col = min(GRID_SIZE - 1, int(x_position * GRID_SIZE))
    return (row, col) in selected_cells


def normalized_seat_layout(data, matching_blocks):
    seats = data["seats"]
    matched_ids = {seat_id for block in matching_blocks for seat_id in block}
    background_svg = data.get("backgroundSvg")
    if background_svg:
        width = data["backgroundWidth"]
        height = data["backgroundHeight"]
        offset_x = data["mapOffsetX"]
        offset_y = data["mapOffsetY"]
    else:
        first = seats[0]
        min_left = first["x"]
        min_top = first["y"]
        max_right = first["x"] + first["width"]
        max_bottom = first["y"] + first["height"]
        total_width = 0
        total_height = 0
        for seat in seats:
            x = seat["x"]
            y = seat["y"]
            w = seat["width"]
            h = seat["height"]
            if x < min_left:
                min_left = x
            if y < min_top:
                min_top = y
            if x + w > max_right:
                max_right = x + w
            if y + h > max_bottom:
                max_bottom = y + h
            total_width += w
            total_height += h
        content_width = max_right - min_left
        content_height = max_bottom - min_top
        average_seat_size = max(total_width / len(seats), total_height / len(seats))
        padding = max(average_seat_size * 1.75, min(content_width, content_height) * 0.035, 8)
        width = content_width + padding * 2
        height = content_height + padding * 2
        offset_x = padding - min_left
        offset_y = padding - min_top

    layout = {
        "width": width,
        "height": height,
        "seats": [
            {
                "id": seat["id"],
                "type": seat["type"],
                "status": seat["status"],
                "x": seat["x"] + offset_x,
                "y": seat["y"] + offset_y,
                "width": seat["width"],
                "height": seat["height"],
                "matched": seat["id"] in matched_ids,
            }
            for seat in seats
        ],
    }
    if background_svg:
        layout["backgroundSvg"] = background_svg
    return layout


def seat_positioner(seats):
    """Return a function giving a seat's (row, x) position, each scaled to 0..1 across the map."""
    first = seats[0]
    min_row = max_row = first["row"]
    min_x = max_x = first["x"]
    for seat in seats[1:]:
        row = seat["row"]
        x = seat["x"]
        if row < min_row:
            min_row = row
        elif row > max_row:
            max_row = row
        if x < min_x:
            min_x = x
        elif x > max_x:
            max_x = x
    row_span = max(max_row - min_row, 1)
    x_span = max(max_x - min_x, 1)

    def position(seat):
        return (seat["row"] - min_row) / row_span, (seat["x"] - min_x) / x_span

    return position


def neighbor_ids(seat):
    return {seat[key] for key in NEIGHBOR_KEYS}


def seats_touch(left, right, use_links):
    """Whether `right` sits directly to the right of `left` in the same row.

    Some seat maps number columns straight across an aisle; only their neighbor links show the gap.
    """
    if right["column"] != left["column"] + 1:
        return False
    if not use_links:
        return True
    return left["id"] in neighbor_ids(right) or right["id"] in neighbor_ids(left)


def adjacent_blocks(seats, min_adjacent, selected_cells, exclude_accessible, *, position=None):
    """Return runs of adjacent available seat ids, one list per run."""
    available = [
        seat
        for seat in seats
        if seat["status"] == "A"
        and not (exclude_accessible and seat["type"] in ACCESSIBLE_SEAT_TYPES)
    ]
    if not available:
        return []
    # Maps without any neighbor links fall back to consecutive columns alone.
    use_links = any(seat[key] for seat in seats for key in NEIGHBOR_KEYS)
    position = position or seat_positioner(seats)
    by_row = {}
    for seat in available:
        row_position, x_position = position(seat)
        if not seat_matches_grid(row_position, x_position, selected_cells):
            continue
        by_row.setdefault(seat["row"], []).append(seat)

    blocks = []
    for row_seats in by_row.values():
        row_seats.sort(key=lambda seat: seat["column"])
        current = []
        for seat in row_seats:
            if current and not seats_touch(current[-1], seat, use_links):
                if len(current) >= min_adjacent:
                    blocks.append(current)
                current = []
            current.append(seat)
        if len(current) >= min_adjacent:
            blocks.append(current)

    return [[seat["id"] for seat in block] for block in blocks]


def ranked_adjacent_groups(seats, blocks, group_size, selected_cells, *, position=None):
    """Return exact-size adjacent groups, closest to the requested region first."""
    if not blocks:
        return []
    seat_by_id = {seat["id"]: seat for seat in seats}
    position = position or seat_positioner(seats)

    if selected_cells:
        row_sum = 0.0
        col_sum = 0.0
        for row, column in selected_cells:
            row_sum += (row + 0.5) / GRID_SIZE
            col_sum += (column + 0.5) / GRID_SIZE
        cell_count = len(selected_cells)
        target_row = row_sum / cell_count
        target_x = col_sum / cell_count
    else:
        target_row = target_x = 0.5

    groups = []
    for block in blocks:
        block_positions = [position(seat_by_id[seat_id]) for seat_id in block]
        for start in range(len(block) - group_size + 1):
            window = block_positions[start : start + group_size]
            row_position = sum(row for row, _ in window) / group_size
            x_position = sum(x for _, x in window) / group_size
            distance = (row_position - target_row) ** 2 + (x_position - target_x) ** 2
            groups.append((distance, block[start : start + group_size]))

    groups.sort()
    return [group for _, group in groups]


def seat_map_match(
    data,
    min_adjacent,
    selected_cells,
    exclude_accessible,
    *,
    include_layout=True,
    require_match=True,
):
    seats = data["seats"]
    if not seats:
        return None
    position = seat_positioner(seats)
    blocks = adjacent_blocks(
        seats, min_adjacent, selected_cells, exclude_accessible, position=position
    )
    if require_match and not blocks:
        # Most seat maps don't match; skip building a layout nobody will see.
        return None
    return seat_map_preview(
        data,
        blocks,
        min_adjacent,
        selected_cells,
        position=position,
        include_layout=include_layout,
    )


def seat_map_preview(
    data,
    blocks,
    min_adjacent,
    selected_cells,
    *,
    position=None,
    include_layout=True,
):
    """Build the match summary and optional layout from `adjacent_blocks` output."""
    seats = data["seats"]
    matching_groups = ranked_adjacent_groups(
        seats, blocks, min_adjacent, selected_cells, position=position
    )
    available_count = data.get("totalAvailableSeatCount")
    if available_count is None:
        available_count = sum(seat["status"] == "A" for seat in seats)
    result = {
        "availableSeatCount": available_count,
        "totalSeatCount": data.get("totalSeatCount", len(seats)),
        "matchingGroups": matching_groups,
        "bestGroup": matching_groups[0] if matching_groups else [],
    }
    if include_layout:
        result["layout"] = normalized_seat_layout(data, blocks)
    return result
