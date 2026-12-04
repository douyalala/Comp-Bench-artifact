"""Search log writer for RecBi, modeled after the original RecBi Log class.

Records detailed per-mutation logs to a text file for debugging and analysis.
"""

from __future__ import annotations

from .utils import find_class_no


class SearchLog:
    """Log writer for the A2C search loop.

    Mirrors the original RecBi ``Log`` class from ``src.util.Log``.
    """

    def __init__(
        self,
        file_name: str,
        pos_list: list[int] | None = None,
        actions: list[str] | None = None,
    ) -> None:
        self.logfile = open(file_name, "w", encoding="utf-8")
        self.pos_list = pos_list or []
        self.actions = actions or []

    # ── generic ──────────────────────────────────────────────────────────────

    def record_line(self, line: str) -> None:
        self.logfile.write(f"{line}\n")
        self.logfile.flush()

    # ── mutation event ───────────────────────────────────────────────────────

    def record_new_mut(self, command_mutate: str) -> None:
        self.logfile.write("----------\n")
        self.logfile.write(f"mutation rule: {command_mutate}\n")
        self.logfile.flush()

    def record_mut_pos(self, mutate_pos: int | str, mut_cmd_line: str) -> None:
        self.logfile.write(f"mutate pos: {mutate_pos}\n")
        self.logfile.write(f"mutate cmd: {mut_cmd_line}\n")
        self.logfile.flush()

    def record_stat_before_mut(
        self,
        pos_ind_available: list[set],
        action_no: int,
        mutator_available_in_class: list[set],
    ) -> None:
        class_no = find_class_no(action_no)
        self.logfile.write(
            f"pos_left_this_mutator: [{len(pos_ind_available[action_no])}] "
            f"{[self.pos_list[ind] for ind in pos_ind_available[action_no]]}\n"
        )
        self.logfile.write(
            f"mutator_left_this_class: [{len(mutator_available_in_class[class_no])}] "
            f"{[self.actions[m] for m in mutator_available_in_class[class_no]]}\n"
        )
        self.logfile.write(
            f"pos_left_each_mutator: [{sum(len(s) for s in pos_ind_available)}] "
            f"{[(self.actions[i], [self.pos_list[ind] for ind in pset]) for i, pset in enumerate(pos_ind_available) if len(pset) > 0]}\n"
        )
        self.logfile.write(
            f"mutator_left_each_class: [{sum(len(s) for s in mutator_available_in_class)}] "
            f"{[[self.actions[m] for m in mset] for mset in mutator_available_in_class if len(mset) > 0]}\n"
        )
        self.logfile.flush()

    # ── timing ───────────────────────────────────────────────────────────────

    def record_time(self, event: str, elapsed: float) -> None:
        self.logfile.write(f"{event}-Time: {elapsed}\n")
        self.logfile.flush()

    # ── test result ──────────────────────────────────────────────────────────

    def record_false(self, why_false: str, elapsed: float) -> None:
        self.logfile.write("succeed? False\n")
        self.logfile.write(f"Why not: {why_false}\n")
        self.logfile.write(f"EndTime: {elapsed}\n")
        self.logfile.flush()

    def record_true(self, instant_reward: float, elapsed: float) -> None:
        self.logfile.write("succeed? True\n")
        self.logfile.write(f"instantReward: {instant_reward}\n")
        self.logfile.write(f"EndTime: {elapsed}\n")
        self.logfile.flush()

    # ── lifecycle ────────────────────────────────────────────────────────────

    def close(self) -> None:
        self.logfile.close()

    def __del__(self) -> None:
        try:
            self.logfile.close()
        except Exception:
            pass
