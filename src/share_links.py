"""Compressed showtime links contain public metadata and seat preferences only."""

import base64
import re
import zlib
from datetime import date
from typing import Annotated
from urllib.parse import parse_qsl, urlencode

from pydantic import BaseModel, Field, StringConstraints

from .seat_matching import (
    GRID_BITMAP_BYTES,
    GRID_CELL_COUNT,
    GRID_SIZE,
    MAX_ADJACENT_SEATS,
    parse_seat_grid,
)

MAX_TOKEN_LENGTH = 4096
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


def base64_url(data):
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


GRID_AREA_TOKEN_LENGTH = len(base64_url(bytes(GRID_BITMAP_BYTES)))
GRID_AREA_PATTERN = re.compile(rf"[A-Za-z0-9_-]{{{GRID_AREA_TOKEN_LENGTH}}}")


class SharedShowtime(BaseModel, extra="forbid"):
    movie: Text
    theatre: Text
    address: str = Field(default="", max_length=300)
    amenities: str = Field(default="", max_length=500)
    show_date: date = Field(alias="date")
    time: Text
    format: Text
    showtime: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,200}$")]
    ticket: str = Field(default="", max_length=2000)
    poster: str = Field(default="", max_length=2000)
    rating: str = Field(default="", max_length=20)
    runtime: str = Field(default="", max_length=40)
    genres: str = Field(default="", max_length=200)
    adjacent_seats: int = Field(default=2, alias="adjacentSeats", ge=1, le=MAX_ADJACENT_SEATS)
    exclude_accessible: bool = Field(default=True, alias="excludeAccessible")
    seat_grid: str = Field(default="", alias="seatGrid")


def unpack_seat_grid(area):
    if not area:
        return ""
    if not GRID_AREA_PATTERN.fullmatch(area):
        raise ValueError("Invalid seat area")
    bitmap = base64.urlsafe_b64decode(area + "=" * (-len(area) % 4))
    return ",".join(
        f"{index // GRID_SIZE}:{index % GRID_SIZE}"
        for index in range(GRID_CELL_COUNT)
        if bitmap[index // 8] & (1 << (index % 8))
    )


def decode_share_link(token):
    try:
        if not re.fullmatch(rf"[A-Za-z0-9_-]{{1,{MAX_TOKEN_LENGTH}}}", token):
            raise ValueError
        compressed = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
        decoder = zlib.decompressobj()
        raw = decoder.decompress(compressed, 8193)
        if len(raw) > 8192 or not decoder.eof or decoder.unused_data:
            raise ValueError
        params = dict(parse_qsl(raw.decode("utf-8"), keep_blank_values=True, max_num_fields=16))
        shared = SharedShowtime.model_validate(params)
        shared.seat_grid = unpack_seat_grid(shared.seat_grid)
        return shared
    except (ValueError, zlib.error) as error:
        raise ValueError(
            "This shared showtime link is invalid. Please create a new link."
        ) from error


def pack_seat_grid(seat_grid):
    bitmap = bytearray(GRID_BITMAP_BYTES)
    for row, column in parse_seat_grid(seat_grid):
        index = row * GRID_SIZE + column
        bitmap[index // 8] |= 1 << (index % 8)
    return base64_url(bytes(bitmap))


def encode_share_link(params):
    """Encode share-link fields (using URL aliases like adjacentSeats) into a share token."""
    payload = dict(params)
    if payload["seatGrid"]:
        payload["seatGrid"] = pack_seat_grid(payload["seatGrid"])
    return base64_url(zlib.compress(urlencode(payload).encode("utf-8"), level=9))
