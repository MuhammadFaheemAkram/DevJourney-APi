"""
THE LEARNING GRAPH (Phase 5): pure functions over "topic -> its prerequisites".

    prerequisites = {"android-flow": ["android-coroutines"], "android-coroutines": [...], ...}

    find_cycle(prerequisites)                   -> None, or ["a", "b", "c", "a"]
    topological_order(order, prerequisites)     -> every topic after its prerequisites
    topic_states(topic_ids, prerequisites, done)-> DONE / READY / LOCKED (+ which prerequisites block)

No database, no HTTP: the content check, the CMS, the catalog snapshot and
the recommendations all call these, and tests/test_graph.py throws
thousands of random graphs at them (Hypothesis).

KAHN'S ALGORITHM (how both find_cycle and topological_order work)
-----------------------------------------------------------------
"In-degree" of a topic = how many prerequisites it still waits for.
    1. every topic with in-degree 0 is free to go: put it in a queue;
    2. take one out, append it to the order, and "remove" it: each topic
       that needed it now waits for one less (in-degree - 1); any that
       reach 0 join the queue;
    3. repeat until the queue is empty.
If every topic came out, there's no cycle and the output is a valid order.
If some never reached in-degree 0, they wait for each other: a CYCLE.
O(topics + edges): one pass, no recursion (no stack overflow on long chains).

Android analogy: Gradle builds modules the same way. A module is built
only after the modules it depends on, and a dependency cycle is a build error.
"""

import heapq
from dataclasses import dataclass, field

from app.models.enums import TopicState


class CycleError(ValueError):
    def __init__(self, cycle: list[str]):
        super().__init__("prerequisites form a cycle: " + " -> ".join(cycle))
        self.cycle = cycle


def _nodes(prerequisites: dict[str, list[str]]) -> set[str]:
    nodes = set(prerequisites)
    for needed in prerequisites.values():
        nodes.update(needed)
    return nodes


def _dependents(prerequisites: dict[str, list[str]]) -> dict[str, list[str]]:
    """The reverse edges: {prerequisite: [topics that need it]}."""
    dependents: dict[str, list[str]] = {}
    for topic_id, needed in prerequisites.items():
        for prerequisite_id in needed:
            dependents.setdefault(prerequisite_id, []).append(topic_id)
    return dependents


def find_cycle(prerequisites: dict[str, list[str]]) -> list[str] | None:
    """
    None for a valid graph (a DAG); otherwise ONE cycle, as a path where
    each topic needs the next and the last repeats the first:
    ["a", "b", "c", "a"] = a needs b, b needs c, c needs a.
    The cycle starts at its alphabetically first topic, so the same graph
    always gives the editor the same message.
    """
    nodes = _nodes(prerequisites)
    waiting = {}
    for node in nodes:
        waiting[node] = len(set(prerequisites.get(node, [])))
    dependents = _dependents(prerequisites)

    queue = []
    for node in nodes:
        if waiting[node] == 0:
            queue.append(node)
    while queue:
        node = queue.pop()
        for dependent in set(dependents.get(node, [])):
            waiting[dependent] = waiting[dependent] - 1
            if waiting[dependent] == 0:
                queue.append(dependent)

    stuck = set()
    for node in nodes:
        if waiting[node] > 0:
            stuck.add(node)
    if not stuck:
        return None

    # Every stuck topic still waits for at least one STUCK prerequisite (else
    # it would have reached 0). Follow those links: in a finite set we must
    # come back to a topic we've seen, and the part from there is a cycle.
    path = [min(stuck)]  # min(): the same graph always reports the same cycle
    seen_at = {path[0]: 0}
    while True:
        current = path[-1]
        candidates = []
        for prerequisite_id in prerequisites.get(current, []):
            if prerequisite_id in stuck:
                candidates.append(prerequisite_id)
        following = min(candidates)
        if following in seen_at:
            return _rotate(path[seen_at[following]:])
        seen_at[following] = len(path)
        path.append(following)


def _rotate(loop: list[str]) -> list[str]:
    """[c, a, b] -> [a, b, c, a]: start at the smallest id, close the loop."""
    start = loop.index(min(loop))
    rotated = loop[start:] + loop[:start]
    return rotated + [rotated[0]]


def topological_order(order: list[str], prerequisites: dict[str, list[str]]) -> list[str]:
    """
    THE PATH: every topic of `order`, each one AFTER its prerequisites,
    otherwise keeping `order` (the editors' order in the content files).

    A STABLE topological sort: Kahn's algorithm with a priority queue (a
    heap) instead of a plain queue. Among the topics that are free to go, it
    always takes the one that comes first in `order`. So when the content
    order already respects every prerequisite, the path IS the content
    order; only topics placed too early move, and only as far as needed.
    Prerequisites outside `order` are ignored (another roadmap's topics
    don't reorder this one). Raises CycleError.
    """
    rank = {}
    for index, topic_id in enumerate(order):
        rank[topic_id] = index

    waiting = {}
    dependents: dict[str, list[str]] = {}
    for topic_id in order:
        needed = set()
        for prerequisite_id in prerequisites.get(topic_id, []):
            if prerequisite_id in rank:
                needed.add(prerequisite_id)
        waiting[topic_id] = len(needed)
        for prerequisite_id in needed:
            dependents.setdefault(prerequisite_id, []).append(topic_id)

    heap = []
    for topic_id in order:
        if waiting[topic_id] == 0:
            heapq.heappush(heap, (rank[topic_id], topic_id))
    result = []
    while heap:
        _rank, topic_id = heapq.heappop(heap)
        result.append(topic_id)
        for dependent in dependents.get(topic_id, []):
            waiting[dependent] = waiting[dependent] - 1
            if waiting[dependent] == 0:
                heapq.heappush(heap, (rank[dependent], dependent))

    if len(result) < len(order):
        inside = {}
        for topic_id in order:
            kept = []
            for prerequisite_id in prerequisites.get(topic_id, []):
                if prerequisite_id in rank:
                    kept.append(prerequisite_id)
            inside[topic_id] = kept
        raise CycleError(find_cycle(inside) or [])
    return result


@dataclass
class TopicStatus:
    state: TopicState
    locked_by: list[str] = field(default_factory=list)  # the prerequisites NOT done, in their listed order


def topic_states(
    topic_ids: list[str], prerequisites: dict[str, list[str]], done: set[str] | dict
) -> dict[str, TopicStatus]:
    """
    One learner's state for each topic:
        DONE    it is in `done`
        READY   not done, and every prerequisite is done
        LOCKED  not done, and `locked_by` lists the prerequisites still to do
    Only DIRECT prerequisites count: if B is locked, then C (which needs B)
    is locked by B, and B's own lock explains the rest. That's the "why
    locked" the apps show: "Finish Coroutines first".
    """
    statuses = {}
    for topic_id in topic_ids:
        if topic_id in done:
            statuses[topic_id] = TopicStatus(TopicState.DONE)
            continue
        missing = []
        for prerequisite_id in prerequisites.get(topic_id, []):
            if prerequisite_id not in done:
                missing.append(prerequisite_id)
        if missing:
            statuses[topic_id] = TopicStatus(TopicState.LOCKED, missing)
        else:
            statuses[topic_id] = TopicStatus(TopicState.READY)
    return statuses
