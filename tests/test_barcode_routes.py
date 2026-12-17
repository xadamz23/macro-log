import pytest

from app.deps import get_barcode_lookup, get_macro_estimator
from app.models import Entry, QuickFood
from app.services.app_settings import get_barcode_scan, set_timezone
from app.services.barcodes import Product
from app.services.foods import create_quick_food, get_quick_food_by_barcode
from app.services.macros import Macros
from tests.test_photo_macros import JPEG, FakeEstimator

GTIN = "00016000275287"
PRODUCT = Product(
    name="Oaty Toasted Oat Cereal", serving_label="1 cup (28 g)", macros=Macros(100, 3.0, 2.0, 20.0),
    source="USDA FoodData Central",
)


class FakeLookup:
    def __init__(self, result=PRODUCT):
        self.result = result
        self.calls = []

    async def __call__(self, gtin):
        self.calls.append(gtin)
        return self.result


@pytest.fixture
def lookup(app):
    fake = FakeLookup()
    app.dependency_overrides[get_barcode_lookup] = lambda: fake
    return fake


def test_found_product_is_shown_to_check(client, db, lookup):
    r = client.post("/barcode", data={"code": "016000275287", "day": ""})
    assert r.status_code == 200
    assert lookup.calls == [GTIN]
    assert "Oaty Toasted Oat Cereal" in r.text and "100 kcal" in r.text and 'value="1 cup (28 g)"' in r.text
    assert "USDA FoodData Central" in r.text and "016000275287" in r.text
    for field in (f'name="barcode" value="{GTIN}"', 'name="calories" value="100"', 'name="carbs" value="20"',
                  'name="day" value=""'):
        assert field in r.text
    # Save as quick food starts off.
    assert 'name="save_quick" value="on" x-model="save">' in r.text
    assert "x-data=\"{ save: false }\"" in r.text
    assert db.query(Entry).count() == 0


def test_known_barcode_shows_the_quick_food_without_a_lookup(client, db, lookup):
    food = create_quick_food(db, name="My cereal", serving_label="1 bowl", macros=Macros(150, 5, 3, 28), barcode=GTIN)
    r = client.post("/barcode", data={"code": "0016000275287"})
    assert lookup.calls == []
    assert "My cereal" in r.text and "150 kcal" in r.text
    assert f'hx-post="/quick-foods/{food.id}/log"' in r.text
    assert 'name="servings" value="1" checked' in r.text


def test_not_found_offers_the_label_photo_and_manual_entry(client, app, lookup):
    lookup.result = None
    r = client.post("/barcode", data={"code": "016000275287"})
    assert r.status_code == 200
    assert "No match for this barcode" in r.text
    assert "Photo the label" not in r.text  # no Claude key in tests
    assert f"manual('{GTIN}')" in r.text
    app.dependency_overrides[get_macro_estimator] = lambda: FakeEstimator()
    r = client.post("/barcode", data={"code": "016000275287"})
    assert f"labelPhoto('{GTIN}')" in r.text


def test_bad_barcode_is_rejected(client, lookup):
    r = client.post("/barcode", data={"code": "12345"})
    assert r.status_code == 400
    assert "X-Error-Message" in r.headers
    assert lookup.calls == []


def test_logging_with_save_keeps_the_barcode(client, db):
    r = client.post("/entries", data={"day": "", "name": "Oaty cereal", "serving_label": "1 cup", "calories": "100",
                                      "protein": "3", "fat": "2", "carbs": "20", "save_quick": "on", "barcode": GTIN})
    assert r.headers["HX-Trigger"] == "entry-logged"
    food = get_quick_food_by_barcode(db, GTIN)
    assert (food.name, food.serving_label, food.calories) == ("Oaty cereal", "1 cup", 100)
    assert db.query(Entry).one().quick_food_id == food.id


def test_logging_without_save_keeps_no_quick_food(client, db):
    client.post("/entries", data={"name": "Oaty cereal", "calories": "100", "barcode": GTIN})
    assert db.query(QuickFood).count() == 0
    assert db.query(Entry).count() == 1


def test_saving_a_barcode_again_moves_it_to_the_new_food(db):
    old = create_quick_food(db, name="Old", serving_label="", macros=Macros(100), barcode=GTIN)
    new = create_quick_food(db, name="New", serving_label="", macros=Macros(120), barcode=GTIN)
    db.refresh(old)
    assert old.barcode is None
    assert get_quick_food_by_barcode(db, GTIN).id == new.id


def test_label_photo_reads_the_label_and_offers_saving(client, app):
    estimator = FakeEstimator()
    app.dependency_overrides[get_macro_estimator] = lambda: estimator
    r = client.post("/entries/estimate", files={"photo": JPEG}, data={"label": "on", "barcode": GTIN, "fork": "on"})
    assert r.status_code == 200
    assert estimator.labels == [True]
    assert estimator.calls[0][3] is False  # no fork on a label
    assert f'name="barcode" value="{GTIN}"' in r.text and 'name="save_quick"' in r.text
    assert "Read from your label photo." in r.text


def test_ordinary_photo_estimate_offers_no_saving(client, app):
    estimator = FakeEstimator()
    app.dependency_overrides[get_macro_estimator] = lambda: estimator
    r = client.post("/entries/estimate", files={"photo": JPEG}, data={"barcode": GTIN})
    assert estimator.labels == [False]
    assert 'name="save_quick"' not in r.text and 'name="barcode"' not in r.text


def test_settings_toggle_hides_the_scan_row(client, db):
    assert "Scan a barcode" in client.get("/").text
    r = client.post("/settings/barcode-scan", data={})
    assert r.status_code == 200 and "Off" in r.text
    db.expire_all()
    assert get_barcode_scan(db) is False
    assert "Scan a barcode" not in client.get("/").text
    assert 'name="enabled" value="on">' in client.get("/settings").text
    client.post("/settings/barcode-scan", data={"enabled": "on"})
    db.expire_all()
    assert get_barcode_scan(db) is True
    assert "Scan a barcode" in client.get("/").text


def test_settings_toggle_keeps_the_timezone(client, db):
    set_timezone(db, "Europe/London")
    client.post("/settings/barcode-scan", data={})
    db.expire_all()
    assert "Europe/London" in client.get("/settings").text
