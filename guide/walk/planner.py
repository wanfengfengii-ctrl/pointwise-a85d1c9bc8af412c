"""Safety planning for paired wheelchair teams on fixed narrow routes.

A route is a simple node list ``[start, ..., promised_hall]``.  Every
non-hall node (a stopping zone / panel) holds at most one team at a time;
halls accept both teams simultaneously.

A wave authorizes at most one next step per requested card.  The planner
only signs a combination when *every* realization of that round -- any
subset of authorized teams actually moving (the rest confirm ``stayed``)
and every legal processing order -- leaves both teams a completable
route to their halls.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from itertools import permutations


@dataclass(frozen=True)
class TeamPlan:
    card_id: str
    route: tuple[str, ...]
    progress: int = 0  # index of the node the team currently occupies


def next_step(team: TeamPlan) -> tuple[str, str] | None:
    """Return ``(from_node, to_node)`` for the team's next step, or None at hall."""
    if team.progress >= len(team.route) - 1:
        return None
    return team.route[team.progress], team.route[team.progress + 1]


def _move_is_legal(routes, halls, config, team_index: int) -> bool:
    """Whether team ``team_index`` may advance one edge in ``config``."""
    route = routes[team_index]
    k = config[team_index]
    if k >= len(route) - 1:
        return False
    destination = route[k + 1]
    if destination in halls:
        return True
    other = 1 - team_index
    return destination != routes[other][config[other]]


def configuration_solvable(routes, halls, config) -> bool:
    """There is a legal interleaving of the remaining steps for both teams."""
    r0, r1 = routes
    goal0, goal1 = len(r0) - 1, len(r1) - 1

    @lru_cache(maxsize=None)
    def search(k0: int, k1: int) -> bool:
        if k0 == goal0 and k1 == goal1:
            return True
        config = (k0, k1)
        if k0 < goal0 and _move_is_legal(routes, halls, config, 0) and search(k0 + 1, k1):
            return True
        if k1 < goal1 and _move_is_legal(routes, halls, config, 1) and search(k0, k1 + 1):
            return True
        return False

    return search(config[0], config[1])


def grant_is_safe(teams: tuple[TeamPlan, ...], halls: frozenset[str] | set[str],
                  granted: tuple[int, ...]) -> bool:
    """Check every realization of authorizing the steps of ``granted`` teams.

    ``granted`` contains team indices whose current next step is authorized.
    Each such team may either move that step or confirm it stays; when several
    move in the same round they may be processed in any order.
    """
    routes = tuple(team.route for team in teams)
    halls = frozenset(halls)
    start_config = tuple(team.progress for team in teams)
    if not configuration_solvable(routes, halls, start_config):
        return False
    for mask in range(1 << len(granted)):
        movers = tuple(granted[j] for j in range(len(granted)) if mask & (1 << j))
        for order in permutations(movers):
            config = list(start_config)
            for team_index in order:
                if not _move_is_legal(routes, halls, tuple(config), team_index):
                    return False
                config[team_index] += 1
            if not configuration_solvable(routes, halls, tuple(config)):
                return False
    return True


@dataclass(frozen=True)
class WaveDecision:
    mode: str  # 'all' or 'first_move'
    authorized: tuple[int, ...]  # team indices authorized (in request order)
    conflict: bool = False


def plan_wave(teams: tuple[TeamPlan, ...], halls: frozenset[str] | set[str],
               requested: tuple[int, ...], policy: str) -> WaveDecision | None:
    """Decide the authorization for one wave request.

    ``requested`` is the tuple of team indices named in ``cards`` (1 or 2).
    Returns None when no requested step is realizable safely (refuse the wave).
    """
    for index in requested:
        if next_step(teams[index]) is None:
            return None
    # Both requested steps can be jointly honoured in every combination/order.
    if len(requested) == 2 and grant_is_safe(teams, halls, requested):
        return WaveDecision('all', requested)
    solo_safe = tuple(index for index in requested if grant_is_safe(teams, halls, (index,)))
    if len(solo_safe) == 2:
        # Both steps are each walkable but cannot be jointly guaranteed.
        if policy == 'field':
            return WaveDecision('first_move', requested, conflict=True)
        # dispatch: the dispatch platform pre-designates one safe step.  Pick
        # the first registered team deterministically.
        chosen = min(solo_safe)
        return WaveDecision('all', (chosen,), conflict=True)
    if len(solo_safe) == 1:
        # Only one requested item is feasible: authorize just that item,
        # preserving the request order for the returned authorization list.
        return WaveDecision('all', solo_safe)
    return None
