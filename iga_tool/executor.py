"""Applies a plan through a Writer and records each outcome.

`succeeded` is recorded only after the writer call returns. When an action
fails, the remaining actions for that employee are skipped (a mover whose old
group could not be removed is not given the new one), while other employees
continue so one bad record does not stall everyone else's offboarding. A
non-WriteError exception is unexpected: it is recorded and the run stops.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from .connectors.base import WriteError
from .connectors.saas_app import AccountWriter as Writer
from .models import ADD_GROUPS, CREATE_ACCOUNT, DISABLE_ACCOUNT, ENABLE_ACCOUNT, REMOVE_GROUPS, Action, Plan

SUCCEEDED, FAILED, SKIPPED = "succeeded", "failed", "skipped"


@dataclass(frozen=True)
class Outcome:
    action: Action
    result: str
    error: str | None = None


def _perform(w: Writer, a: Action) -> None:
    if a.kind == CREATE_ACCOUNT:
        w.create_account(a.employee_id, a.groups)
        return
    assert a.account_id is not None
    if a.kind == ENABLE_ACCOUNT:
        w.set_enabled(a.employee_id, a.account_id, True)
    elif a.kind == DISABLE_ACCOUNT:
        w.set_enabled(a.employee_id, a.account_id, False)
    elif a.kind == ADD_GROUPS:
        w.add_groups(a.employee_id, a.account_id, a.groups)
    elif a.kind == REMOVE_GROUPS:
        w.remove_groups(a.employee_id, a.account_id, a.groups)
    else:
        raise ValueError(f"unknown action kind {a.kind!r}")


def execute(plan: Plan, writer: Writer, record: Callable[[Outcome], None]) -> list[Outcome]:
    outcomes: list[Outcome] = []
    failed_employees: set[str] = set()
    aborted: str | None = None

    for action in plan.actions:
        if aborted:
            outcome = Outcome(action, SKIPPED, f"run aborted: {aborted}")
        elif action.employee_id in failed_employees:
            outcome = Outcome(action, SKIPPED, "an earlier action for this employee failed")
        else:
            try:
                _perform(writer, action)
                outcome = Outcome(action, SUCCEEDED)
            except WriteError as e:
                failed_employees.add(action.employee_id)
                outcome = Outcome(action, FAILED, str(e))
            except Exception as e:  # noqa: BLE001 - recorded, then the run stops
                aborted = f"{type(e).__name__}: {e}"
                outcome = Outcome(action, FAILED, aborted)
        record(outcome)
        outcomes.append(outcome)
    return outcomes
