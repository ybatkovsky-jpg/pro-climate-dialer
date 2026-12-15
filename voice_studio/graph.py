"""Strict graph v1, deterministic serialization and publishable graph validation."""
from collections import defaultdict, deque
from hashlib import sha256
import json
from typing import Annotated, Literal
import unicodedata
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

Key = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
UUIDText = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")]
Revision = Annotated[int, Field(ge=1, le=2**31-1)]
Outcome = Literal["completed", "declined", "do_not_contact_requested",
                  "needs_review", "technical_failure", "unsafe"]


def canonical_uuid(value):
    if not isinstance(value, str) or str(UUID(value)) != value:
        raise ValueError("noncanonical UUID")
    return value


def normalized_text(value):
    if not isinstance(value, str):
        raise ValueError("text required")
    value = unicodedata.normalize("NFC", value)
    if not value.strip() or any(unicodedata.category(c) in {"Cc", "Cf", "Cs"} for c in value):
        raise ValueError("invalid text")
    return value


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Limits(Strict):
    max_turns: int = Field(default=12, ge=1, le=30)
    max_duration_s: int = Field(default=180, ge=1, le=300)
    max_node_visits: int = Field(default=3, ge=1, le=10)


class Utterance(Strict):
    id: Key
    text: str = Field(min_length=1, max_length=1000)
    locale: Literal["ru-RU"] = "ru-RU"

    @field_validator("text")
    @classmethod
    def normalize(cls, value):
        return normalized_text(value)


class Route(Strict):
    intent: Key
    target: Key


class Capture(Strict):
    field: Key
    type: Literal["text", "number", "boolean"]


class Say(Strict):
    id: Key
    type: Literal["say"]
    utterance_id: Key
    next: Key


class Ask(Strict):
    id: Key
    type: Literal["ask"]
    utterance_id: Key
    routes: list[Route] = Field(max_length=800)
    fallback: Key
    captures: list[Capture] = Field(default_factory=list, max_length=16)


class End(Strict):
    id: Key
    type: Literal["end"]
    outcome: Outcome
    utterance_id: Key | None = None


Node = Annotated[Say | Ask | End, Field(discriminator="type")]


class GlobalRoutes(Strict):
    opt_out: Key | None = None
    refusal: Key | None = None
    unsafe: Key | None = None


class Graph(Strict):
    schema_version: Literal[1] = 1
    scenario_id: UUIDText
    revision: Revision
    entry: Key | None = None
    voice_profile_id: UUIDText | None = None
    limits: Limits = Field(default_factory=Limits)
    nodes: list[Node] = Field(default_factory=list, max_length=200)
    global_routes: GlobalRoutes = Field(default_factory=GlobalRoutes)
    utterances: list[Utterance] = Field(default_factory=list, max_length=500)

    @field_validator("scenario_id", "voice_profile_id")
    @classmethod
    def ids(cls, value):
        return None if value is None else canonical_uuid(value)

    @field_validator("schema_version", mode="before")
    @classmethod
    def version_type(cls, value):
        if type(value) is not int:
            raise ValueError("integer schema version required")
        return value


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def hash_json(value):
    return sha256(canonical_json(value).encode("utf-8")).hexdigest()


def canonical_graph(graph):
    # All lists here are ID-keyed sets, not layout order or priority order.
    # Duplicates remain visible to the validator; no lossy dict conversion.
    value = graph.model_dump(mode="json")
    value["nodes"].sort(key=lambda node: node["id"])
    value["utterances"].sort(key=lambda item: item["id"])
    for node in value["nodes"]:
        if node["type"] == "ask":
            node["routes"].sort(key=lambda item: (item["intent"], item["target"]))
            node["captures"].sort(key=lambda item: (item["field"], item["type"]))
    return canonical_json(value)


def graph_digest(graph):
    return sha256(canonical_graph(graph).encode("utf-8")).hexdigest()


def text_digest(graph):
    return hash_json(sorted((u.model_dump(mode="json") for u in graph.utterances),
                            key=lambda u: u["id"]))


def utterance_digest(utterance):
    return hash_json(utterance.model_dump(mode="json"))


def validate_graph(graph):
    """Return bounded machine-readable issues; a draft can be incomplete.

    Normal edges must have a terminating default path even without a global
    refusal. Intent cycles are allowed only with bounded visits and an acyclic
    fallback/default route; the runtime must enforce the visit cap (F09).
    """
    issues = []

    def issue(code, node=None):
        value = {"code": code}
        if node is not None:
            value["node_id"] = node
        if value not in issues:
            issues.append(value)

    nodes = {}
    utterances = set()
    for u in graph.utterances:
        if u.id in utterances:
            issue("duplicate_utterance", u.id)
        utterances.add(u.id)
    for n in graph.nodes:
        if n.id in nodes:
            issue("duplicate_node", n.id)
        nodes[n.id] = n
    if graph.entry not in nodes or isinstance(nodes.get(graph.entry), End):
        issue("invalid_entry")
    if graph.voice_profile_id is None:
        issue("missing_voice_profile")
    globals_ = graph.global_routes.model_dump()
    for key, outcomes in (("opt_out", {"do_not_contact_requested"}),
                          ("refusal", {"declined"}), ("unsafe", {"unsafe", "technical_failure"})):
        target = nodes.get(globals_[key])
        if not isinstance(target, End) or target.outcome not in outcomes:
            issue("invalid_global_" + key)
    adjacency = defaultdict(list)
    defaults = {}
    edge_count = 0
    for node in graph.nodes:
        if node.utterance_id is not None and node.utterance_id not in utterances:
            issue("missing_utterance", node.id)
        if isinstance(node, End):
            if node.outcome in {"completed", "declined"} and node.utterance_id is None:
                issue("missing_utterance", node.id)
            continue
        if isinstance(node, Say):
            adjacency[node.id].append(node.next)
            defaults[node.id] = node.next
        else:
            intents = [r.intent for r in node.routes]
            if not intents or len(intents) != len(set(intents)):
                issue("invalid_intent_routes", node.id)
            if set(intents) & {"opt_out", "refusal", "unsafe"}:
                issue("overrides_global_event", node.id)
            fields = [c.field for c in node.captures]
            if len(fields) != len(set(fields)):
                issue("duplicate_capture", node.id)
            adjacency[node.id].extend(r.target for r in node.routes)
            adjacency[node.id].append(node.fallback)
            defaults[node.id] = node.fallback
        edge_count += len(adjacency[node.id])
        for target in adjacency[node.id]:
            if target not in nodes:
                issue("unknown_target", node.id)
    # Count implicit global edges in the resource budget.
    edge_count += len(defaults) * sum(v is not None for v in globals_.values())
    if edge_count > 800:
        issue("too_many_edges")
    if graph.entry in nodes:
        seen = set()
        queue = deque([graph.entry])
        while queue:
            node_id = queue.popleft()
            if node_id in seen or node_id not in nodes:
                continue
            seen.add(node_id)
            if not isinstance(nodes[node_id], End):
                queue.extend(adjacency[node_id])
                queue.extend(v for v in globals_.values() if v is not None)
        for node_id in sorted(set(nodes) - seen):
            issue("unreachable_node", node_id)
    for node_id in sorted(defaults):
        seen = set()
        current = node_id
        while current in defaults and current not in seen:
            seen.add(current)
            current = defaults[current]
        if current not in nodes or not isinstance(nodes[current], End):
            issue("nonterminating_default", node_id)
    return sorted(issues, key=lambda x: (x["code"], x.get("node_id", "")))
