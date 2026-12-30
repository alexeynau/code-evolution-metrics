"""Measure propagation cost independently of how dependencies were found."""

from ._models import NoSnapshotError

# Target payload per batch of reachability masks, excluding Python object overhead.
_MASK_BITS = 16 * 1024 * 1024 * 8


def reachable(graph: dict[str, set[str]], start: str) -> set[str]:
    """Return reachable vertices, including the starting vertex."""
    seen = {start}
    stack = [start]
    while stack:
        current = stack.pop()
        for target in graph[current]:
            if target not in seen:
                seen.add(target)
                stack.append(target)
    return seen


def dependency_matrix(graph: dict[str, set[str]], *, transitive: bool) -> list[bytearray]:
    """Return the direct or transitive dependency matrix in graph iteration order."""
    index = {name: i for i, name in enumerate(graph)}
    rows = []
    for name, direct in graph.items():
        targets = reachable(graph, name) if transitive else direct
        row = bytearray(len(index))
        for target in targets:
            row[index[target]] = 1
        rows.append(row)
    return rows


def _finish_order(reverse: dict[str, list[str]]) -> list[str]:
    """Return DFS postorder without recursing on long dependency chains."""
    seen = set()
    order = []
    for start, predecessors in reverse.items():
        if start in seen:
            continue
        seen.add(start)
        stack = [(start, iter(predecessors))]
        while stack:
            node, neighbors = stack[-1]
            for other in neighbors:
                if other not in seen:
                    seen.add(other)
                    stack.append((other, iter(reverse[other])))
                    break
            else:
                order.append(node)
                stack.pop()
    return order


def _components(graph: dict[str, set[str]]) -> list[tuple[int, set[int]]]:
    """Return (file count, dependency IDs) for each strongly connected component."""
    reverse = {node: [] for node in graph}
    for node, targets in graph.items():
        for target in targets:
            reverse[target].append(node)

    # Kosaraju's first pass on the reversed graph puts sinks first in pass two.
    # Every edge leaving the current component leads to an already numbered one.
    components = []
    component_of = {}
    for start in reversed(_finish_order(reverse)):
        if start in component_of:
            continue
        current = len(components)
        component_of[start] = current
        stack = [start]
        size = 0
        dependencies = set()
        while stack:
            node = stack.pop()
            size += 1
            for target in graph[node]:
                if target not in component_of:
                    component_of[target] = current
                    stack.append(target)
                elif component_of[target] != current:
                    dependencies.add(component_of[target])
        components.append((size, dependencies))
    return components


def _block_pairs(components: list[tuple[int, set[int]]], start: int, stop: int) -> int:
    """Count pairs ending in the given block of files, numbered by component."""
    masks = []
    offset = 0
    pairs = 0
    for size, dependencies in components:
        # A component reaches all of its own files, including each file itself.
        end = offset + size
        mask = 0
        if offset < stop and end > start:
            first = max(offset, start)
            width = min(end, stop) - first
            mask = ((1 << width) - 1) << (first - start)
        for target in dependencies:
            mask |= masks[target]
        masks.append(mask)
        pairs += size * mask.bit_count()
        offset = end
    return pairs


def _pair_count(graph: dict[str, set[str]]) -> int:
    if not graph:
        raise NoSnapshotError("Propagation cost is undefined for an empty graph")
    n = len(graph)
    # If all edges end at sinks, no path can extend past a direct dependency.
    if not any(graph[target] for targets in graph.values() for target in targets):
        return n + sum(map(len, graph.values()))

    components = _components(graph)
    # Each destination file gets one bit. Split wide masks into disjoint
    # blocks so that large repositories need no full quadratic bit matrix.
    width = max(1, _MASK_BITS // len(components))
    return sum(
        _block_pairs(components, start, min(start + width, n))
        for start in range(0, n, width)
    )


def propagation_cost_from_graph(graph: dict[str, set[str]]) -> float:
    """Return the fraction of reachable ordered pairs, including the diagonal."""
    return _pair_count(graph) / len(graph)**2
