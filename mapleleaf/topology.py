"""Versioned, validated network topology model.

A topology file is a JSON object with exactly these top-level fields::

    {
      "schema_version": 1,
      "topology_id": "diamond-v1",
      "nodes": [{"id": "h1", "kind": "host"}, ...],
      "links": [
        {"endpoints": ["h1", "s1"], "capacity_bps": 100000000, "delay_ms": 1},
        ...
      ]
    }

Rules enforced by :func:`load_topology` / :func:`parse_topology`:

* ``schema_version`` must be the integer ``SCHEMA_VERSION`` (currently 1).
* ``topology_id`` is a non-empty string.
* ``nodes`` is a non-empty list; each node has exactly ``id`` (non-empty,
  unique string) and ``kind`` (one of ``NODE_KINDS``).
* ``links`` is a list; each link has exactly ``endpoints`` (two distinct,
  known node IDs), ``capacity_bps`` (positive integer, bits per second) and
  ``delay_ms`` (non-negative integer, one-way propagation delay in
  milliseconds).  Links are undirected: at most one link per unordered node
  pair is allowed.
* Unknown fields are rejected at every level.  In particular switch ports
  are intentionally not part of this model; port assignment belongs to the
  emulation/controller adapter.

The loaded :class:`Topology` is immutable.  Link endpoints are stored in
lexical order so that ``Link`` equality does not depend on file orientation;
node and link order otherwise follow the file.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any, Dict, FrozenSet, Iterable, Mapping, Optional, Tuple

__all__ = [
    "SCHEMA_VERSION",
    "NODE_KINDS",
    "TopologyError",
    "Node",
    "Link",
    "Topology",
    "load_topology",
    "parse_topology",
]

SCHEMA_VERSION = 1
NODE_KINDS = frozenset({"host", "switch"})

_TOP_FIELDS = frozenset({"schema_version", "topology_id", "nodes", "links"})
_NODE_FIELDS = frozenset({"id", "kind"})
_LINK_FIELDS = frozenset({"endpoints", "capacity_bps", "delay_ms"})


class TopologyError(ValueError):
    """Raised when a topology document is malformed or inconsistent."""


@dataclass(frozen=True)
class Node:
    id: str
    kind: str  # "host" or "switch"


@dataclass(frozen=True)
class Link:
    """Undirected link; ``a < b`` lexically."""

    a: str
    b: str
    capacity_bps: int
    delay_ms: int

    @property
    def endpoints(self) -> Tuple[str, str]:
        return (self.a, self.b)

    def other(self, node_id: str) -> str:
        if node_id == self.a:
            return self.b
        if node_id == self.b:
            return self.a
        raise KeyError(node_id)


@dataclass(frozen=True)
class Topology:
    schema_version: int
    topology_id: str
    nodes: Tuple[Node, ...]
    links: Tuple[Link, ...]
    _node_index: Mapping[str, Node] = field(init=False, repr=False, compare=False)
    _adjacency: Mapping[str, Tuple[str, ...]] = field(init=False, repr=False, compare=False)
    _link_index: Mapping[FrozenSet[str], Link] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        node_index = {n.id: n for n in self.nodes}
        adjacency: Dict[str, list] = {n.id: [] for n in self.nodes}
        link_index = {}
        for link in self.links:
            adjacency[link.a].append(link.b)
            adjacency[link.b].append(link.a)
            link_index[frozenset((link.a, link.b))] = link
        object.__setattr__(self, "_node_index", node_index)
        object.__setattr__(
            self, "_adjacency", {k: tuple(sorted(v)) for k, v in adjacency.items()}
        )
        object.__setattr__(self, "_link_index", link_index)

    @property
    def node_ids(self) -> Tuple[str, ...]:
        return tuple(n.id for n in self.nodes)

    def has_node(self, node_id: str) -> bool:
        return node_id in self._node_index

    def node(self, node_id: str) -> Node:
        """Return the node; raises ``KeyError`` if unknown."""
        return self._node_index[node_id]

    def neighbors(self, node_id: str) -> Tuple[str, ...]:
        """Adjacent node IDs in lexical order; raises ``KeyError`` if unknown."""
        return self._adjacency[node_id]

    def link(self, u: str, v: str) -> Optional[Link]:
        """The link joining ``u`` and ``v`` (either order), or ``None``."""
        return self._link_index.get(frozenset((u, v)))


def load_topology(path: "str | os.PathLike[str]") -> Topology:
    """Load and validate a topology JSON file.  Raises :class:`TopologyError`."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except json.JSONDecodeError as exc:
        raise TopologyError(f"{path}: invalid JSON: {exc}") from exc
    return parse_topology(data)


def parse_topology(data: Any) -> Topology:
    """Validate an already-decoded JSON document and build a :class:`Topology`."""
    obj = _require_object(data, "topology", _TOP_FIELDS)

    version = obj["schema_version"]
    if not _is_int(version) or version != SCHEMA_VERSION:
        raise TopologyError(
            f"unsupported schema_version {version!r}; expected {SCHEMA_VERSION}"
        )

    topology_id = obj["topology_id"]
    if not isinstance(topology_id, str) or not topology_id:
        raise TopologyError("topology_id must be a non-empty string")

    raw_nodes = obj["nodes"]
    if not isinstance(raw_nodes, list) or not raw_nodes:
        raise TopologyError("nodes must be a non-empty list")
    nodes = []
    seen_ids = set()
    for i, raw in enumerate(raw_nodes):
        where = f"nodes[{i}]"
        n = _require_object(raw, where, _NODE_FIELDS)
        node_id, kind = n["id"], n["kind"]
        if not isinstance(node_id, str) or not node_id:
            raise TopologyError(f"{where}.id must be a non-empty string")
        if node_id in seen_ids:
            raise TopologyError(f"{where}: duplicate node id {node_id!r}")
        if kind not in NODE_KINDS:
            raise TopologyError(
                f"{where}.kind must be one of {sorted(NODE_KINDS)}, got {kind!r}"
            )
        seen_ids.add(node_id)
        nodes.append(Node(id=node_id, kind=kind))

    raw_links = obj["links"]
    if not isinstance(raw_links, list):
        raise TopologyError("links must be a list")
    links = []
    seen_pairs = set()
    for i, raw in enumerate(raw_links):
        where = f"links[{i}]"
        l = _require_object(raw, where, _LINK_FIELDS)
        ends = l["endpoints"]
        if (
            not isinstance(ends, list)
            or len(ends) != 2
            or not all(isinstance(e, str) for e in ends)
        ):
            raise TopologyError(f"{where}.endpoints must be a list of two node IDs")
        u, v = ends
        for e in (u, v):
            if e not in seen_ids:
                raise TopologyError(f"{where}: unknown node {e!r}")
        if u == v:
            raise TopologyError(f"{where}: self-loop on {u!r}")
        pair = frozenset((u, v))
        if pair in seen_pairs:
            raise TopologyError(f"{where}: duplicate link between {u!r} and {v!r}")
        cap = l["capacity_bps"]
        if not _is_int(cap) or cap <= 0:
            raise TopologyError(f"{where}.capacity_bps must be a positive integer")
        delay = l["delay_ms"]
        if not _is_int(delay) or delay < 0:
            raise TopologyError(f"{where}.delay_ms must be a non-negative integer")
        seen_pairs.add(pair)
        a, b = sorted((u, v))
        links.append(Link(a=a, b=b, capacity_bps=cap, delay_ms=delay))

    return Topology(
        schema_version=version,
        topology_id=topology_id,
        nodes=tuple(nodes),
        links=tuple(links),
    )


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _require_object(value: Any, where: str, fields: Iterable[str]) -> Dict[str, Any]:
    if not isinstance(value, dict):
        raise TopologyError(f"{where} must be a JSON object")
    expected = frozenset(fields)
    keys = frozenset(value)
    missing = expected - keys
    if missing:
        raise TopologyError(f"{where}: missing field(s) {sorted(missing)}")
    extra = keys - expected
    if extra:
        raise TopologyError(f"{where}: unknown field(s) {sorted(extra)}")
    return value
