"""Bounded problem lists.

Adapted from v1 agent_readiness/validation.py (project-authored, Apache-2.0).
"""

from __future__ import annotations

from typing import List, Optional, Union

MAX_PROBLEMS = 50


class AgentReadyError(ValueError):
    """A user-facing error carrying one or more one-line problems."""

    def __init__(self, problems: Union[str, List[str]], *, problem_count: Optional[int] = None):
        values = [problems] if isinstance(problems, str) else list(problems)
        self.problems = [value.replace("\r", "\\r").replace("\n", "\\n") for value in values[:MAX_PROBLEMS]]
        self.problem_count = len(values) if problem_count is None else problem_count
        super().__init__("\n".join(self.problems))


class Problems:
    def __init__(self) -> None:
        self.items: List[str] = []
        self.count = 0

    def add(self, message: str) -> None:
        self.count += 1
        if len(self.items) < MAX_PROBLEMS:
            self.items.append(message.replace("\r", "\\r").replace("\n", "\\n"))

    def __bool__(self) -> bool:
        return bool(self.count)

    def raise_if_any(self) -> None:
        if self.count:
            raise AgentReadyError(self.items, problem_count=self.count)
