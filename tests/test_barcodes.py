import asyncio

import httpx2
import pytest

from app.services.barcodes import HttpBarcodeLookup, Product, normalize, parse_fdc, parse_off
from app.services.macros import Macros

OFF_FOUND = {
    "status": 1,
    "product": {
        "product_name": "Greek Yogurt Vanilla",
        "brands": "Hillcrest, Hillcrest Dairy",
        "serving_size": "1 container (150 g)",
        "nutriments": {
            "energy-kcal_serving": 120, "proteins_serving": 15, "fat_serving": 0, "carbohydrates_serving": 14.04,
            "energy-kcal_100g": 80, "proteins_100g": 10, "fat_100g": 0, "carbohydrates_100g": 9.36,
        },
    },
}

FDC_SEARCH_FOOD = {
    "fdcId": 123,
    "gtinUpc": "00016000275287",
    "description": "TOASTED OAT CEREAL",
    "brandName": "OATY",
    "servingSize": 28.0,
    "servingSizeUnit": "GRM",
    "householdServingFullText": "1 cup",
    "publishedDate": "2026-09-24",
    "foodNutrients": [
        {"nutrientId": 1008, "value": 357},
        {"nutrientId": 1003, "value": 10.7},
        {"nutrientId": 1004, "value": 7.14},
        {"nutrientId": 1005, "value": 71.4},
    ],
}
FDC_DETAIL = {
    **FDC_SEARCH_FOOD,
    "labelNutrients": {
        "calories": {"value": 100}, "protein": {"value": 3}, "fat": {"value": 2}, "carbohydrates": {"value": 20},
    },
}


@pytest.mark.parametrize(
    ("raw", "gtin"),
    [
        ("016000275287", "00016000275287"),  # UPC-A
        ("0016000275287", "00016000275287"),  # the same as EAN-13
        ("00016000275287", "00016000275287"),
        ("0 16000 27528 7", "00016000275287"),
        ("96385074", "00000096385074"),  # EAN-8
        ("12345", None),
        ("0000000000000", None),
        ("", None),
    ],
)
def test_normalize(raw, gtin):
    assert normalize(raw) == gtin


def test_parse_off_prefers_the_serving():
    product = parse_off(OFF_FOUND)
    assert product == Product(
        name="Hillcrest Greek Yogurt Vanilla",
        serving_label="1 container (150 g)",
        macros=Macros(120, 15.0, 0.0, 14.0),
        source="Open Food Facts",
    )


def test_parse_off_falls_back_to_100g():
    data = {"status": 1, "product": {"product_name": "Hillcrest yogurt", "brands": "Hillcrest", "nutriments": {
        "energy-kcal_100g": 80, "proteins_100g": 10, "carbohydrates_100g": 9.36}}}
    product = parse_off(data)
    assert product.name == "Hillcrest yogurt"  # no brand twice
    assert product.serving_label == "100 g"
    assert product.macros == Macros(80, 10.0, 0.0, 9.4)


def test_parse_off_zero_calorie_product_counts():
    data = {"status": 1, "product": {"product_name": "Diet cola", "serving_size": "1 can", "nutriments": {
        "energy-kcal_serving": 0, "proteins_serving": 0, "fat_serving": 0, "carbohydrates_serving": 0}}}
    assert parse_off(data).macros == Macros(0, 0.0, 0.0, 0.0)


@pytest.mark.parametrize(
    "data",
    [
        {"status": 0},
        {"status": 1, "product": {"product_name": "No nutrition", "nutriments": {}}},
        {"status": 1, "product": {"product_name": "Bad", "nutriments": {"energy-kcal_100g": "nan"}}},
        {"status": 1, "product": {"product_name": "Huge", "nutriments": {"energy-kcal_100g": 99999}}},
        {"status": 1, "product": {"nutriments": {"energy-kcal_100g": 50}}},
    ],
)
def test_parse_off_rejects(data):
    assert parse_off(data) is None


def test_parse_fdc_uses_the_label():
    product = parse_fdc(FDC_DETAIL)
    assert product == Product(
        name="Oaty Toasted Oat Cereal", serving_label="1 cup (28 g)", macros=Macros(100, 3.0, 2.0, 20.0),
        source="USDA FoodData Central",
    )


def test_parse_fdc_scales_search_nutrients_to_the_serving():
    assert parse_fdc(FDC_SEARCH_FOOD).macros == Macros(100, 3.0, 2.0, 20.0)


def test_parse_fdc_without_a_serving_size_is_per_100g():
    food = {**FDC_SEARCH_FOOD, "servingSize": None, "householdServingFullText": ""}
    product = parse_fdc(food)
    assert product.serving_label == "100 g"
    assert product.macros.calories == 357


def _lookup(handler, key="KEY"):
    return HttpBarcodeLookup(key, client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)))


def test_lookup_prefers_usda():
    seen = []

    def handler(request):
        seen.append(request.url.path)
        if request.url.host == "world.openfoodfacts.org":
            assert request.url.path == "/api/v2/product/0016000275287.json"
            return httpx2.Response(200, json=OFF_FOUND)
        if request.url.path.endswith("/foods/search"):
            assert request.url.params["query"] == "00016000275287"
            assert request.headers["X-Api-Key"] == "KEY" and "api_key" not in request.url.params
            return httpx2.Response(200, json={"foods": [FDC_SEARCH_FOOD]})
        assert request.url.path.endswith("/food/123")
        return httpx2.Response(200, json=FDC_DETAIL)

    product = asyncio.run(_lookup(handler)("00016000275287"))
    assert product.source == "USDA FoodData Central"
    assert product.macros == Macros(100, 3.0, 2.0, 20.0)


def test_lookup_falls_back_to_off_when_usda_misses_or_fails():
    def handler(request):
        if request.url.host == "world.openfoodfacts.org":
            return httpx2.Response(200, json=OFF_FOUND)
        if request.url.params["query"] == "00016000275287":
            return httpx2.Response(200, json={"foods": [{**FDC_SEARCH_FOOD, "gtinUpc": "99999999999999"}]})
        return httpx2.Response(500)

    assert asyncio.run(_lookup(handler)("00016000275287")).source == "Open Food Facts"


def test_lookup_without_a_usda_key_asks_only_off():
    hosts = []

    def handler(request):
        hosts.append(request.url.host)
        return httpx2.Response(404)

    assert asyncio.run(_lookup(handler, key=None)("00016000275287")) is None
    assert hosts == ["world.openfoodfacts.org"]


def test_lookup_uses_the_search_result_when_the_usda_record_fails():
    def handler(request):
        if request.url.host == "world.openfoodfacts.org":
            return httpx2.Response(404)
        if request.url.path.endswith("/foods/search"):
            return httpx2.Response(200, json={"foods": [FDC_SEARCH_FOOD]})
        return httpx2.Response(429)

    product = asyncio.run(_lookup(handler)("00016000275287"))
    assert product.source == "USDA FoodData Central" and product.macros == Macros(100, 3.0, 2.0, 20.0)
