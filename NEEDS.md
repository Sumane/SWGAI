# Needs (open capabilities, in priority order)

- **dense-city navigation (NPC bumps vs walls; night visibility)** — 22 Nov, note s13 /
  v10 street trap: the D* street cell at the Coronet facade (z ~ -4483) says open but a
  wall is inside the cell, and a wandering NPC on the same terrace adds bumps. Contact
  currently marks such cells BLOCKED permanently (a wandering NPC can brick a street).
  Needed: distinguish "NPC bumped me" from "wall" (SUSPECT cells that fade / get
  re-tried, or a 2-3 m side-step and continue), and night-time visibility of the
  difference. 22 Nov v11 escaped the same box (persisted blocked cells + faster
  unsticks) but only after grinding; the general fix is still open.
