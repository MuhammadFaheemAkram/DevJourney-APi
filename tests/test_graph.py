"""
THE LEARNING GRAPH'S RULES, checked on thousands of random graphs (Phase 5).

PROPERTY-BASED TESTING (Hypothesis)
A normal test checks one example you thought of. A property test states a
RULE ("every topic comes after its prerequisites") and Hypothesis invents
the examples: random graphs, empty ones, long chains, diamonds, cycles. When
a rule breaks, it SHRINKS the failure to the smallest graph that still
breaks it and prints it. The bugs it finds are the ones nobody thought of.

    random_dag()      edges only from a later topic to an earlier one
                      (t5 may need t2, never the other way): a DAG by construction
    random_graph()    any edges at all: often a cycle

The functions under test are pure (app/domain/graph.py): no database, so
each test runs a few hundred examples in well under a second.
"""

from itertools import permutations

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from app.domain.graph import CycleError, find_cycle, topic_states, topological_order
from app.models.enums import TopicState

# conftest.py has autouse fixtures (the frozen clock, table cleaning) that run
# once per TEST, not per example. These tests don't touch them, so that's fine.
GRAPH_SETTINGS = settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])


def names(count: int) -> list[str]:
    result = []
    for index in range(count):
        result.append(f"t{index}")
    return result


@st.composite
def random_dag(draw, max_topics: int = 12):
    """(content order, prerequisites): a random DAG, with the topics in a random file order."""
    count = draw(st.integers(min_value=0, max_value=max_topics))
    topics = names(count)
    prerequisites = {}
    for index, topic_id in enumerate(topics):
        if index == 0:
            continue
        needed = draw(st.lists(st.sampled_from(topics[:index]), max_size=4, unique=True))
        if needed:
            prerequisites[topic_id] = needed
    order = draw(st.permutations(topics))
    return list(order), prerequisites


@st.composite
def random_graph(draw, max_topics: int = 8):
    """Any edges (no self-loops: the content check refuses those first). Often cyclic."""
    count = draw(st.integers(min_value=1, max_value=max_topics))
    topics = names(count)
    prerequisites = {}
    for topic_id in topics:
        others = []
        for other in topics:
            if other != topic_id:
                others.append(other)
        if not others:
            continue
        needed = draw(st.lists(st.sampled_from(others), max_size=3, unique=True))
        if needed:
            prerequisites[topic_id] = needed
    return topics, prerequisites


def respects_prerequisites(path: list[str], prerequisites: dict[str, list[str]]) -> bool:
    position = {}
    for index, topic_id in enumerate(path):
        position[topic_id] = index
    for topic_id, needed in prerequisites.items():
        for prerequisite_id in needed:
            if topic_id in position and prerequisite_id in position:
                if position[prerequisite_id] > position[topic_id]:
                    return False
    return True


def is_real_cycle(cycle: list[str], prerequisites: dict[str, list[str]]) -> bool:
    """[a, b, c, a]: closed, and each topic really needs the next one."""
    if len(cycle) < 3 or cycle[0] != cycle[-1]:  # a self-loop would be [a, a]; we never generate one
        return False
    for current, following in zip(cycle, cycle[1:]):
        if following not in prerequisites.get(current, []):
            return False
    return len(set(cycle[:-1])) == len(cycle) - 1  # no topic twice inside the loop


# --------------------------------------------------------------- topological_order


@GRAPH_SETTINGS
@given(random_dag())
def test_the_path_keeps_every_topic_and_puts_prerequisites_first(dag):
    order, prerequisites = dag
    path = topological_order(order, prerequisites)
    assert sorted(path) == sorted(order)  # nothing lost, nothing duplicated
    assert respects_prerequisites(path, prerequisites)
    assert find_cycle(prerequisites) is None


@GRAPH_SETTINGS
@given(random_dag())
def test_an_order_that_already_respects_prerequisites_is_kept_as_it_is(dag):
    order, prerequisites = dag
    already_valid = topological_order(order, prerequisites)
    assert topological_order(already_valid, prerequisites) == already_valid


@GRAPH_SETTINGS
@given(random_dag(max_topics=6))
def test_the_path_is_the_closest_valid_order_to_the_file_order(dag):
    """
    THE STABILITY RULE, by brute force: of ALL the valid orders, the path is
    the one that keeps the editors' order best (compared position by
    position, like words in a dictionary). 6 topics = 720 orders to try.
    """
    order, prerequisites = dag
    rank = {}
    for index, topic_id in enumerate(order):
        rank[topic_id] = index
    best = None
    for candidate in permutations(order):
        if respects_prerequisites(list(candidate), prerequisites):
            ranks = [rank[topic_id] for topic_id in candidate]
            if best is None or ranks < best:
                best = ranks
    path = topological_order(order, prerequisites)
    assert [rank[topic_id] for topic_id in path] == best


@GRAPH_SETTINGS
@given(random_dag(), st.data())
def test_prerequisites_outside_the_list_are_ignored(dag, data):
    """A roadmap's path ignores the OTHER roadmaps' topics it needs."""
    order, prerequisites = dag
    if not order:
        return
    some = data.draw(st.lists(st.sampled_from(order), unique=True, min_size=1))
    with_outside = {}
    for topic_id, needed in prerequisites.items():
        with_outside[topic_id] = list(needed)
    for topic_id in some:
        with_outside.setdefault(topic_id, []).append("other-roadmap-topic")
    assert topological_order(order, with_outside) == topological_order(order, prerequisites)


# --------------------------------------------------------------------- find_cycle


@GRAPH_SETTINGS
@given(random_graph())
def test_a_cycle_is_reported_exactly_when_no_order_exists(graph):
    topics, prerequisites = graph
    cycle = find_cycle(prerequisites)
    try:
        path = topological_order(topics, prerequisites)
    except CycleError as error:
        assert cycle is not None
        assert is_real_cycle(cycle, prerequisites), cycle
        assert error.cycle == cycle
        return
    assert cycle is None
    assert respects_prerequisites(path, prerequisites)


@GRAPH_SETTINGS
@given(random_dag(), st.data())
def test_one_edge_back_makes_a_cycle_that_is_found(dag, data):
    """Take a DAG with a chain a -> b (a needs b); add "b needs a": always a cycle."""
    order, prerequisites = dag
    edges = []
    for topic_id, needed in prerequisites.items():
        for prerequisite_id in needed:
            edges.append((topic_id, prerequisite_id))
    if not edges:
        return
    topic_id, prerequisite_id = data.draw(st.sampled_from(edges))
    broken = {}
    for key, needed in prerequisites.items():
        broken[key] = list(needed)
    broken.setdefault(prerequisite_id, []).append(topic_id)
    cycle = find_cycle(broken)
    assert cycle is not None and is_real_cycle(cycle, broken), cycle


@GRAPH_SETTINGS
@given(random_graph())
def test_the_same_graph_always_reports_the_same_cycle(graph):
    """Editors see the same error message every time, whatever the dict order."""
    _topics, prerequisites = graph
    reversed_graph = {}
    for topic_id in reversed(list(prerequisites)):
        reversed_graph[topic_id] = list(reversed(prerequisites[topic_id]))
    assert find_cycle(reversed_graph) == find_cycle(prerequisites)


def test_a_cycle_reads_as_who_needs_whom():
    assert find_cycle({"a": ["b"], "b": ["c"], "c": ["a"]}) == ["a", "b", "c", "a"]
    assert find_cycle({"a": ["b"], "b": []}) is None
    assert find_cycle({}) is None


# -------------------------------------------------------------------- topic_states


@GRAPH_SETTINGS
@given(random_dag(), st.data())
def test_states_match_their_definition(dag, data):
    order, prerequisites = dag
    done = set(data.draw(st.lists(st.sampled_from(order), unique=True))) if order else set()
    statuses = topic_states(order, prerequisites, done)
    assert set(statuses) == set(order)
    for topic_id in order:
        status = statuses[topic_id]
        missing = [p for p in prerequisites.get(topic_id, []) if p not in done]
        if topic_id in done:
            assert status.state == TopicState.DONE and status.locked_by == []
        elif missing:
            assert status.state == TopicState.LOCKED and status.locked_by == missing
        else:
            assert status.state == TopicState.READY and status.locked_by == []


@GRAPH_SETTINGS
@given(random_dag())
def test_a_learner_who_follows_the_path_is_never_locked(dag):
    """Complete the path in order: each next topic is READY when you reach it."""
    order, prerequisites = dag
    done = set()
    for topic_id in topological_order(order, prerequisites):
        assert topic_states([topic_id], prerequisites, done)[topic_id].state == TopicState.READY
        done.add(topic_id)
