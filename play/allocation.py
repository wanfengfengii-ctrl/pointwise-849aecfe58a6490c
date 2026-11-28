from collections import deque
from dataclasses import dataclass

from play.channels import CHANNELS
from play.overlap import curves_conflict


@dataclass(frozen=True)
class ChannelAssignment:
    channels: tuple[int, ...]


def allocate_notes(notes, *, fixed=None, from_beat=1) -> ChannelAssignment | None:
    """Allocate by note position, with optional fixed channels indexed by position."""
    fixed = {} if fixed is None else fixed
    neighbors = [[] for _ in notes]
    for right, note in enumerate(notes):
        for left in range(right):
            if curves_conflict(notes[left], note, from_beat):
                neighbors[left].append(right)
                neighbors[right].append(left)

    # A conflicting pair must differ. A connected component has at most two orientations.
    parity = {}
    slots = [0] * len(notes)
    for root in range(len(notes)):
        if root in parity:
            continue
        parity[root] = 0
        component = []
        pending = deque([root])
        while pending:
            current = pending.popleft()
            component.append(current)
            other = 1 - parity[current]
            for neighbor in neighbors[current]:
                if neighbor not in parity:
                    parity[neighbor] = other
                    pending.append(neighbor)
                elif parity[neighbor] != other:
                    return None

        root_colors = {CHANNELS.index(fixed[index]) ^ parity[index] for index in component if index in fixed}
        if len(root_colors) > 1:
            return None
        root_color = next(iter(root_colors), 0)
        for index in component:
            slots[index] = CHANNELS[root_color ^ parity[index]]
    return ChannelAssignment(tuple(slots))


def color_groups(keys, edges, fixed=None):
    """Two-color an undirected conflict graph, honoring precolored groups.

    ``keys`` is the deterministic group order, ``edges`` pairs of conflicting
    groups and ``fixed`` maps a group to its required channel. Returns a
    channel per group or ``None`` when the constraints cannot be satisfied.
    """
    fixed = {} if fixed is None else fixed
    neighbors = {key: [] for key in keys}
    for left, right in edges:
        neighbors[left].append(right)
        neighbors[right].append(left)

    parity = {}
    colors = {}
    for root in keys:
        if root in parity:
            continue
        parity[root] = 0
        component = []
        pending = deque([root])
        while pending:
            current = pending.popleft()
            component.append(current)
            other = 1 - parity[current]
            for neighbor in neighbors[current]:
                if neighbor not in parity:
                    parity[neighbor] = other
                    pending.append(neighbor)
                elif parity[neighbor] != other:
                    return None

        root_colors = {CHANNELS.index(fixed[key]) ^ parity[key] for key in component if key in fixed}
        if len(root_colors) > 1:
            return None
        root_color = next(iter(root_colors), 0)
        for key in component:
            colors[key] = CHANNELS[root_color ^ parity[key]]
    return colors
