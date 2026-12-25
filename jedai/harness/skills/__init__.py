"""System 1 skills available to the harness."""

from __future__ import annotations

from ..skill import SkillRegistry
from .boot import BootToGame
from .datapad import AbortMissions, CleanWaypoints, DestroyVehicle, HeldMissions
from .converse import Converse
from .deliver import CloseIn, LevelRoute, MissionNpc
from .navigation import Dismount, FollowWaypoint, Mount, NavigateTo
from .find import FindNearest
from .mission import TakeMission
from .recover import RecoverFromDeath
from .support import Frog, Tend
from .travel import TravelTo


def default_registry(runner, state, settings) -> SkillRegistry:
    reg = SkillRegistry()
    for cls in (NavigateTo, Mount, Dismount, CleanWaypoints, DestroyVehicle, RecoverFromDeath, TravelTo, TakeMission, FindNearest, FollowWaypoint,
                MissionNpc, AbortMissions, HeldMissions, CloseIn, LevelRoute, Converse, BootToGame, Tend, Frog):
        reg.register(cls(runner, settings))
    return reg
