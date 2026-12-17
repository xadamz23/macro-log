from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi.templating import Jinja2Templates
from markupsafe import Markup

from app.assets import assets
from app.forms import fmt_num, fmt_signed
from app.services.clock import to_local

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")

_ICONS = {
    "today": '<path d="M3 10.5 12 3l9 7.5V21h-6v-6H9v6H3z"/>',
    "history": '<path d="M4 20V11M10 20V5M16 20v-6M22 20H2"/>',
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "foods": '<path d="m12 3 2.8 5.7 6.2.9-4.5 4.4 1.1 6.2L12 17.3l-5.6 2.9 1.1-6.2L3 9.6l6.2-.9z"/>',
    "settings": '<path d="M4 6h9M17 6h3M4 12h3M11 12h9M4 18h11M19 18h1"/>'
    '<circle cx="15" cy="6" r="2"/><circle cx="9" cy="12" r="2"/><circle cx="17" cy="18" r="2"/>',
    "weight": '<path d="M5 7h14l1.5 13h-17z"/><path d="M9 7a3 3 0 0 1 6 0"/><path d="m12 12.5 1.8-2"/>',
    "export": '<path d="M12 4v11M7 10l5 5 5-5M4 20h16"/>',
    "menu": '<path d="M4 7h16M4 12h16M4 17h16"/>',
    "camera": '<path d="M14.5 4h-5L7 7H4a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2V9a2 2 0 0 0-2-2h-3z"/>'
    '<circle cx="12" cy="13" r="3.5"/>',
    "image": '<rect x="3" y="3" width="18" height="18" rx="3"/><circle cx="9" cy="9" r="2"/><path d="m21 15-5-5L5 21"/>',
    "sparkle": '<path d="M12 3l1.9 5.6 5.6 1.9-5.6 1.9L12 18l-1.9-5.6-5.6-1.9 5.6-1.9z"/><path d="M19 3v4M17 5h4"/>',
    "chat": '<path d="M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z"/>',
    "mic": '<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/>',
    "barcode": '<path d="M3 7V4h3M21 7V4h-3M3 17v3h3M21 17v3h-3M7 8v8M10 8v8M13.5 8v8M17 8v8"/>',
    "torch": '<path d="M7 3h10l-2 6v12H9V9z"/><path d="M12 13v3"/>',
    "pencil": '<path d="M4 20h4L19 9l-4-4L4 16z"/><path d="m13.5 6.5 4 4"/>',
}


def icon(name: str) -> Markup:
    return Markup(
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
        f'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{_ICONS[name]}</svg>'
    )


def fmt_day(value: date, today: date | None = None) -> str:
    if today is not None:
        if value == today:
            return "Today"
        if value == today - timedelta(days=1):
            return "Yesterday"
    return value.strftime("%a, %b %d").replace(" 0", " ")


def fmt_time(value: datetime, tz: str) -> str:
    return to_local(value, tz).strftime("%I:%M %p").lstrip("0")


def spark_paths(values: list[float | None], width: int = 200, height: int = 40) -> dict | None:
    """SVG line and area paths for a sparkline; gaps (None) are skipped, so the line joins across them."""
    points = [(i, v) for i, v in enumerate(values) if v is not None]
    if len(points) < 2:
        return None
    lo, hi = min(v for _, v in points), max(v for _, v in points)
    span = (hi - lo) or 1
    step = width / max(len(values) - 1, 1)
    pad = 3  # keeps the stroke inside the box at the extremes
    xy = [(round(i * step, 1), round(pad + (hi - v) / span * (height - 2 * pad), 1)) for i, v in points]
    line = "M" + " L".join(f"{x} {y}" for x, y in xy)
    return {"line": line, "area": f"{line} L{xy[-1][0]} {height} L{xy[0][0]} {height} Z", "w": width, "h": height}


templates.env.filters["num"] = fmt_num
templates.env.filters["signed"] = fmt_signed
templates.env.filters["day"] = fmt_day
templates.env.filters["time"] = fmt_time
templates.env.globals["icon"] = icon
templates.env.globals["spark_paths"] = spark_paths
templates.env.globals["static_url"] = assets.url
templates.env.globals["asset_version"] = assets.version
