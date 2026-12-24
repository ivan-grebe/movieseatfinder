"""Render the website seat-map layout as a dark MCP image."""

import base64
import math
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from resvg import render, usvg

from ..seat_matching import ACCESSIBLE_SEAT_TYPES

OUTPUT_SCALE = 2
CANVAS_WIDTH = 642
CONTENT_WIDTH = 620
WRAPPER_PADDING = 10
BORDER = 1
INNER_OFFSET = WRAPPER_PADDING + BORDER

_FONT_PATH = Path(__file__).with_name("fonts") / "inter-variable.ttf"
# `resvg`'s `usvg.Options` is thread-bound (PyO3 unsendable); one worker thread loads the font once.
_RENDER_POOL = ThreadPoolExecutor(max_workers=1)
_RENDER_OPTIONS = None
TITLE_TEXT_STYLE = (
    "fill:#f1f5f9;font-family:'Inter Variable',sans-serif;font-size:11px;font-weight:850"
)
COUNT_TEXT_STYLE = (
    "fill:#aebacd;"
    "font-family:'Inter Variable',sans-serif;font-size:11px;font-weight:750;font-variant-numeric:tabular-nums"
)
LEGEND_TEXT_STYLE = (
    "fill:#aebacd;font-family:'Inter Variable',sans-serif;font-size:11px;font-weight:400"
)
ROW_LABEL_TEXT_STYLE = "fill:#aebacd;font-family:'Inter Variable',sans-serif;font-weight:750"
SCREEN_TEXT_STYLE = (
    "fill:#e8b4bd;"
    "font-family:'Inter Variable',sans-serif;font-size:9px;font-weight:900;letter-spacing:1.44px"
)


def _render_options():
    global _RENDER_OPTIONS
    if _RENDER_OPTIONS is None:
        options = usvg.Options.default()
        options.load_font_file(str(_FONT_PATH))
        _RENDER_OPTIONS = options
    return _RENDER_OPTIONS


def _embedded_svg(svg):
    encoded = base64.b64encode(svg.encode("utf-8")).decode("ascii")
    return f"data:image/svg+xml;base64,{encoded}"


def _seat_paths(seat, stroke_width, accessible_seats_excluded):
    x = seat["x"]
    y = seat["y"]
    width = seat["width"]
    height = seat["height"]
    top_radius = min(3 * stroke_width, width / 2, height / 2)
    bottom_radius = min(5 * stroke_width, width / 2, height / 2)
    source_available = seat["status"] == "A"
    accessible = seat["type"] in ACCESSIBLE_SEAT_TYPES
    excluded = source_available and accessible and accessible_seats_excluded
    available = source_available and not excluded
    matched = seat["matched"]

    if matched and accessible:
        fill = "url(#matched-accessible)"
        stroke = "url(#matched-accessible-border)"
        glow_fill = "url(#matched-accessible-glow)"
    elif matched:
        fill = "#ef4444"
        stroke = "#fca5a5"
        glow_fill = "rgba(239,68,68,.66)"
    elif available and accessible:
        fill = "#3b82f6"
        stroke = "#93c5fd"
        glow_fill = "rgba(59,130,246,.66)"
    elif available:
        fill = "#f8fafc"
        stroke = "#cbd5e1"
        glow_fill = ""
    else:
        fill = "#475569"
        stroke = "#64748b"
        glow_fill = ""

    right = x + width
    bottom = y + height
    seat_path = (
        f"M{x + top_radius:g},{y:g} H{right - top_radius:g} "
        f"Q{right:g},{y:g} {right:g},{y + top_radius:g} "
        f"V{bottom - bottom_radius:g} Q{right:g},{bottom:g} {right - bottom_radius:g},{bottom:g} "
        f"H{x + bottom_radius:g} Q{x:g},{bottom:g} {x:g},{bottom - bottom_radius:g} "
        f"V{y + top_radius:g} Q{x:g},{y:g} {x + top_radius:g},{y:g} Z"
    )
    glow = (
        f'<path d="{seat_path}" fill="{glow_fill}" stroke="{glow_fill}" '
        f'stroke-width="{stroke_width * 4:g}"/>'
        if glow_fill
        else ""
    )
    seat_node = (
        f'<path d="{seat_path}" fill="{fill}" stroke="{stroke}" stroke-width="{stroke_width:g}"/>'
    )
    return glow, seat_node


def _row_labels_svg(seats):
    """Write each row's letters beside its leftmost seat, so seat labels like E8 can be found."""
    leftmost = {}
    for seat in seats:
        label = re.match(r"[A-Za-z]+", seat["id"])
        if not label:
            continue
        current = leftmost.get(label[0])
        if current is None or seat["x"] < current["x"]:
            leftmost[label[0]] = seat

    nodes = []
    for label, seat in leftmost.items():
        nodes.append(
            f'<text x="{seat["x"] - seat["width"] * 0.25:g}" '
            f'y="{seat["y"] + seat["height"] * 0.75:g}" text-anchor="end" '
            f'style="{ROW_LABEL_TEXT_STYLE};font-size:{seat["height"] * 0.7:g}px">{label}</text>'
        )
    return "".join(nodes)


def _legend_item(x, label, fill, stroke):
    return (
        f'<rect x="{x:g}" y="0" width="12" height="12" rx="3" '
        f'fill="{fill}" stroke="{stroke}" stroke-width="1"/>'
        + f'<text x="{x + 17:g}" y="10" style="{LEGEND_TEXT_STYLE}">{label}</text>'
    )


def _legend_svg(accessible_seats_excluded):
    items = [("Available", "#f8fafc", "#cbd5e1")]
    if not accessible_seats_excluded:
        items.append(("Accessible", "#3b82f6", "#93c5fd"))
    items.extend(
        [
            (
                "Unavailable / excluded" if accessible_seats_excluded else "Unavailable",
                "#475569",
                "#64748b",
            ),
            ("Matches", "#ef4444", "#fca5a5"),
        ]
    )
    gap = 7
    cursor = INNER_OFFSET
    nodes = []
    for label, fill, stroke in items:
        nodes.append(_legend_item(cursor, label, fill, stroke))
        cursor += 17 + len(label) * 6.1 + gap
    return f"<g>{''.join(nodes)}</g>"


def render_seat_map_svg(layout, available_count, total_count, accessible_seats_excluded):
    seats = layout["seats"]
    if not seats:
        raise ValueError("Seat map layout has no seats.")

    layout_width = max(layout["width"], max(seat["x"] + seat["width"] for seat in seats))
    layout_height = max(layout["height"], max(seat["y"] + seat["height"] for seat in seats))
    if layout_width <= 0 or layout_height <= 0:
        raise ValueError("Seat map layout dimensions must be positive.")
    background_svg = layout.get("backgroundSvg")

    layout_aspect = layout_width / layout_height
    stage_width = CONTENT_WIDTH
    stage_height = max(stage_width / layout_aspect, 150)
    stage_x = INNER_OFFSET
    screen_y = 29
    stage_y = 29 if background_svg else 57
    legend_y = stage_y + stage_height + 8
    canvas_height = math.ceil(legend_y + 12 + INNER_OFFSET)
    stroke_width = max(layout_width / CONTENT_WIDTH, 0.01)

    glow_nodes = []
    seat_nodes = []
    for seat in seats:
        glow, seat_node = _seat_paths(seat, stroke_width, accessible_seats_excluded)
        if glow:
            glow_nodes.append(glow)
        seat_nodes.append(seat_node)
    glow_layer = f'<g filter="url(#seat-glow)">{"".join(glow_nodes)}</g>' if glow_nodes else ""

    background_node = (
        f'<image x="0" y="0" width="{layout_width:g}" height="{layout_height:g}" '
        f'preserveAspectRatio="none" href="{_embedded_svg(background_svg)}"/>'
        if background_svg
        else ""
    )
    screen_node = (
        ""
        if background_svg
        else (
            f'<rect x="91" y="{screen_y}" width="460" height="18" rx="9" fill="url(#screen)"/>'
            f'<text x="321" y="{screen_y + 12}" style="{SCREEN_TEXT_STYLE}" '
            f'text-anchor="middle">SCREEN</text>'
        )
    )

    legend = _legend_svg(accessible_seats_excluded)
    glow_blur = max(2 * layout_width / CONTENT_WIDTH, 0.5)
    output_width = CANVAS_WIDTH * OUTPUT_SCALE
    output_height = canvas_height * OUTPUT_SCALE
    stage_fill = "#0b1220" if background_svg else "url(#stage)"

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{output_width}" height="{output_height}" viewBox="0 0 {CANVAS_WIDTH} {canvas_height}">
      <defs>
        <linearGradient id="stage" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stop-color="#182334"/><stop offset="1" stop-color="#0b1220"/>
        </linearGradient>
        <linearGradient id="screen" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stop-color="#4c2730"/><stop offset="1" stop-color="#27171d"/>
        </linearGradient>
        <linearGradient id="matched-accessible" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0.49" stop-color="#ef4444"/><stop offset="0.51" stop-color="#3b82f6"/>
        </linearGradient>
        <linearGradient id="matched-accessible-border" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0.49" stop-color="#fca5a5"/><stop offset="0.51" stop-color="#93c5fd"/>
        </linearGradient>
        <linearGradient id="matched-accessible-glow" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0.49" stop-color="rgba(239,68,68,.66)"/><stop offset="0.51" stop-color="rgba(59,130,246,.66)"/>
        </linearGradient>
        <filter id="seat-glow" filterUnits="userSpaceOnUse" x="0" y="0" width="{layout_width:g}" height="{layout_height:g}">
          <feGaussianBlur stdDeviation="{glow_blur:g}"/>
        </filter>
        <clipPath id="stage-clip"><rect x="{stage_x:g}" y="{stage_y:g}" width="{stage_width:g}" height="{stage_height:g}" rx="12"/></clipPath>
      </defs>
      <rect x="0.5" y="0.5" width="{CANVAS_WIDTH - BORDER}" height="{canvas_height - BORDER}" rx="22" fill="#111827" stroke="#475569" stroke-opacity=".72"/>
      <text x="{INNER_OFFSET}" y="20" style="{TITLE_TEXT_STYLE}">Live Fandango seat map</text>
      <text x="{CANVAS_WIDTH - INNER_OFFSET}" y="20" style="{COUNT_TEXT_STYLE}" text-anchor="end">{int(available_count)} available / {int(total_count)} total</text>
      <rect x="{stage_x:g}" y="{stage_y:g}" width="{stage_width:g}" height="{stage_height:g}" rx="12" fill="{stage_fill}" stroke="#64748b" stroke-opacity=".5"/>
      {screen_node}
      <g clip-path="url(#stage-clip)">
        <svg x="{stage_x:g}" y="{stage_y:g}" width="{stage_width:g}" height="{stage_height:g}" viewBox="0 0 {layout_width:g} {layout_height:g}" preserveAspectRatio="none">
          {background_node}{glow_layer}{"".join(seat_nodes)}{_row_labels_svg(seats)}
        </svg>
      </g>
      <g transform="translate(0 {legend_y:g})">{legend}</g>
    </svg>'''


def _rasterize(svg):
    tree = usvg.Tree.from_str(svg, _render_options())
    return bytes(render(tree, (1, 0, 0, 0, 1, 0)))


def render_svg_png(svg):
    return _RENDER_POOL.submit(_rasterize, svg).result()
