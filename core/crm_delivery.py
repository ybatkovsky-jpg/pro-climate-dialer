"""Explicit post-call delivery to one verified existing Bitrix24 deal.

No deal creation, stage changes, tasks, automatic sending or blind retries.
A locally durable claim precedes the only remote mutation. In case of
uncertainty reconcile a known remote comment ID, never create another.
"""
import asyncio
import re
from uuid import UUID

from .commercial_sources import rub
from .provider_state_store import ProviderStateStore


def positive_id(value):
    if type(value) not in (int, str) or not re.fullmatch(r"[1-9][0-9]{0,15}", str(value)):
        raise ValueError("positive CRM ID required")
    return str(value)


def crm_phone(value):
    if not isinstance(value, str) or not re.fullmatch(r"\+?[0-9 ()-]{10,25}", value):
        return None
    cleaned = re.sub(r"[ ()-]", "", value)
    try:
        return ProviderStateStore.normalize_phone(cleaned)
    except ValueError:
        return None


def plain(value):
    # Prevent arbitrary caller text from injecting timeline formatting or links.
    if not isinstance(value, str):
        return ""
    return " ".join(re.sub(r"[\[\]<>@\x00-\x1f\x7f]", " ", value[:500]).split())


def comment_text(session_uuid, material):
    snapshot = material["snapshot"]
    lines = ["ТЕСТОВАЯ ЗАЯВКА — ПРО КЛИМАТ",
             "UUID звонка: " + str(UUID(session_uuid)),
             "Результат: запрос специалисту; наблюдаемое согласие на контакт.",
             "Не является заказом, подтверждённым временем перезвона или разрешением на рекламу."]
    labels = {"need": "Потребность", "area": "Площадь", "city": "Город", "timing": "Сроки"}
    answers = snapshot.get("answers", {})
    if not isinstance(answers, dict):
        raise ValueError("invalid saved answers")
    for key, label in labels.items():
        value = plain(answers.get(key))
        if value:
            lines.append(label + ": " + value)
    draft = material.get("draft")
    if draft is not None:
        quote = draft["quote"]
        if (quote.get("schema") != "dialer-preliminary-total-v1"
                or quote.get("status") != "review_required" or quote.get("currency") != "RUB"
                or any(quote.get(flag) is not False for flag in (
                    "margin_checked", "final_price_confirmed", "auto_send_allowed"))):
            raise ValueError("unapproved draft format required")
        product = rub(quote["equipment"]["price"])
        installation = rub(quote["installation"]["total"])
        total = rub(quote["total"])
        if product + installation != total or product <= 0 or installation <= 0:
            raise ValueError("draft amount mismatch")
        lines.extend(["Исторический предварительный расчёт; обновить цены перед предложением.",
                      "Артикул: " + plain(quote["equipment"]["sku"]),
                      f"Оборудование: {product:.2f} RUB; монтаж: {installation:.2f} RUB; итого: {total:.2f} RUB.",
                      "Версия тарифа: " + plain(quote["installation"]["tariff_version"]),
                      "Рассчитано: " + plain(quote["calculated_at"]),
                      "Маржа не проверена. Автоматическая отправка КП запрещена."])
    else:
        lines.append("Предварительный расчёт отсутствует.")
    return "\n".join(lines)


async def verify_deal(client, portal, deal_id, phone, *, title_prefix=None):
    deal_id = positive_id(deal_id)
    deal = await client.staging_call(portal, "crm.deal.get", {"id": deal_id})
    if not isinstance(deal, dict) or positive_id(deal.get("ID")) != deal_id or deal.get("CLOSED") != "N":
        raise RuntimeError("open deal not verified")
    if title_prefix is not None and (not isinstance(deal.get("TITLE"), str)
                                     or not deal["TITLE"].startswith(title_prefix)):
        raise RuntimeError("marked test deal required")
    bindings = await client.staging_call(portal, "crm.deal.contact.items.get", {"id": deal_id})
    # Conservative staging rule: only a deal with exactly one linked contact.
    if not isinstance(bindings, list) or len(bindings) != 1 or not isinstance(bindings[0], dict):
        raise RuntimeError("deal contact ambiguous")
    contact_id = positive_id(bindings[0].get("CONTACT_ID"))
    contact = await client.staging_call(portal, "crm.contact.get", {"id": contact_id})
    if not isinstance(contact, dict) or positive_id(contact.get("ID")) != contact_id:
        raise RuntimeError("contact not verified")
    phones = contact.get("PHONE")
    if not isinstance(phones, list) or not any(
            isinstance(row, dict) and crm_phone(row.get("VALUE")) == phone for row in phones):
        raise RuntimeError("deal phone does not match call")
    return contact_id


async def deliver(store, client, session_uuid, portal, deal_id):
    session_uuid = str(UUID(session_uuid))
    deal_id = positive_id(deal_id)
    if await asyncio.to_thread(store.crm_delivery, session_uuid) is not None:
        raise RuntimeError("CRM delivery already claimed; reconcile, do not resend")
    material = await asyncio.to_thread(store.crm_material, session_uuid)
    comment = comment_text(session_uuid, material)
    await verify_deal(client, portal, deal_id, material["phone"])
    await asyncio.to_thread(store.claim_crm_delivery,
                            session_uuid, portal, deal_id, comment, material)
    # From here, any exception, cancellation or malformed response leaves
    # status=sending. No automatic resend, even if the request never arrived.
    receipt = await client.staging_call(portal, "crm.timeline.comment.add", {
        "fields": {"ENTITY_ID": deal_id, "ENTITY_TYPE": "deal", "COMMENT": comment}})
    comment_id = positive_id(receipt)
    await asyncio.to_thread(store.confirm_crm_delivery, session_uuid, portal, deal_id, comment_id)
    return {"status": "confirmed", "deal_id": deal_id, "comment_id": comment_id}


async def reconcile(store, client, session_uuid, portal, comment_id):
    session_uuid = str(UUID(session_uuid))
    comment_id = positive_id(comment_id)
    pending = await asyncio.to_thread(store.crm_delivery, session_uuid)
    if pending is None or pending["status"] != "sending" or pending["portal"] != portal:
        raise RuntimeError("no matching unresolved delivery")
    item = await client.staging_call(portal, "crm.timeline.comment.get", {"id": comment_id})
    if (not isinstance(item, dict) or positive_id(item.get("ID")) != comment_id
            or item.get("ENTITY_TYPE") != "deal"
            or positive_id(item.get("ENTITY_ID")) != pending["deal_id"]
            or item.get("COMMENT") != pending["comment"]):
        raise RuntimeError("remote comment does not match claimed delivery")
    await asyncio.to_thread(store.confirm_crm_delivery,
                            session_uuid, portal, pending["deal_id"], comment_id)
    return {"status": "confirmed", "deal_id": pending["deal_id"], "comment_id": comment_id}
