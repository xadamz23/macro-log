"""Look up a packaged food's label macros by barcode, in USDA FoodData Central and Open Food Facts."""

import asyncio
import logging
import math
from dataclasses import dataclass
from typing import Protocol

import httpx2

from app.forms import CALORIE_MAX, GRAM_MAX
from app.services.macros import Macros

log = logging.getLogger(__name__)

OFF_URL = "https://world.openfoodfacts.org/api/v2/product/{code}.json"
OFF_FIELDS = "product_name,brands,serving_size,nutriments"
FDC_SEARCH_URL = "https://api.nal.usda.gov/fdc/v1/foods/search"
FDC_FOOD_URL = "https://api.nal.usda.gov/fdc/v1/food/{fdc_id}"
# Open Food Facts asks API clients to name themselves; generic on purpose.
USER_AGENT = "MacroLog/1.0"
TIMEOUT = 6.0

# FoodData Central nutrient ids, per 100 g in search results.
_FDC_KCAL, _FDC_PROTEIN, _FDC_FAT, _FDC_CARBS = 1008, 1003, 1004, 1005


def normalize(raw: str) -> str | None:
    """The barcode as a 14-digit GTIN, or None if it isn't one.

    Scanners report a UPC-A as 12 digits or as the EAN-13 with a leading 0, and USDA stores 14, so padding to 14 makes
    them all the same key.
    """
    digits = "".join(ch for ch in str(raw) if ch.isdigit())
    if len(digits) not in (8, 12, 13, 14) or not digits.strip("0"):
        return None
    return digits.zfill(14)


@dataclass(frozen=True)
class Product:
    name: str
    serving_label: str
    macros: Macros
    source: str  # "USDA FoodData Central" or "Open Food Facts"


class BarcodeLookup(Protocol):
    async def __call__(self, gtin: str) -> Product | None: ...


def _number(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def _macros(calories, protein, fat, carbs) -> Macros | None:
    """None unless calories are given and every value is in range. Missing grams count as 0."""
    kcal = _number(calories)
    if kcal is None:
        return None
    grams = [_number(value) if value is not None else 0.0 for value in (protein, fat, carbs)]
    if any(g is None for g in grams) or kcal > CALORIE_MAX or any(g > GRAM_MAX for g in grams):
        return None
    return Macros(calories=round(kcal), protein=round(grams[0], 1), fat=round(grams[1], 1), carbs=round(grams[2], 1))


def _tidy(text) -> str:
    text = " ".join(str(text or "").split())
    # USDA has many names in capitals; a mix of cases is left alone.
    return text.title() if text.isupper() else text


def _name(brand: str, product: str) -> str:
    brand, product = _tidy(brand), _tidy(product)
    if brand and product and not product.lower().startswith(brand.lower()):
        name = f"{brand} {product}"
    else:
        name = product or brand
    return name[:100]


def parse_off(data: dict) -> Product | None:
    if data.get("status") != 1:
        return None
    product = data.get("product") or {}
    nutriments = product.get("nutriments") or {}
    keys = ("energy-kcal", "proteins", "fat", "carbohydrates")
    serving = str(product.get("serving_size") or "").strip()
    macros = None
    if serving and nutriments.get("energy-kcal_serving") is not None:
        macros = _macros(*(nutriments.get(f"{key}_serving") for key in keys))
    if macros is None and nutriments.get("energy-kcal_100g") is not None:
        macros = _macros(*(nutriments.get(f"{key}_100g") for key in keys))
        serving = "100 g"
    if macros is None:
        return None
    brand = str(product.get("brands") or "").split(",")[0]
    name = _name(brand, product.get("product_name") or "")
    if not name:
        return None
    return Product(name=name, serving_label=serving[:50], macros=macros, source="Open Food Facts")


_FDC_UNITS = {"g": "g", "grm": "g", "ml": "ml", "mlt": "ml"}


def _fdc_serving(food: dict) -> tuple[str, float | None, str | None]:
    """(label, size, unit) of a FoodData Central food's serving; size and unit only for g or ml."""
    size = _number(food.get("servingSize"))
    unit = _FDC_UNITS.get(str(food.get("servingSizeUnit") or "").lower())
    household = " ".join(str(food.get("householdServingFullText") or "").split())
    amount = f"{size:g} {unit}" if size and unit else ""
    if household and amount and amount.replace(" ", "") not in household.replace(" ", ""):
        label = f"{household} ({amount})"
    else:
        label = household or amount
    return label[:50], size, unit


def parse_fdc(food: dict) -> Product | None:
    """A FoodData Central branded food, from its full record (labelNutrients) or, failing that, a search result."""
    label, size, unit = _fdc_serving(food)
    macros = None
    label_nutrients = food.get("labelNutrients") or {}
    if label_nutrients.get("calories"):
        macros = _macros(*((label_nutrients.get(key) or {}).get("value") for key in ("calories", "protein", "fat", "carbohydrates")))
    if macros is None:
        # Search results give nutrients per 100 g (or ml): scale them to the serving when its size is known.
        per_100 = {n.get("nutrientId"): n.get("value") for n in food.get("foodNutrients") or [] if "nutrientId" in n}
        if per_100.get(_FDC_KCAL) is not None:
            factor = size / 100 if size and unit else 1.0
            if not (size and unit):
                label = "100 g"
            values = [_number(per_100.get(key)) for key in (_FDC_KCAL, _FDC_PROTEIN, _FDC_FAT, _FDC_CARBS)]
            macros = _macros(*((v * factor) if v is not None else None for v in values))
    if macros is None:
        return None
    name = _name(food.get("brandName") or food.get("brandOwner") or "", food.get("description") or "")
    if not name:
        return None
    return Product(name=name, serving_label=label, macros=macros, source="USDA FoodData Central")


def _same_gtin(gtin_upc, gtin: str) -> bool:
    digits = "".join(ch for ch in str(gtin_upc or "") if ch.isdigit())
    return bool(digits) and digits.zfill(14) == gtin


def _describe(err: BaseException) -> str:
    """An error for the log without its URL, which may carry a key."""
    status = getattr(getattr(err, "response", None), "status_code", None)
    return f"{type(err).__name__} {status}" if status else type(err).__name__


class HttpBarcodeLookup:
    """Asks USDA (when there's a key) and Open Food Facts at once and prefers USDA, whose data is the label's."""

    def __init__(self, fdc_api_key: str | None, client: httpx2.AsyncClient | None = None):
        self._fdc_key = fdc_api_key
        self._client = client or httpx2.AsyncClient(timeout=TIMEOUT, headers={"User-Agent": USER_AGENT})

    async def __call__(self, gtin: str) -> Product | None:
        sources = [self._off(gtin)]
        if self._fdc_key:
            sources.insert(0, self._fdc(gtin))
        for result in await asyncio.gather(*sources, return_exceptions=True):
            if isinstance(result, Product):
                return result
            if isinstance(result, Exception):
                log.warning("Barcode lookup failed: %s", _describe(result))
        return None

    def _fdc_headers(self) -> dict:
        # In a header, not the query string, so the key never shows in a logged URL.
        return {"X-Api-Key": self._fdc_key}

    async def _off(self, gtin: str) -> Product | None:
        # Open Food Facts keys products by EAN-13 (a UPC-A with a leading 0) or EAN-8.
        code = gtin[6:] if gtin.startswith("000000") else gtin[1:] if gtin.startswith("0") else gtin
        response = await self._client.get(OFF_URL.format(code=code), params={"fields": OFF_FIELDS})
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return parse_off(response.json())

    async def _fdc(self, gtin: str) -> Product | None:
        # USDA's search matches a barcode only in the form it was stored in, mostly 14 digits, sometimes 12 or 13.
        for query in dict.fromkeys((gtin, gtin.lstrip("0").zfill(12), gtin.lstrip("0").zfill(13))):
            params = {"query": query, "dataType": "Branded", "pageSize": 5}
            response = await self._client.get(FDC_SEARCH_URL, params=params, headers=self._fdc_headers())
            response.raise_for_status()
            foods = [f for f in response.json().get("foods") or [] if _same_gtin(f.get("gtinUpc"), gtin)]
            if foods:
                break
        else:
            return None
        # The newest record first: USDA keeps old ones for a reformulated product.
        food = max(foods, key=lambda f: str(f.get("publishedDate") or ""))
        try:
            detail = await self._client.get(FDC_FOOD_URL.format(fdc_id=int(food["fdcId"])), headers=self._fdc_headers())
            detail.raise_for_status()
            return parse_fdc(detail.json()) or parse_fdc(food)
        except (httpx2.HTTPError, ValueError, KeyError) as err:
            log.warning("USDA food record failed, using the search result: %s", _describe(err))
            return parse_fdc(food)
