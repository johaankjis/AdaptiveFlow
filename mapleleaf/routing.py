"""Conventional shortest-path routing (M2 baseline policy).

Policy: minimise hop count.  Among equal-hop paths, choose the path whose
full node-ID tuple (source through destination) is smallest under Python's
lexical tuple/string ordering (Unicode code point order).  The result
depends only on the set of nodes and links, never on their order in the
topology file.

Link capacity and delay are deliberately ignored by this policy.
"""

from __future__ import annotations

from typing import Dict, Optional, Tuple

from mapleleaf.topology import Topology

__all__ = ["UnknownNodeError", "shortest_path"]


class UnknownNodeError(KeyError):
    """Raised when the source or destination is not a node of the topology."""


def shortest_path(
    topology: Topology, source: str, destination: str
) -> Optional[Tuple[str, ...]]:
    """Return the deterministic shortest path from ``source`` to ``destination``.

    * Returns a tuple of node IDs including both endpoints.
    * ``source == destination`` returns ``(source,)``.
    * Returns ``None`` when both nodes exist but no path connects them.
    * Raises :class:`UnknownNodeError` (a ``KeyError``) when either node is
      not in the topology; the source is checked first.
    """
    for node_id in (source, destination):
        if not topology.has_node(node_id):
            raise UnknownNodeError(node_id)

    # Breadth-first search, one hop layer at a time.  Every path to a node in
    # layer d has length d + 1, so the lexically smallest path to v is the
    # minimum of best[u] + (v,) over its predecessors u in layer d - 1.
    best: Dict[str, Tuple[str, ...]] = {source: (source,)}
    frontier = [source]
    while frontier and destination not in best:
        candidates: Dict[str, Tuple[str, ...]] = {}
        for u in frontier:
            path_u = best[u]
            for v in topology.neighbors(u):
                if v in best:
                    continue
                path_v = path_u + (v,)
                current = candidates.get(v)
                if current is None or path_v < current:
                    candidates[v] = path_v
        best.update(candidates)
        frontier = sorted(candidates)
    return best.get(destination)
