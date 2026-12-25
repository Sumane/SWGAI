"""
One JSON line per skill call: state before/after, who decided, outcome, time.
This is the future training data for a learned System 2, so it records
everything, including precondition refusals and exceptions.
Real use: SkillLog(settings.data_path("harness_logs")).

25 Dec (ROLES task A3): decisions too, in decisions.jsonl beside it. A decision is a choice between options somebody
could have made otherwise: which mission, which port, what to do after a failure. One line when it is made (state,
options, choice, who and why), one when it's known how it went. tools/decisions.py reads them back; whoever takes a
rule over later (the small model) is measured against these lines.
"""

from __future__ import annotations

import json
import time
import traceback
from pathlib import Path

from .skill import Result, Skill
from .state import WorldState


class Decision:
    """One choice, waiting for its outcome."""

    def __init__(self, log: "SkillLog", ident: str, name: str):
        self.log, self.id, self.name, self.t0, self.ended = log, ident, name, log.clock(), False

    def end(self, ok: bool, reason: str = "", **info) -> None:
        if self.ended:                             # (the first word on it counts)
            return
        self.ended = True
        self.log._write_decision({"t": self.log.clock(), "type": "outcome", "id": self.id, "name": self.name, "ok": bool(ok),
                                  "reason": reason, "secs": round(self.log.clock() - self.t0, 1), **info})


class SkillLog:
    def __init__(self, folder: str | Path, clock=time.time):
        self.clock = clock
        stamp = time.strftime("%Y-%m-%d_%H%M%S", time.localtime(clock()))
        self._dir = Path(folder) / stamp
        n = 1
        while self._dir.exists():                 # two sessions in the same second
            self._dir = Path(folder) / f"{stamp}_{n}"
            n += 1
        self._dir.mkdir(parents=True)
        self._f = open(self._dir / "skills.jsonl", "a")
        self._n = 0

    @property
    def session_dir(self) -> Path:
        return self._dir

    def _write(self, rec: dict) -> None:
        self._f.write(json.dumps(rec, default=str) + "\n")
        self._f.flush()

    def _write_decision(self, rec: dict) -> None:
        try:
            with open(self._dir / "decisions.jsonl", "a") as f:
                f.write(json.dumps(rec, default=str) + "\n")
        except OSError:                            # a log is never worth a run (the disk is nearly full)
            pass

    def decide(self, name: str, options: list, choice: int | None, state: WorldState, why: str = "", by: str = "rule",
               margin: float | None = None) -> Decision:
        """`choice` is the option's place in `options` (None: none of them would do)."""
        self._n += 1
        d = Decision(self, f"{self._dir.name}#{self._n}", name)
        self._write_decision({"t": d.t0, "type": "decision", "id": d.id, "name": name, "options": list(options), "choice": choice,
                              "by": by, "why": why, "margin": margin, "state": state.snapshot()})
        return d

    def note(self, kind: str, **fields) -> None:
        self._write({"t": self.clock(), "type": kind, **fields})

    def run_logged(self, skill: Skill, state: WorldState, decided_by: str, **args) -> Result:
        t0 = self.clock()
        before = state.snapshot()
        why_not = skill.preconditions(state, **args)
        if why_not is not None:
            result = Result("failed", f"precondition: {why_not}")
        else:
            try:
                result = skill.run(state, **args)
            except Exception:  # noqa: BLE001 - the harness must survive a broken skill
                result = Result("failed", "exception", {"traceback": traceback.format_exc()})
        if not result.ok:
            state.record_failure(skill.name, str(args.get("label") or skill.name), result.reason)
        self._write({"t": t0, "type": "skill", "skill": skill.name, "args": args,
                     "decided_by": decided_by, "state_before": before,
                     "state_after": state.snapshot(), "status": result.status,
                     "reason": result.reason, "data": result.data,
                     "duration_s": round(self.clock() - t0, 3)})
        return result

    def close(self) -> None:
        self._f.close()
