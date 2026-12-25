"""
Skill cards (CAPABILITIES 5.4, ROLES task A4): what each skill and procedure is for, what it needs, how it fails and what
to try then. For whoever chooses: a rule, the small decision model, or the 27B as tool definitions:

    python -m jedai.harness.cards              # the cards, readable
    python -m jedai.harness.cards --tools      # OpenAI-style tool definitions (llama-server)

A card describes, it doesn't decide. `never` marks what must not be offered to a model at all, with the reason.
tests/test_cards.py holds every card against the code: the skill exists, so do its arguments.
"""
from __future__ import annotations

import json


def arg(kind: str, what: str, needed: bool = False, choices=None) -> dict:
    return {"type": kind, "what": what, "needed": needed, "choices": choices}


# --- L2: skills (registry names). One job, seconds to minutes ---------------------------------------
SKILLS = {
    "navigate_to": {
        "does": "Walk to coordinates on this planet, on foot, round whatever is in the way. Uses ways he knows first.",
        "args": {"x": arg("number", "east-west coordinate", True), "z": arg("number", "north-south coordinate", True),
                 "label": arg("string", "name for the waypoint, starting route_, badge_ or bot_", True),
                 "radius": arg("number", "a badge's area: arrive inside it and wait for the badge in chat"),
                 "stop": arg("number", "close enough, in metres")},
        "minutes": "0.5 per 100 m on a way he knows, 1 to 3 on new ground",
        "needs": "coordinates from a waypoint, the travel points or the badge list; not further than 1.5 km",
        "fails": {"no_progress": "15 minutes without getting 5 m closer", "trapped": "stuck 12 times within 40 m",
                  "elsewhere": "a shuttle or the cloning took him somewhere else",
                  "game_frozen": "the client has crashed: the picture stands still", "waypoint_not_set": "the game didn't take /waypoint",
                  "no_badge_message": "inside the area, but no badge in chat", "outside_radius": "stopped short of the area"},
        "then": {"no_progress": ["travel_to", "navigate_to"], "trapped": ["navigate_to"], "elsewhere": ["navigate_to"], "game_frozen": ["boot"]},
    },
    "follow_waypoint": {
        "does": "Walk to a waypoint that is already on the panel but whose coordinates aren't known (a mission's).",
        "args": {"expect": arg("number", "the distance the panel shows now"), "label": arg("string", "the row's name", True),
                 "stop": arg("number", "close enough, in metres"),
                 "sights": arg("array", "what is known of the place: [x, z, metres, direction]")},
        "minutes": "1 to 6 for 100 to 300 m in a city",
        "needs": "the row on the panel; not further than 700 m",
        "fails": {"no_waypoint": "no row like it on the panel", "lost_waypoint": "the row couldn't be read any more",
                  "no_progress": "15 minutes without getting 5 m closer", "dead": "he was killed on the way"},
        "then": {"no_waypoint": ["held_missions"], "no_progress": ["follow_waypoint"], "dead": ["recover_from_death"]},
    },
    "close_in": {
        "does": "The last 25 m to a waypoint: first person, by the arrow, short steps.",
        "args": {"title": arg("string", "the row's name", True), "stop_m": arg("number", "close enough, in metres")},
        "minutes": "0.2", "needs": "less than 25 m to go",
        "fails": {"blocked": "something is in the way", "too_far": "more than 25 m", "waypoint_row_lost": "the row is gone"},
        "then": {"blocked": ["follow_waypoint"], "too_far": ["follow_waypoint"], "waypoint_row_lost": ["held_missions"]},
    },
    "mission_npc": {
        "does": "Find the person a delivery's waypoint stands for, by his name tag, and talk to him (fetch or hand over).",
        "args": {"title": arg("string", "the mission's title", True), "reach_m": arg("number", "how far off he may stand"),
                 "tries": arg("integer", "how many rounds of looking")},
        "minutes": "0.3 to 2", "needs": "within about 10 m of the mission's waypoint, on foot",
        "fails": {"npc_not_talked": "nobody answered: a wall between them, or the wrong person"},
        "then": {"npc_not_talked": ["navigate_to", "close_in"]},
    },
    "converse": {
        "does": "Talk to somebody who answers with choices (trainer, junk dealer, quest giver); give the answers asked for, by their words.",
        "args": {"who": arg("string", "what his name starts with", True),
                 "say": arg("array", "the answers to give, in order; none: only look at what he offers")},
        "minutes": "0.3", "needs": "within 20 m of him, on foot. It never gives an answer that could cost something",
        "fails": {"nobody_there": "nobody of that name can be targeted", "he_didnt_answer": "nothing new on the screen",
                  "no_such_answer": "what we wanted to say isn't among the choices (they are in the result)"},
        "then": {"nobody_there": ["find_nearest"], "he_didnt_answer": ["converse"]},
    },
    "tend": {"does": "First aid on a friend.", "args": {}, "never": "only for a support character, by scripts/go.py tend"},
    "frog": {"does": "Pick lines in the blue frog's windows.", "args": {},
             "never": "the bot never uses a blue frog (Marc, 25 Dec); a support character does, by scripts/go.py frog"},
    "take_mission": {
        "does": "Open the mission terminal he stands at, choose a delivery and accept it.",
        "args": {"prefer": arg("string", "short = lowest pay, in this city; rich = highest pay, another city", choices=["short", "rich"]),
                 "dry_run": arg("boolean", "read the list, take nothing")},
        "minutes": "0.5", "needs": "within 5 m of a mission terminal; no mission held",
        "fails": {"terminal_too_far": "the game says so", "no_missions_read": "the list couldn't be read",
                  "no_mission_browser": "the window didn't open", "no_suitable_mission": "none within the limits set"},
        "then": {"terminal_too_far": ["find_nearest"], "no_mission_browser": ["find_nearest"], "no_missions_read": ["take_mission"]},
    },
    "find_nearest": {
        "does": "Find the closest place of a kind (mission, bank, bazaar, ticket ...) and walk up to it; far away: only say where.",
        "args": {"what": arg("string", "the kind of place", True), "use_range": arg("number", "close enough to use it, in metres"),
                 "near": arg("boolean", "he is already beside it"), "approach": arg("boolean", "walk up to it"),
                 "dry_run": arg("boolean", "only say what is there")},
        "minutes": "0.2 to 1", "needs": "nothing",
        "fails": {"none_in_range": "nothing of that name in view", "waypoint_not_read": "/find answered, but not where",
                  "not_reached": "seen, but not reached"},
        "then": {"none_in_range": ["navigate_to", "travel_to"], "not_reached": ["find_nearest"], "waypoint_not_read": ["find_nearest"]},
    },
    "travel_to": {
        "does": "From the port he stands at: buy a ticket, go to the shuttle, wait for it, fly. Costs credits.",
        "args": {"to": arg("string", "the port's name", True), "to_planet": arg("string", "its planet, if not this one"),
                 "have_ticket": arg("boolean", "he holds the ticket already"), "dry_run": arg("boolean", "only check")},
        "minutes": "2 to 8 (shuttles come every few minutes)", "needs": "standing at a port, enough credits, on foot",
        "fails": {"not_at_a_travel_point": "no port here", "unknown_destination": "no port of that name",
                  "purchase_failed": "no ticket: too far from the terminal, or not enough credits",
                  "port_not_interplanetary": "only starports fly to other planets",
                  "board_shuttle_wait_timeout": "seven minutes at the shuttle and not aboard"},
        "then": {"not_at_a_travel_point": ["navigate_to"], "port_not_interplanetary": ["travel_to"],
                 "board_shuttle_wait_timeout": ["travel_to"]},
    },
    "mount": {"does": "Call the vehicle and get on.", "args": {}, "minutes": "0.3",
              "needs": "a working vehicle (this character has none)", "fails": {"no_mount_key": "no key is set for it"},
              "then": {"no_mount_key": ["navigate_to"]}},
    "dismount": {"does": "Get off and store the vehicle.", "args": {}, "minutes": "0.1", "needs": "mounted", "fails": {}, "then": {}},
    "held_missions": {"does": "Look in the datapad which missions he holds.", "args": {"max_check": arg("integer", "icons to look at")},
                      "minutes": "0.3", "needs": "nothing", "fails": {"datapad_not_found": "the datapad didn't open"},
                      "then": {"datapad_not_found": ["held_missions"]}},
    "clean_waypoints": {"does": "Delete the bot's own waypoints (route_, badge_, bot_) so the panel stays readable.",
                        "args": {"keep": arg("array", "names to leave"), "extra": arg("array", "names on the panel that go too"),
                                 "dry_run": arg("boolean", "only say which")},
                        "minutes": "0.3 to 1", "needs": "nothing", "fails": {"anomaly": "one wouldn't go; a picture is kept"},
                        "then": {"anomaly": ["clean_waypoints"]}},
    "abort_missions": {"does": "Drop the missions he holds. Their work is lost.",
                       "args": {"titles": arg("array", "only these"), "keep": arg("array", "not these"),
                                "probe": arg("boolean", "look in the datapad even if none is known"), "dry_run": arg("boolean", "only say which")},
                       "minutes": "0.5", "needs": "a mission that can't be finished", "fails": {"still_listed": "it is still there"},
                       "then": {"still_listed": ["abort_missions"]}},
    "recover_from_death": {"does": "Killed: take the clone and walk out of the cloning centre.",
                           "args": {"dry_run": arg("boolean", "only look"), "route_only": arg("boolean", "cloned already: only walk out")},
                           "minutes": "1 to 3", "needs": "the clone window",
                           "fails": {"no_clone_window": "he isn't dead", "no_route": "no recorded way out of this centre"},
                           "then": {"no_route": ["navigate_to"]}},
    "boot": {"does": "Start the game if it isn't running, log in, enter the world.",
             "args": {"character": arg("string", "who, if there are several"), "timeout_s": arg("number", "give up after")},
             "minutes": "1 to 3", "needs": "nothing",
             "fails": {"login_failed": "the server said no", "game_not_running": "it didn't start", "timeout": "too slow",
                       "client_wont_stay_up": "it crashed three times"},
             "then": {"timeout": ["boot"]}},
    "destroy_vehicle": {"does": "Destroy a vehicle in the datapad.", "args": {}, "never": "can't be undone: only on Marc's word (AGENTS rule 10)"},
    "level_route": {"does": "Walk to another level by the server's navmesh.", "args": {}, "never": "uses the navmesh (Marc, 27 Nov: never at runtime)"},
}

# --- L3: procedures (chain.py, scripts/go.py). Several skills, with their own recovery --------------
PROCEDURES = {
    "deliver": {"does": "Earn credits: take delivery missions and finish them, one after another. Picks up an unfinished one.",
                "args": {"count": arg("integer", "how many"), "prefer": arg("string", "short = in this city, rich = pays more, another city",
                                                                         choices=["short", "rich"]),
                         "max_min": arg("number", "don't start another after this many minutes")},
                "minutes": "5 to 10 each in a city", "needs": "a city with a mission terminal"},
    "travel": {"does": "Go to a port, from wherever he is on this planet: walk to the nearest port, fly.",
               "args": {"to": arg("string", "the port's name", True), "to_planet": arg("string", "its planet, if not this one")},
               "minutes": "4 to 10", "needs": "credits for the ticket"},
    "goto": {"does": "Walk to coordinates on this planet.",
             "args": {"x": arg("number", "east-west", True), "z": arg("number", "north-south", True), "stop": arg("number", "metres")},
             "minutes": "1 to 10", "needs": "not further than 1.5 km, inside a city"},
    "badge": {"does": "Walk to an exploration badge inside a city on this planet and wait for it.",
              "args": {"key": arg("string", "badge_...", True)}, "minutes": "2 to 12", "needs": "a badge inside a city, on this planet"},
    "find": {"does": "Go to the closest place of a kind (bank, mission, bazaar ...).", "args": {"what": arg("string", "the kind", True)},
             "minutes": "1 to 10", "needs": "nothing"},
    "talk": {"does": "Go to the closest person of a kind (junk, trainer_artisan, trainer_medic ...) and see what he offers.",
             "args": {"what": arg("string", "the kind", True), "say": arg("array", "answers to give, in order")},
             "minutes": "1 to 10", "needs": "nothing"},
    "recover": {"does": "If he is dead: clone and walk out.", "args": {}, "minutes": "1 to 3", "needs": "nothing"},
    "observe": {"does": "One look: where he is, his bars, the panel, open windows, the mission he holds. Presses nothing.",
                "args": {}, "minutes": "0.1", "needs": "nothing"},
}


def tool_definitions(cards: dict | None = None) -> list[dict]:
    """The cards as tool definitions for llama-server (OpenAI format). `never` cards are left out."""
    out = []
    for name, c in (cards if cards is not None else PROCEDURES).items():
        if c.get("never"):
            continue
        text = [c["does"], f"Takes {c['minutes']} min." if c.get("minutes") else "", f"Needs: {c['needs']}." if c.get("needs") else ""]
        if c.get("fails"):
            text.append("Can fail with " + "; ".join(f"{k} ({v})" for k, v in c["fails"].items()) + ".")
        props = {}
        for k, a in c["args"].items():
            props[k] = {"type": a["type"], "description": a["what"], **({"enum": a["choices"]} if a["choices"] else {}),
                        **({"items": {}} if a["type"] == "array" else {})}
        out.append({"type": "function", "function": {
            "name": name, "description": " ".join(t for t in text if t),
            "parameters": {"type": "object", "properties": props, "required": [k for k, a in c["args"].items() if a["needed"]]}}})
    return out


def next_steps(skill: str, reason: str) -> list[str]:
    """What to try after this skill failed for this reason (a hint, not a rule)."""
    return list((SKILLS.get(skill, {}).get("then") or {}).get(reason, []))


def main():
    import sys
    if "--tools" in sys.argv:
        print(json.dumps(tool_definitions(SKILLS if "--skills" in sys.argv else PROCEDURES), indent=1))
        return
    for title, cards in (("Procedures", PROCEDURES), ("Skills", SKILLS)):
        print(f"\n{title}\n")
        for name, c in cards.items():
            args = ", ".join(k + ("" if a["needed"] else "?") for k, a in c["args"].items())
            print(f"{name}({args}): {c['does']}" + (f"  NEVER: {c['never']}" if c.get("never") else ""))
            for k, v in (c.get("fails") or {}).items():
                nxt = next_steps(name, k)
                print(f"    {k}: {v}" + (f" -> {', '.join(nxt)}" if nxt else ""))


if __name__ == "__main__":
    main()
