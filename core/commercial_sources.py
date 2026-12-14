"""Read-only clients for the existing MP catalog and Proklimat calculator.

Do not infer model suitability, missing parameters or availability. Prices are
observations, not reserved stock or a confirmed offer. No customer PII is sent.
"""
import json
import math
import re
from datetime import datetime, timezone
from decimal import Decimal
from urllib.parse import urlsplit

import aiohttp


class CommercialUnavailable(RuntimeError):
    pass


def rub(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,9}\.[0-9]{2}", value):
        raise CommercialUnavailable("invalid money")
    return Decimal(value)


class ReadService:
    def __init__(self, base_url, token):
        url = urlsplit(base_url or "")
        if (not url.hostname or url.username or url.password or url.query or url.fragment
                or url.path not in ('', '/')
                or not (url.scheme == "https" or
                        (url.scheme == "http" and url.hostname in ("127.0.0.1", "::1")))):
            raise ValueError("HTTPS or numeric loopback service URL required")
        if not isinstance(token, str) or len(token) < 32 or any(c in token for c in "\r\n"):
            raise ValueError("independent service token required")
        self.base = base_url.rstrip("/")
        self.token = token

    async def request(self, method, path, **kwargs):
        if (method, path) not in {('GET', '/wp-json/mp-ai/v1/catalog/search'), ('POST', '/v1/installation/calculate')}:
            raise ValueError('commercial endpoint not allowed')
        timeout = aiohttp.ClientTimeout(total=3, connect=1)
        try:
            async with aiohttp.ClientSession(timeout=timeout, trust_env=False,
                                             headers={"Authorization": "Bearer " + self.token}) as http:
                async with http.request(method, self.base + path, allow_redirects=False, **kwargs) as response:
                    if response.status != 200 or response.content_type != "application/json":
                        raise CommercialUnavailable("service rejected request")
                    data = bytearray()
                    async for chunk in response.content.iter_chunked(8192):
                        data.extend(chunk)
                        if len(data) > 131072:
                            raise CommercialUnavailable("response too large")
                    result = json.loads(data)
                    if not isinstance(result, dict):
                        raise CommercialUnavailable("invalid response")
                    return result
        except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
            raise CommercialUnavailable("commercial service unavailable") from None


def valid_sku(sku):
    # Explicit model identifier only. Never send a caller's entire transcript.
    return (isinstance(sku, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{2,63}", sku)
            and re.search(r"[A-Za-z]", sku) and re.search(r"[0-9]", sku))


def verified_attributes(item):
    attrs = item.get("technical_attributes")
    if item.get("technical_verified") is not True or not isinstance(attrs, dict):
        return {}
    result = {}
    if attrs.get("model") in ("07", "09", "12", "18", "24", "30", "36"):
        result["model"] = attrs["model"]
    if type(attrs.get("inverter")) is bool:
        result["inverter"] = attrs["inverter"]
    return result


class CatalogClient(ReadService):
    async def price_by_sku(self, sku):
        if not valid_sku(sku):
            raise CommercialUnavailable("explicit SKU required")
        result = await self.request("GET", "/wp-json/mp-ai/v1/catalog/search", params={"q": sku})
        if (result.get("schema") != "mp-catalog-v1" or result.get("lookup") != "exact_sku"
                or not isinstance(result.get("records"), list)):
            raise CommercialUnavailable("catalog schema mismatch")
        if len(result["records"]) > 1:
            raise CommercialUnavailable("too many catalog records")
        matches = [r for r in result["records"] if isinstance(r, dict)
                   and isinstance(r.get("sku"), str) and r["sku"].casefold() == sku.casefold()]
        if len(matches) != 1:
            raise CommercialUnavailable("SKU not uniquely located")
        item = matches[0]
        if (item.get("source") != "WOOCOMMERCE" or item.get("currency") != "RUB"
                or item.get("type") != "simple" or item.get("stock_status") != "instock"
                or item.get("purchasable") is not True or type(item.get("id")) is not int
                or item["id"] <= 0):
            raise CommercialUnavailable("item not confirmed purchasable")
        amount = rub(item.get("price"))
        if amount <= 0:
            raise CommercialUnavailable("missing price")
        try:
            observed = datetime.fromisoformat(item["observed_at"])
            age = (datetime.now(timezone.utc) - observed).total_seconds()
        except (KeyError, ValueError, TypeError):
            raise CommercialUnavailable("invalid catalog timestamp") from None
        if not -5 <= age <= 60:
            raise CommercialUnavailable("stale catalog observation")
        return {"source": "WOOCOMMERCE", "product_id": item["id"], "sku": sku,
                "price": str(amount), "currency": "RUB", "observed_at": observed.isoformat(),
                "technical_attributes": verified_attributes(item)}


class InstallationClient(ReadService):
    async def calculate(self, confirmed_parameters):
        # The existing service validates the full schema. No defaults, price
        # fields, PII or transcript are invented here. Trusted operator input only.
        # Match the checked proklimat-bot API schema. Reject extra free-text
        # fields, phone numbers and arbitrary prices before any network call.
        required = {"model", "pipe_code", "trassa_len", "ours", "inverter",
                    "power_on_external", "fasad", "dva_etapa", "drenazh_kanalizaciya",
                    "pompa", "dostup_naruzhny", "need_vysota", "kabel_kanal", "vilka",
                    "kronshtein", "steklopak_qty", "kabel_kanal_elements", "otv_kap",
                    "otv_pereg", "shtroby", "shtroby_drenazh", "alpinist"}
        allowed = required | {"fasad_trassa_len", "kabel_kanal_len", "drenazh_pvh_len",
                              "drenazh_mp_len", "fasad_type", "traversa_nofasad", "kronshtein_type"}
        if (not isinstance(confirmed_parameters, dict)
                or not required <= confirmed_parameters.keys()
                or not confirmed_parameters.keys() <= allowed):
            raise ValueError("complete technical parameters required")
        flags = {'ours', 'inverter', 'power_on_external', 'fasad', 'dva_etapa', 'drenazh_kanalizaciya',
                 'pompa', 'dostup_naruzhny', 'need_vysota', 'kabel_kanal', 'vilka', 'kronshtein', 'traversa_nofasad'}
        quantities = {'steklopak_qty', 'kabel_kanal_elements', 'otv_kap', 'otv_pereg'}
        lengths = {'trassa_len', 'fasad_trassa_len', 'kabel_kanal_len', 'drenazh_pvh_len', 'drenazh_mp_len'}
        def length(value):
            return type(value) in (int, float) and 0 <= value <= 1000 and math.isfinite(value)
        for key, value in confirmed_parameters.items():
            if key in flags and type(value) is not bool:
                raise ValueError('invalid installation flag')
            if key in quantities and (type(value) is not int or not 0 <= value <= 100):
                raise ValueError('invalid installation quantity')
            if key in lengths and not length(value):
                raise ValueError('invalid installation length')
            if key in ('pipe_code', 'fasad_type', 'kronshtein_type', 'alpinist') and (not isinstance(value, str) or not re.fullmatch(r'[A-Za-zА-Яа-яЁё0-9_./-]{1,32}', value)):
                raise ValueError('invalid technical identifier')
        if confirmed_parameters['model'] not in ('07', '09', '12', '18', '24', '30', '36'):
            raise ValueError('invalid equipment model')
        # No nested arbitrary text objects in trench rows.
        for key in ("shtroby", "shtroby_drenazh"):
            rows = confirmed_parameters[key]
            if (not isinstance(rows, list) or len(rows) > 2
                    or any(not isinstance(row, dict) or set(row) != {"wall", "len"}
                           or not isinstance(row["wall"], str) or not re.fullmatch(r"[A-Za-zА-Яа-яЁё_-]{1,32}", row["wall"])
                           or not length(row["len"]) for row in rows)):
                raise ValueError("invalid trench rows")
        result = await self.request("POST", "/v1/installation/calculate", json=confirmed_parameters)
        if (result.get("status") != "preliminary" or result.get("currency") != "RUB"
                or result.get("final_price_confirmed") is not False
                or not isinstance(result.get("tariff_version"), str) or not result["tariff_version"]
                or not isinstance(result.get("correlation_id"), str) or not result["correlation_id"]
                or not isinstance(result.get("items"), list) or not 1 <= len(result["items"]) <= 200):
            raise CommercialUnavailable("calculator schema mismatch")
        total = rub(result.get("total"))
        standard = rub(result.get("standard_price"))
        if total <= 0 or standard <= 0:
            raise CommercialUnavailable("missing installation tariff")
        rows = []
        for row in result["items"]:
            if not isinstance(row, dict):
                raise CommercialUnavailable("invalid installation row")
            rub(row.get("price"))
            line = rub(row.get("total"))
            rows.append(line)
        if sum(rows, Decimal(0)) != total:
            raise CommercialUnavailable("installation totals do not reconcile")
        return {"status": "preliminary", "currency": "RUB", "total": str(total),
                "tariff_version": result["tariff_version"], "correlation_id": result["correlation_id"],
                "final_price_confirmed": False, "items": result["items"]}


async def preliminary_total(catalog, calculator, sku, confirmed_parameters):
    """Combine two read-only observations, not the seller's financial approval.

    Technical compatibility must be established by the catalog and an operator.
    Never reuse the price captured during a previous turn or earlier call.
    """
    if not valid_sku(sku) or not isinstance(confirmed_parameters, dict):
        raise ValueError("confirmed SKU and installation specification required")
    if confirmed_parameters.get("ours") is not True:
        raise ValueError("combined purchase requires our equipment tariff")
    equipment = await catalog.price_by_sku(sku)
    attrs = equipment["technical_attributes"]
    if ("model" not in attrs or "inverter" not in attrs
            or attrs["model"] != confirmed_parameters.get("model")
            or attrs["inverter"] is not confirmed_parameters.get("inverter")):
        raise CommercialUnavailable("equipment and installation compatibility unconfirmed")
    installation = await calculator.calculate(confirmed_parameters)
    # Refresh the equipment observation after the calculation. Changed price
    # or technical facts require a fresh operator review, not a stale sum.
    current = await catalog.price_by_sku(sku)
    for field in ("product_id", "price", "technical_attributes"):
        if current[field] != equipment[field]:
            raise CommercialUnavailable("catalog changed during calculation")
    total = rub(current["price"]) + rub(installation["total"])
    return {"schema": "dialer-preliminary-total-v1", "status": "review_required",
            "currency": "RUB", "equipment": current,
            "installation": installation, "total": format(total, ".2f"),
            "calculated_at": datetime.now(timezone.utc).isoformat(),
            "margin_checked": False, "final_price_confirmed": False,
            "auto_send_allowed": False}
