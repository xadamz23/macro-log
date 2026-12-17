from datetime import date

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.deps import DB, TZ, Today
from app.forms import form_values, parse_macro_form, parse_profile_form, profile_form_values
from app.services.app_settings import get_barcode_scan, set_barcode_scan, set_timezone
from app.services.clock import timezone_choices, today_in
from app.services.profile import GOALS, SEXES, TRAINING_PLACEHOLDER, get_profile, save_profile
from app.services.targets import resolve_targets, set_targets, target_history
from app.templating import templates

router = APIRouter()


def _targets_context(db, today: date, *, values=None, errors=None, saved=False) -> dict:
    if values is None:
        current = resolve_targets(db, today)
        values = form_values(current) if current else {}
    return {
        "values": values,
        "errors": errors or {},
        "saved": saved,
        "history": target_history(db),
        "today": today,
        "prefix": "target",
    }


def _tz_context(tz: str, today: date, *, error=None, saved=False) -> dict:
    return {"timezone": tz, "timezones": timezone_choices(), "today": today, "error": error, "saved": saved}


def _profile_context(db, *, values=None, errors=None, saved=False) -> dict:
    return {
        "values": profile_form_values(get_profile(db)) if values is None else values,
        "errors": errors or {},
        "saved": saved,
        "sexes": SEXES,
        "goals": GOALS,
        "training_placeholder": TRAINING_PLACEHOLDER,
    }


def _scan_context(request: Request, db, *, saved=False) -> dict:
    return {"enabled": get_barcode_scan(db), "usda": bool(request.app.state.settings.fdc_api_key), "saved": saved}


@router.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, db: DB, tz: TZ, today: Today):
    context = {
        "nav": "settings",
        "targets": _targets_context(db, today),
        "tzctx": _tz_context(tz, today),
        "profile": _profile_context(db),
        "scan": _scan_context(request, db),
    }
    return templates.TemplateResponse(request, "settings.html", context)


@router.post("/settings/targets", response_class=HTMLResponse)
async def save_targets(request: Request, db: DB, today: Today):
    form = parse_macro_form(await request.form())
    errors = dict(form.errors)
    for key in ("protein", "fat", "carbs"):
        if not form.values[key]:
            errors[key] = "Required"
    if errors:
        errors.pop("form", None)
        context = _targets_context(db, today, values=form.values, errors=errors)
        return templates.TemplateResponse(request, "partials/targets_card.html", context, status_code=422)
    set_targets(db, today, form.macros)
    return templates.TemplateResponse(request, "partials/targets_card.html", _targets_context(db, today, saved=True))


@router.post("/settings/timezone", response_class=HTMLResponse)
async def save_timezone(request: Request, db: DB, tz: TZ, today: Today):
    name = str((await request.form()).get("timezone") or "")
    try:
        set_timezone(db, name)
    except ValueError as exc:
        context = _tz_context(tz, today, error=str(exc))
        return templates.TemplateResponse(request, "partials/timezone_card.html", context, status_code=422)
    context = _tz_context(name, today_in(name), saved=True)
    return templates.TemplateResponse(request, "partials/timezone_card.html", context)


@router.post("/settings/profile", response_class=HTMLResponse)
async def save_profile_route(request: Request, db: DB, today: Today):
    form = parse_profile_form(await request.form(), current_year=today.year)
    if form.errors:
        context = _profile_context(db, values=form.values, errors=form.errors)
        return templates.TemplateResponse(request, "partials/profile_card.html", context, status_code=422)
    save_profile(db, form.data)
    return templates.TemplateResponse(request, "partials/profile_card.html", _profile_context(db, saved=True))


@router.post("/settings/barcode-scan", response_class=HTMLResponse)
async def save_barcode_scan(request: Request, db: DB):
    """Shows or hides the log sheet's Scan a barcode row. A form posts no unchecked box, so absent means off."""
    enabled = (await request.form()).get("enabled") == "on"
    set_barcode_scan(db, enabled, request.app.state.settings.app_tz)
    return templates.TemplateResponse(request, "partials/scan_card.html", _scan_context(request, db, saved=True))
