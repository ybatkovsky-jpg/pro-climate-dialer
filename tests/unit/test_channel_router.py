"""Verify the current database-backed ChannelRouter. No real messaging."""
import pytest
import middleware.database as database
from middleware.models import DEFCode, init_db
from text_bot.channel_router import ChannelRouter


@pytest.fixture
def router(tmp_path, monkeypatch):
    path = str(tmp_path / "routing.sqlite")
    init_db(path)
    monkeypatch.setattr(database, "DB_PATH", path)
    database.def_code_repo.load_defaults()
    return ChannelRouter()


@pytest.mark.parametrize("phone", [
    "79141234567", "79151234567", "79161234567", "79841234567",
    "89141234567", "+79141234567", "+7 (914) 123-45-67", "9141234567",
])
def test_configured_mts_prefix_routes_to_max(router, phone):
    assert router.route(phone) == "max"


@pytest.mark.parametrize("phone", [
    "79031234567", "79241234567", "79001234567", "79601234567",
    "79291234567", "89031234567",
])
def test_other_prefix_routes_to_telegram(router, phone):
    assert router.route(phone) == "telegram"


@pytest.mark.parametrize("phone", ["12345", "", "abcdefghijk", "78001234567",
                                   "71234567890", "78881234567", "79001234567ext123"])
def test_invalid_phone_rejected(router, phone):
    with pytest.raises(ValueError):
        router.route(phone)
    with pytest.raises(ValueError):
        router.route(phone, "max")


def test_unknown_mobile_prefix_uses_default_route(router):
    assert router.route("79981234567") == "telegram"


def test_explicit_channel_override(router):
    assert router.route("79141234567", "telegram") == "telegram"
    assert router.route("79031234567", "max") == "max"
    with pytest.raises(ValueError):
        router.route("79141234567", "unknown")


def test_route_batch_groups_actual_records(router):
    assert router.route_batch(["79141234567", "79031234567"]) == {
        "max": ["79141234567"], "telegram": ["79031234567"]}


def test_persisted_route_overrides_prefix_default(router):
    database.def_code_repo.upsert(DEFCode(def_code="914", operator="test", region="test", route="telegram"))
    assert router.route("79141234567") == "telegram"
    assert ChannelRouter().route("79141234567") == "telegram"


def test_corrupt_database_route_fails_closed(router):
    database.def_code_repo.upsert(DEFCode(def_code="914", operator="test", region="test", route="unknown"))
    with pytest.raises(RuntimeError):
        router.route("79141234567")


def test_configured_prefixes_exist(router):
    records = {row.def_code: row for row in database.def_code_repo.get_all()}
    for prefix in ("914", "915", "903", "924", "900"):
        assert prefix in records
    assert records["914"].route == "max"
    assert records["903"].route == "telegram"
