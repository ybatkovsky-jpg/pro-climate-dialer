"""Compile an approved scenario graph into a system prompt for duplex models.

The compiler is deterministic and uses only the approved graph revision. It
does not execute the graph or call a provider; the duplex model receives the
result as instructions and conducts a free-form conversation.
"""
from __future__ import annotations

from collections import deque
from hashlib import sha256

from .graph import Ask, End, Graph, Say, validate_graph

OUTCOME_LABELS = {
    "completed": "разговор успешно завершён",
    "declined": "клиент отказался",
    "do_not_contact_requested": "клиент попросил больше не звонить",
    "needs_review": "нужна проверка оператором",
    "technical_failure": "технический сбой",
    "unsafe": "небезопасная или неразрешённая тема",
}

INTENT_LABELS = {
    "yes": "клиент соглашается",
    "agree": "клиент соглашается",
    "confirm": "клиент подтверждает",
    "no": "клиент отвечает отказом",
    "refusal": "клиент отказывается",
    "decline": "клиент отказывается",
    "not_interested": "клиенту не интересно",
    "repeat": "клиент просит повторить",
    "question": "у клиента есть вопрос",
    "callback": "клиент просит перезвонить",
    "call_later": "клиент просит перезвонить позже",
    "area_provided": "клиент явно назвал числом площадь помещения",
    "busy": "клиенту неудобно говорить",
    "no_time": "клиенту неудобно говорить",
    "expensive": "клиент считает предложение дорогим",
    "already_have": "у клиента уже есть оборудование",
    "unsafe": "небезопасная или неразрешённая тема",
    "opt_out": "клиент просит больше не звонить",
}


def _label(value: str) -> str:
    hint = INTENT_LABELS.get(value)
    return f"`{value}` ({hint})" if hint else f"`{value}`"


def _text(utterances: dict[str, str], utterance_id: str | None) -> str:
    if utterance_id is None:
        return ""
    text = utterances.get(utterance_id)
    if text is None:
        raise ValueError(f"utterance not found: {utterance_id}")
    return text


def _successors(node) -> list[str]:
    if isinstance(node, Say):
        return [node.next]
    if isinstance(node, Ask):
        return [route.target for route in sorted(node.routes, key=lambda r: (r.intent, r.target))]
    return []


def _ordered_nodes(graph: Graph) -> list:
    """Return reachable nodes in breadth-first order from entry/global routes."""
    by_id = {node.id: node for node in graph.nodes}
    seeds: list[str] = []
    if graph.entry:
        seeds.append(graph.entry)
    for value in (graph.global_routes.opt_out, graph.global_routes.refusal,
                  graph.global_routes.unsafe):
        if value and value not in seeds:
            seeds.append(value)
    if not seeds:
        return [by_id[key] for key in sorted(by_id)]

    ordered: list = []
    seen: set[str] = set()
    queue: deque[str] = deque(seeds)
    while queue:
        node_id = queue.popleft()
        if node_id in seen:
            continue
        node = by_id.get(node_id)
        if node is None:
            continue
        seen.add(node_id)
        ordered.append(node)
        successors = _successors(node)
        if isinstance(node, Ask):
            successors = successors + [node.fallback]
        for target in successors:
            if target not in seen:
                queue.append(target)
    # Unreachable nodes are not part of the conversation. Keep the compiler
    # deterministic if a draft contains one; validation normally excludes it.
    return ordered


def compile_prompt(graph: Graph, *, scenario_name: str, version: int,
                   expected_digest: str | None = None) -> dict:
    """Build the immutable prompt payload from one approved graph revision.

    ``expected_digest`` is optional for direct unit use. The API supplies the
    authoritative graph digest and the caller must only use an approved
    version. No timestamp or mutable metadata is included, so identical graph
    input produces identical prompt text.
    """
    if not isinstance(scenario_name, str) or not scenario_name.strip():
        raise ValueError("scenario name required")
    if type(version) is not int or version < 1:
        raise ValueError("positive scenario version required")
    if not isinstance(graph, Graph):
        raise ValueError("approved graph required")
    issues = validate_graph(graph)
    if issues:
        raise ValueError(f"invalid scenario graph: {issues[:3]}")
    utterances = {utterance.id: utterance.text for utterance in graph.utterances}
    nodes = _ordered_nodes(graph)
    limits = graph.limits

    lines: list[str] = []
    lines.append(
        "Ты — автоматический голосовой помощник компании «Про Климат». "
        f"Проводишь телефонный разговор по утверждённому сценарию "
        f"«{scenario_name.strip()}» (версия {version}, ревизия {graph.revision})."
    )
    lines.append(
        "Говори по-русски, естественно и кратко, одним-двумя предложениями. "
        "Не произноси внутренние идентификаторы, служебные метки, JSON и имена узлов."
    )
    lines.append(
        "Не выдумывай цены, скидки, сроки, наличие, технические характеристики и иные "
        "факты, которых нет в сценарии. Не обещай встречу, заказ, доставку или "
        "обратный звонок, если это прямо не предусмотрено сценарием."
    )
    lines.append(
        "Следуй шагам ниже. Если клиент отвечает по смыслу на один из вариантов, "
        "переходи к соответствующему шагу; если ни один вариант не подходит — "
        "используй резервный переход. Не повторяй один и тот же вопрос бесконечно."
    )
    lines.append(
        "Не пропускай шаги и не задавай два вопроса подряд. После каждого вопроса "
        "остановись и дождись ответа клиента. Если текущий шаг — утверждение, а "
        "следующий — вопрос, произнеси утверждение и задай этот вопрос в одном "
        "ответе, затем дождись ответа."
    )
    lines.append(
        "Если ответ клиента уклончивый или не содержит запрошенных данных "
        "(например, «ну, блин», «не знаю»), не считай вопрос отвеченным и не "
        "переходи к завершению: используй предусмотренный сценарием резервный "
        "переход и уточни вопрос."
    )
    lines.append(
        f"Лимиты сценария: не более {limits.max_turns} реплик, не дольше "
        f"{limits.max_duration_s} секунд, не более {limits.max_node_visits} "
        "посещений одного шага."
    )
    lines.append("")
    if graph.entry:
        entry = next((node for node in nodes if node.id == graph.entry), None)
        if entry is None:
            raise ValueError("scenario entry node is missing")
        lines.append(f"Начало: начни разговор со шага `{graph.entry}`.")
    else:
        lines.append("Начало: сценарий не задаёт отдельного стартового шага; начни с первого шага ниже.")
    lines.append("")
    lines.append("Шаги сценария:")
    for node in nodes:
        if isinstance(node, Say):
            text = _text(utterances, node.utterance_id)
            lines.append(
                f"- `{node.id}` — скажи: «{text}». После этого перейди к шагу `{node.next}`."
            )
        elif isinstance(node, Ask):
            text = _text(utterances, node.utterance_id)
            lines.append(f"- `{node.id}` — задай вопрос: «{text}».")
            for route in sorted(node.routes, key=lambda r: (r.intent, r.target)):
                lines.append(
                    f"  - Если ответ соответствует намерению {_label(route.intent)} — "
                    f"перейди к шагу `{route.target}`."
                )
            lines.append(
                f"  - Если ни один вариант не подходит — перейди к шагу `{node.fallback}`."
            )
            if node.captures:
                captures = ", ".join(
                    f"{item.field} ({item.type})"
                    for item in sorted(node.captures, key=lambda c: (c.field, c.type))
                )
                lines.append(
                    f"  - Поля {captures} должны быть явно названы клиентом. Пока они "
                    "не названы, не переходи по маршруту, который требует их заполнения; "
                    "используй резервный переход и уточни вопрос."
                )
        elif isinstance(node, End):
            label = OUTCOME_LABELS.get(node.outcome, node.outcome)
            text = _text(utterances, node.utterance_id)
            suffix = f" Скажи: «{text}»." if text else ""
            lines.append(
                f"- `{node.id}` — заверши разговор с результатом `{node.outcome}` "
                f"({label}).{suffix} После финальной фразы вызови `end_call` "
                f"с outcome=`{node.outcome}`."
            )
        else:  # pragma: no cover - the strict Graph union prevents this
            raise ValueError("unknown scenario node type")

    global_lines: list[str] = []
    for field, phrase in (
        ("opt_out", "клиент просит больше не звонить или удалить контакт"),
        ("refusal", "клиент отказывается от предложения"),
        ("unsafe", "клиент поднимает небезопасную или неразрешённую тему"),
    ):
        target = getattr(graph.global_routes, field)
        if target:
            global_lines.append(
                f"- Если {phrase} — перейди к шагу `{target}`."
            )
    if global_lines:
        lines.append("")
        lines.append("Глобальные правила (применяй в любой момент разговора):")
        lines.extend(global_lines)

    lines.append("")
    lines.append(
        "Если клиент не хочет продолжать разговор, не спорь и заверши его по "
        "соответствующему шагу сценария."
    )
    lines.append(
        "Для завершения звонка используй инструмент `end_call(outcome)`. Вызывай "
        "его только после финальной фразы завершающего шага сценария."
    )
    prompt = "\n".join(lines).strip() + "\n"
    return {
        "prompt": prompt,
        "prompt_sha256": sha256(prompt.encode("utf-8")).hexdigest(),
        "graph_digest": expected_digest,
    }
