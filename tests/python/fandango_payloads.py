"""Payloads shaped like Fandango's, with every field the app reads."""

from src import fandango


def seat(seat_id, row, column, x, status="A", kind="standard", left="", right=""):
    return {
        "id": seat_id,
        "row": row,
        "column": column,
        "x": x,
        "y": row * 10,
        "width": 8,
        "height": 8,
        "status": status,
        "type": kind,
        "leftNeighbor": left,
        "rightNeighbor": right,
    }


def layout_seat(seat_id, x, y=50, *, matched=False, status="A", kind="standard"):
    return {
        "id": seat_id,
        "matched": matched,
        "status": status,
        "type": kind,
        "x": x,
        "y": y,
        "width": 8,
        "height": 8,
    }


def seat_map(seats):
    return {
        "seats": seats,
        "backgroundSvg": "<svg/>",
        "backgroundWidth": 100,
        "backgroundHeight": 100,
        "mapOffsetX": 0,
        "mapOffsetY": 0,
        "totalAvailableSeatCount": sum(item["status"] == "A" for item in seats),
        "totalSeatCount": len(seats),
    }


def showtime(code, time, film_formats=(), date="2026-07-20"):
    return {
        "type": "available",
        "expired": False,
        "ticketingDate": f"{date}+{time}",
        "showtimeHashCode": code,
        "ticketingJumpPageURL": f"https://tickets.fandango.com/{code}",
        "filmFormat": [{"filterName": name} for name in film_formats],
    }


def amenity_group(amenities, showtimes, reserved=True):
    names = ["Reserved seating", *amenities] if reserved else list(amenities)
    return {
        "amenityString": ", ".join(names),
        "amenities": [{"name": name} for name in names],
        "showtimes": showtimes,
    }


def movie(title, format_header, groups):
    return {
        "title": title,
        "rating": "PG-13",
        "runtime": 120,
        "genres": ["Drama"],
        "poster": {"size": {"300": "https://images.fandango.com/poster.jpg"}},
        "variants": [{"filmFormatHeader": format_header, "amenityGroups": groups}],
    }


def theatre(name, latitude, longitude):
    return {
        "name": name,
        "fullAddress": f"1 Main St, {name}",
        "geo": {"latitude": latitude, "longitude": longitude},
    }


def normalized_theatre(name, raw_movies, *, address="1 Main St", distance=1):
    return {
        "name": name,
        "address": address,
        "distanceMiles": distance,
        "movies": [fandango.normalize_movie(item) for item in raw_movies],
    }
