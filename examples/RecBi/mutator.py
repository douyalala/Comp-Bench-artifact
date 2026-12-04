"""Mutation engine for RecBi on comp-bench.

Delegates to the ETEM C++ mutation tool binaries using the
verified two-phase calling convention (``-sel`` then ``-mul``).

Tool directory layout expected::

    exefile/
        mutator-pos          # position initializer
        pos_rank.txt         # written by mutator-pos
        pos_sel.txt          # written by -sel tools
        addQualifier-sel     # phase-1: find mutable positions
        addQualifier-mul     # phase-2: apply mutation at chosen position
        repBinaryOp-sel
        repBinaryOp-mul
        ...

Two-phase calling convention (actions 0-133, with params)::

    ./{tool}-sel ./main.c -- "param1" "param2" ./exefile/pos_sel.txt
    ./{tool}-mul ./main.c -- "param1" "param2" {position}

For actions >= 134 (no params)::

    ./{tool}-sel ./main.c -- ./exefile/pos_sel.txt

Special case — addGoto (action 134): needs two position args::

    ./{tool}-mul ./main.c -- {pos1} {pos2}
"""

from __future__ import annotations

import os
import random
import subprocess
import tempfile
from pathlib import Path


def load_actions(action_file: str | Path) -> list[str]:
    """Load mutation action definitions from a text file.

    Each line has the format ``toolname;param1[,param2]``.
    Returns a list of action strings.
    """
    actions: list[str] = []
    with open(action_file, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#"):
                actions.append(line)
    return actions


def _parse_action(action_str: str) -> tuple[str, str]:
    """Parse an action string into (tool_name, params_str).

    Action format: ``toolname;param1,param2``
    Returns the tool name and the raw params portion (after the first ';').
    """
    parts = action_str.strip().split(";", 1)
    tool_name = parts[0]
    params_raw = parts[1] if len(parts) > 1 else ""
    return tool_name, params_raw


def _build_params_str(params_raw: str) -> str:
    """Convert comma-separated params to individually-quoted space-separated string.

    Examples:
        ``"+,-"``  → ``'"+" "-"'``
        ``""``     → ``" "`` (single space, replacing empty params)
    """
    param_list = params_raw.split(",")
    quoted = [f'"{p}"' for p in param_list]
    result = " ".join(quoted)
    # Empty params (just '""') are replaced with a single space
    if result == '""':
        result = " "
    return result


class ExternalMutator:
    """Delegates to the ETEM C++ mutation tools (two-phase).

    Lifecycle within a search loop:
      1. ``init_positions(source_file)`` — run ``mutator-pos`` to discover
         all mutable positions in the source.
      2. ``init_available_actions(source_file, actions)`` — for each action,
         run ``{tool}-sel`` to find which positions it can mutate.
      3. ``mutate(source_file, action_no, actions)`` — pick a random valid
         position and run ``{tool}-mul`` to produce ``mainvar.c``.
    """

    def __init__(self, mutator_dir: str | Path):
        self.mutator_dir = Path(mutator_dir)
        if not self.mutator_dir.is_dir():
            raise FileNotFoundError(f"Mutator directory not found: {self.mutator_dir}")

        # Will be populated by init_positions()
        self.pos_list: list[str] = []          # all available positions
        self.pos_dict: dict[str, int] = {}     # pos → index
        # Will be populated by init_available_actions()
        self.pos_ind_available: list[set[int]] = []  # per-action: set of pos indices
        self.mutator_available_in_class: list[set[int]] = []  # per-class: set of action indices

        self._work_dir: str | None = None

    def setup_workdir(self, work_dir: str) -> None:
        """Set the working directory and set up per-instance tool layout.

        Creates an ``exefile/`` directory inside *work_dir* with symlinks
        to each binary tool, but its own ``pos_rank.txt``/``pos_sel.txt``
        to avoid race conditions between parallel instances.

        Also symlinks ``testFile/`` alongside ``exefile/`` so that mutation
        operators like ``addIf``/``addLoop`` can access corpus files.
        """
        self._work_dir = work_dir
        os.makedirs(work_dir, exist_ok=True)

        exe_dir = os.path.join(work_dir, "exefile")
        if not os.path.exists(exe_dir):
            os.makedirs(exe_dir, exist_ok=True)
            # Symlink each binary tool individually (skip pos_rank.txt/pos_sel.txt)
            src_dir = str(self.mutator_dir.resolve())
            for entry in os.listdir(src_dir):
                if entry in ("pos_rank.txt", "pos_sel.txt"):
                    continue
                src_path = os.path.join(src_dir, entry)
                dst_path = os.path.join(exe_dir, entry)
                if not os.path.exists(dst_path):
                    os.symlink(src_path, dst_path)

        # Symlink testFile alongside exefile (needed by addIf, addLoop, etc.)
        mutator_parent = self.mutator_dir.resolve().parent
        test_file_dir = mutator_parent / "testFile"
        if test_file_dir.is_dir():
            test_link = os.path.join(work_dir, "testFile")
            if not os.path.exists(test_link):
                os.symlink(str(test_file_dir), test_link)

    @property
    def work_dir(self) -> str:
        if self._work_dir is None:
            raise RuntimeError("Call setup_workdir() before using the mutator")
        return self._work_dir

    # ── Phase 0: Position initialization ─────────────────────────────────────

    def init_positions(self, source_file: str) -> list[str]:
        """Run ``mutator-pos`` to discover all mutable AST positions.

        Populates ``self.pos_list`` and ``self.pos_dict``.
        The *source_file* must already be copied to ``./main.c`` inside
        the work directory.
        """
        rank_file = os.path.join(self.work_dir, "exefile", "pos_rank.txt")
        cmd = f"./exefile/mutator-pos ./main.c -- ./exefile/pos_rank.txt init"
        try:
            subprocess.run(
                cmd, shell=True, cwd=self.work_dir,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=60,
            )
        except subprocess.TimeoutExpired:
            pass

        self.pos_list = []
        self.pos_dict = {}
        if os.path.exists(rank_file):
            with open(rank_file, encoding="utf-8", errors="replace") as f:
                for line in f:
                    pos = line.split(":")[0].strip()
                    if pos:
                        idx = len(self.pos_list)
                        self.pos_dict[pos] = idx
                        self.pos_list.append(pos)

        return self.pos_list

    # ── Phase 1: Discover available actions ──────────────────────────────────

    def init_available_actions(
        self,
        actions: list[str],
        n_classes: int = 11,
    ) -> tuple[list[set[int]], list[set[int]]]:
        """For each action, run ``{tool}-sel`` to find mutable positions.

        Returns:
            (mutator_available_in_class, pos_ind_available)
        """
        self.mutator_available_in_class = [set() for _ in range(n_classes)]
        self.pos_ind_available = []

        pos_sel_file = os.path.join(self.work_dir, "exefile", "pos_sel.txt")

        for i, action_str in enumerate(actions):
            tool_name, params_raw = _parse_action(action_str)
            params_str = _build_params_str(params_raw)

            # Build -sel command
            if i < 134:
                # Actions 0-133: pass params before pos_sel.txt
                cmd = (
                    f"./exefile/{tool_name}-sel ./main.c -- "
                    f"{params_str} ./exefile/pos_sel.txt"
                )
            else:
                # Actions >= 134: no params, just pos_sel.txt
                cmd = (
                    f"./exefile/{tool_name}-sel ./main.c -- "
                    f"./exefile/pos_sel.txt"
                )

            try:
                subprocess.run(
                    cmd, shell=True, cwd=self.work_dir,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    timeout=30,
                )
            except subprocess.TimeoutExpired:
                pass  # Tool hung; treat as no positions available

            # Read discovered positions
            positions: set[int] = set()
            if os.path.exists(pos_sel_file):
                with open(pos_sel_file, encoding="utf-8", errors="replace") as f:
                    for line in f:
                        pos = line.strip()
                        if pos in self.pos_dict:
                            positions.add(self.pos_dict[pos])

            self.pos_ind_available.append(positions)

            # Track which actions are available per class
            if positions:
                from .utils import find_class_no
                class_no = find_class_no(i)
                if 0 <= class_no < n_classes:
                    self.mutator_available_in_class[class_no].add(i)

        return self.mutator_available_in_class, self.pos_ind_available

    # ── Phase 2: Apply mutation ──────────────────────────────────────────────

    def mutate(self, action_no: int, actions: list[str]) -> bool:
        """Apply mutation for *action_no* at a random valid position.

        Operates on ``./main.c`` in the work directory.
        Produces ``./mainvar.c`` if the mutation succeeds and changes the code.

        Returns True if ``mainvar.c`` was produced and differs from ``main.c``.
        """
        if action_no >= len(actions):
            return False

        available_pos = self.pos_ind_available[action_no]
        if not available_pos:
            return False

        action_str = actions[action_no]
        tool_name, params_raw = _parse_action(action_str)
        params_str = _build_params_str(params_raw)

        # Pick a random position
        pos_idx = random.choice(list(available_pos))
        mutate_pos = self.pos_list[pos_idx]

        # Build -mul command
        if action_no < 134:
            cmd = (
                f"./exefile/{tool_name}-mul ./main.c -- "
                f"{params_str} {mutate_pos}"
            )
        else:
            cmd = f"./exefile/{tool_name}-mul ./main.c -- {mutate_pos}"

        # Special case: addGoto (action 134) needs two position args
        if action_no == 134:
            pos_idx_2 = random.choice(list(available_pos))
            mutate_pos_2 = self.pos_list[pos_idx_2]
            cmd += f" {mutate_pos_2}"

        # Remove old mainvar.c
        mainvar_path = os.path.join(self.work_dir, "mainvar.c")
        if os.path.exists(mainvar_path):
            os.remove(mainvar_path)

        try:
            subprocess.run(
                f"timeout 10 {cmd}", shell=True, cwd=self.work_dir,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=30,
            )
        except subprocess.TimeoutExpired:
            pass

        # Check if mainvar.c was produced and differs from main.c
        if not os.path.exists(mainvar_path):
            return False

        main_path = os.path.join(self.work_dir, "main.c")
        return _files_differ(main_path, mainvar_path)

    def get_available_classes(self) -> list[int]:
        """Return list of class indices that have at least one available action."""
        return [
            i for i, s in enumerate(self.mutator_available_in_class)
            if len(s) > 0
        ]

    def get_available_actions_for_class(self, class_no: int) -> list[int]:
        """Return list of action indices available for a given class."""
        return list(self.mutator_available_in_class[class_no])


def _files_differ(file_a: str, file_b: str) -> bool:
    """Check if two files have different content."""
    try:
        with open(file_a, encoding="utf-8", errors="replace") as fa:
            content_a = fa.read()
        with open(file_b, encoding="utf-8", errors="replace") as fb:
            content_b = fb.read()
        return content_a != content_b
    except OSError:
        return False


def create_mutator(mutator_dir: str | Path | None = None) -> ExternalMutator:
    """Create an ExternalMutator from the given tool directory.

    Checks that the directory contains ``-sel``/``-mul`` style tools.
    """
    if mutator_dir is None:
        raise ValueError(
            "mutator_dir is required. Point it to the examples/mutator/exefile "
            "directory containing the -sel/-mul binary tools."
        )
    mutator_dir = Path(mutator_dir)
    if not mutator_dir.is_dir():
        raise FileNotFoundError(f"Mutator directory not found: {mutator_dir}")

    # Verify at least one -sel/-mul pair exists
    expected_tools = ["repBinaryOp-sel", "repBinaryOp-mul", "mutator-pos"]
    missing = [t for t in expected_tools if not (mutator_dir / t).exists()]
    if missing:
        raise FileNotFoundError(
            f"Missing required tools in {mutator_dir}: {missing}"
        )

    print(f"[mutator] Using external mutation tools from {mutator_dir}")
    return ExternalMutator(mutator_dir)
