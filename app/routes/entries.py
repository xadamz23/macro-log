from datetime import date

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse
from starlette.datastructures import UploadFile

from app.deps import DB, TZ, Estimator, Lookup, Today
from app.forms import form_values, parse_macro_form, parse_servings, parse_text
from app.services.entries import create_entry, delete_entry, get_entry, log_quick_food, update_entry
from app.services.barcodes import normalize
from app.services.foods import (
    create_quick_food,
    get_quick_food,
    get_quick_food_by_barcode,
    hide_recent_food,
    recent_foods,
)
from app.services.photo_macros import EstimateError
from app.templating import templates
from app.views import day_context, sheet_context

router = APIRouter()

PHOTO_MAX_BYTES = 10 * 1024 * 1024
PHOTO_MAX_BODY_BYTES = PHOTO_MAX_BYTES + 64 * 1024  # room for the other fields and multipart overhead
PHOTO_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif"}


def _parse_day(raw, today: date) -> date:
    try:
        day = date.fromisoformat(str(raw or ""))
    except ValueError:
        return today
    return min(day, today)


def _refresh(
    request: Request, db, day: date, today: date, tz: str, estimator, *, headers=None
):
    context = {
        **day_context(db, day, today),
        **sheet_context(db, day, today, photo_enabled=estimator is not None),
        "tz": tz,
        "oob": True,
    }
    return templates.TemplateResponse(request, "partials/day_refresh.html", context, headers=headers)


def _photo_error(message: str, status_code: int) -> PlainTextResponse:
    """app.js shows the X-Error-Message header as the error toast."""
    return PlainTextResponse(message, status_code=status_code, headers={"X-Error-Message": message})


def _entry_or_404(db, entry_id: int):
    entry = get_entry(db, entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="Entry not found")
    return entry


def _day_value(raw, day: date) -> str:
    """What the sheet posts back: blank on Today (resolved at request time), else the explicit date."""
    return day.isoformat() if raw else ""


@router.post("/entries", response_class=HTMLResponse)
async def create_entry_route(request: Request, db: DB, tz: TZ, today: Today, estimator: Estimator):
    data = await request.form()
    day = _parse_day(data.get("day"), today)
    form = parse_macro_form(data)
    name, name_error = parse_text(data, "name", max_len=100)
    serving_label, label_error = parse_text(data, "serving_label", max_len=50)
    save_quick = data.get("save_quick") == "on"

    errors = dict(form.errors)
    if name_error:
        errors["name"] = name_error
    if label_error:
        errors["serving_label"] = label_error
    if save_quick and not name:
        errors["name"] = "Name is required to save as a quick food"
    if errors:
        context = {
            "day": day,
            "day_value": _day_value(data.get("day"), day),
            "values": {
                **form.values,
                "name": name,
                "serving_label": serving_label,
                "save_quick": save_quick,
                "barcode": normalize(data.get("barcode") or "") or "",
            },
            "errors": errors,
            "prefix": "entry",
        }
        return templates.TemplateResponse(
            request, "partials/entry_form.html", context, status_code=422,
            headers={"HX-Retarget": "#entry-form", "HX-Reswap": "outerHTML"},
        )

    quick_food_id = None
    if save_quick:
        barcode = normalize(data.get("barcode") or "")
        quick_food_id = create_quick_food(
            db, name=name, serving_label=serving_label, macros=form.macros, barcode=barcode
        ).id
    entry = create_entry(db, day=day, macros=form.macros, name=name, quick_food_id=quick_food_id)
    return _refresh(request, db, day, today, tz, estimator, headers={"HX-Trigger": "entry-logged"})


@router.post("/entries/estimate", response_class=HTMLResponse)
async def estimate_entry(request: Request, today: Today, estimator: Estimator):
    """Claude's estimate for a photo, a description or both, shown for a check before it's logged through /entries."""
    if estimator is None:
        raise HTTPException(status_code=404, detail="Logging with Claude isn't set up")
    # Parsing spools the whole body to disk, so turn away an oversized one first.
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > PHOTO_MAX_BODY_BYTES:
        return _photo_error("That photo is too large.", 413)
    data = await request.form(max_files=1, max_fields=10)
    description, description_error = parse_text(data, "what", max_len=500)
    if description_error:
        return _photo_error("That description is too long.", 400)

    image = media_type = None
    photo = data.get("photo")
    if isinstance(photo, UploadFile):
        if photo.content_type not in PHOTO_TYPES:
            return _photo_error("That image format isn't supported. Try a JPEG or PNG.", 415)
        image = await photo.read(PHOTO_MAX_BYTES + 1)
        if not image:
            return _photo_error("That photo is empty. Try another.", 400)
        if len(image) > PHOTO_MAX_BYTES:
            return _photo_error("That photo is too large.", 413)
        media_type = photo.content_type
    elif not description:
        return _photo_error("Say what you had, or add a photo.", 400)

    # Label mode: the photo is a Nutrition Facts panel, from a barcode nobody had.
    label = image is not None and data.get("label") == "on"
    try:
        estimate = await estimator(
            image, media_type, description, image is not None and not label and data.get("fork") == "on", label=label
        )
    except EstimateError as err:
        return _photo_error(str(err), 502)

    day = _parse_day(data.get("day"), today)
    context = {
        "estimate": estimate,
        "name": (estimate.name or description)[:100],
        "day_value": _day_value(data.get("day"), day),
        "from_photo": image is not None,
        "label": label,
        "barcode": normalize(data.get("barcode") or "") if label else None,
    }
    return templates.TemplateResponse(request, "partials/claude_estimate.html", context)


@router.post("/barcode", response_class=HTMLResponse)
async def barcode_route(request: Request, db: DB, today: Today, estimator: Estimator, lookup: Lookup):
    """A scanned or typed barcode: the quick food saved with it, else the product from USDA or Open Food Facts."""
    data = await request.form()
    raw = "".join(ch for ch in str(data.get("code") or "") if ch.isdigit())
    gtin = normalize(raw)
    if gtin is None:
        return _photo_error("That isn't a barcode number. It should be 8, 12 or 13 digits.", 400)
    day = _parse_day(data.get("day"), today)
    context = {
        "code": raw,
        "gtin": gtin,
        "day_value": _day_value(data.get("day"), day),
        "photo_enabled": estimator is not None,
        "usda": bool(request.app.state.settings.fdc_api_key),
    }
    food = get_quick_food_by_barcode(db, gtin)
    if food is not None:
        return templates.TemplateResponse(request, "partials/barcode_known.html", {**context, "food": food})
    product = await lookup(gtin)
    if product is None:
        return templates.TemplateResponse(request, "partials/barcode_missing.html", context)
    return templates.TemplateResponse(request, "partials/barcode_result.html", {**context, "product": product})


@router.post("/quick-foods/{food_id}/log", response_class=HTMLResponse)
async def log_quick_food_route(food_id: int, request: Request, db: DB, tz: TZ, today: Today, estimator: Estimator):
    data = await request.form()
    food = get_quick_food(db, food_id)
    if food is None:
        raise HTTPException(status_code=404, detail="Quick food not found")
    try:
        servings = parse_servings(data.get("servings"))
    except ValueError:
        raise HTTPException(status_code=422, detail="Invalid servings") from None
    day = _parse_day(data.get("day"), today)
    entry = log_quick_food(db, food, day=day, servings=servings)
    return _refresh(request, db, day, today, tz, estimator, headers={"HX-Trigger": "entry-logged"})


@router.post("/recent-foods/hide", response_class=HTMLResponse)
async def hide_recent_food_route(request: Request, db: DB, today: Today):
    data = await request.form()
    form = parse_macro_form(data)
    name, name_error = parse_text(data, "name", max_len=100, required=True)
    if name_error or form.errors:
        raise HTTPException(status_code=422, detail="Invalid recent food")
    hide_recent_food(db, name=name, macros=form.macros)
    day = _parse_day(data.get("day"), today)
    context = {"recent": recent_foods(db, today), "day_value": _day_value(data.get("day"), day)}
    return templates.TemplateResponse(request, "partials/recent_foods.html", context)


# On desktop (sheet=1, added by app.js) the edit form opens in the edit drawer instead of replacing the row.
EDIT_SHEET_HEADERS = {"HX-Retarget": "#edit-sheet-body", "HX-Reswap": "innerHTML"}


@router.get("/entries/{entry_id}/edit", response_class=HTMLResponse)
def edit_entry_form(entry_id: int, request: Request, db: DB, sheet: bool = False):
    entry = _entry_or_404(db, entry_id)
    context = {"entry": entry, "values": {**form_values(entry.macros), "name": entry.name or ""}, "errors": {}}
    if sheet:
        return templates.TemplateResponse(
            request, "partials/entry_edit_form.html", {**context, "in_sheet": True},
            headers={**EDIT_SHEET_HEADERS, "HX-Trigger-After-Swap": "open-edit"},
        )
    return templates.TemplateResponse(request, "partials/entry_edit.html", context)


@router.get("/entries/{entry_id}/row", response_class=HTMLResponse)
def entry_row(entry_id: int, request: Request, db: DB, tz: TZ):
    entry = _entry_or_404(db, entry_id)
    return templates.TemplateResponse(request, "partials/entry_row.html", {"entry": entry, "tz": tz})


@router.put("/entries/{entry_id}", response_class=HTMLResponse)
async def update_entry_route(entry_id: int, request: Request, db: DB, tz: TZ, today: Today, estimator: Estimator):
    entry = _entry_or_404(db, entry_id)
    data = await request.form()
    form = parse_macro_form(data)
    name, name_error = parse_text(data, "name", max_len=100)
    errors = dict(form.errors)
    if name_error:
        errors["name"] = name_error
    if errors:
        context = {"entry": entry, "values": {**form.values, "name": name}, "errors": errors}
        if data.get("sheet"):
            return templates.TemplateResponse(
                request, "partials/entry_edit_form.html", {**context, "in_sheet": True}, status_code=422,
                headers=EDIT_SHEET_HEADERS,
            )
        return templates.TemplateResponse(
            request, "partials/entry_edit.html", context, status_code=422,
            headers={"HX-Retarget": f"#entry-{entry.id}", "HX-Reswap": "outerHTML"},
        )
    update_entry(db, entry, name=name, macros=form.macros)
    return _refresh(request, db, entry.day, today, tz, estimator)


@router.delete("/entries/{entry_id}", response_class=HTMLResponse)
def delete_entry_route(entry_id: int, request: Request, db: DB, tz: TZ, today: Today, estimator: Estimator):
    entry = _entry_or_404(db, entry_id)
    day = entry.day
    delete_entry(db, entry)
    return _refresh(request, db, day, today, tz, estimator)
