"""Job status state machine (docs/DISPATCH.md §3). Pure: no database, no clock.

``check_transition`` decides whether one status change is allowed and returns what the
service must record. Facts that come from other parts of the system (an assignment ready
to dispatch, the actor being the current assignee, a priced estimate, the billing customer
account's dispatch-without-quote setting) are passed in as ``TransitionFacts``. They default to
False, so a guard whose facts aren't wired yet **fails closed**.

Two kinds of transition:

- **office** (quote, dispatch, return to queue, hold, resume, cancel): need ``jobs.dispatch``.
  The one exception: the assigned driver may **decline** a dispatched job they haven't
  accepted (back to new/quoted, with a reason).
Drivers always accept explicitly; there is no auto-accept (owner decision DD1, 2026-11-29).

- **field** (accept → en route → on scene → … → completed, unable to service): need
  ``jobs.update_status`` *and* being the current assignee; a dispatcher (``jobs.dispatch``)
  may act on the driver's behalf only with a reason, which is recorded, **except accepting
  the job**, which only the assigned driver can do (DD1).
"""

from __future__ import annotations

import enum
from dataclasses import dataclass

from app.job_models import TERMINAL_STATUSES, TOWING_SERVICES, JobStatus, ServiceType

S = JobStatus


class TransitionKind(enum.StrEnum):
    OFFICE = "office"
    FIELD = "field"


@dataclass(frozen=True)
class TransitionFacts:
    """Facts the state machine can't know itself. Unknown means False (fail closed)."""

    has_priced_estimate: bool = False
    # Resolved from the job's billing customer account (owner decision DD2, 2026-11-29):
    # off by default for every customer type, never implied by type, never company-wide.
    dispatch_without_quote_allowed: bool = False
    assignment_ready: bool = False  # active assignment, driver on duty, truck in service
    actor_is_assignee: bool = False


@dataclass(frozen=True)
class Transition:
    name: str
    kind: TransitionKind
    from_status: str
    to_status: str
    held_from_status: str | None  # value to store on the job after the change
    on_behalf_of_driver: bool = False


class TransitionError(ValueError):
    """The change isn't allowed. ``code`` is stable for API clients; message is for people."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


# Field progression per service profile (DISPATCH.md §3).
_COMMON_FIELD = (
    (S.DISPATCHED, S.ACCEPTED, "accept"),
    (S.ACCEPTED, S.EN_ROUTE, "start_en_route"),
    (S.EN_ROUTE, S.ON_SCENE, "arrive_on_scene"),
)
_TOWING_FIELD = (
    (S.ON_SCENE, S.LOADED, "load_vehicle"),
    (S.LOADED, S.EN_ROUTE_TO_DEST, "start_to_destination"),
    (S.EN_ROUTE_TO_DEST, S.AT_DEST, "arrive_at_destination"),
    (S.AT_DEST, S.COMPLETED, "complete"),
)
_ROADSIDE_FIELD = ((S.ON_SCENE, S.COMPLETED, "complete"),)
_UNABLE_FROM = frozenset({S.ON_SCENE, S.LOADED, S.EN_ROUTE_TO_DEST})
_RETURNABLE = frozenset({S.DISPATCHED, S.ACCEPTED})


def field_path(service_type: str) -> tuple[tuple[JobStatus, JobStatus, str], ...]:
    tail = _TOWING_FIELD if ServiceType(service_type) in TOWING_SERVICES else _ROADSIDE_FIELD
    return _COMMON_FIELD + tail


def profile_statuses(service_type: str) -> frozenset[JobStatus]:
    """Every status a job of this service type can be in."""
    reachable = {S.NEW, S.QUOTED, S.ON_HOLD, S.CANCELLED, S.UNABLE_TO_SERVICE}
    for a, b, _ in field_path(service_type):
        reachable |= {a, b}
    return frozenset(reachable)


def _require(condition: bool, code: str, message: str) -> None:
    if not condition:
        raise TransitionError(code, message)


def check_transition(
    *,
    service_type: str,
    status: str,
    held_from_status: str | None,
    to_status: str,
    reason: str | None,
    can_dispatch: bool,
    can_update_status: bool,
    facts: TransitionFacts = TransitionFacts(),
) -> Transition:
    """Validate one status change. Raises ``TransitionError``; never mutates anything."""
    try:
        current, target = S(status), S(to_status)
        ServiceType(service_type)
    except ValueError as exc:
        raise TransitionError("invalid_status", str(exc)) from exc
    has_reason = bool(reason and reason.strip())

    _require(current not in TERMINAL_STATUSES, "job_closed", "This job is closed.")
    _require(current != target, "no_change", f"The job is already {current.value}.")

    def office(name: str, held: str | None = None) -> Transition:
        _require(can_dispatch, "forbidden", "Only dispatch staff can do that.")
        return Transition(name, TransitionKind.OFFICE, current.value, target.value, held)

    # ---- hold / resume (exact resume; no nesting)
    if target == S.ON_HOLD:
        return office("hold", held=current.value)
    if current == S.ON_HOLD:
        if target == S.CANCELLED:
            _require(has_reason, "reason_required", "Cancelling a job needs a reason.")
            return office("cancel")
        _require(
            held_from_status is not None and target.value == held_from_status,
            "resume_mismatch",
            f"A job on hold can only resume to {held_from_status!r} or be cancelled.",
        )
        return office("resume")

    # ---- cancel (any non-terminal)
    if target == S.CANCELLED:
        _require(has_reason, "reason_required", "Cancelling a job needs a reason.")
        return office("cancel")

    # ---- office progression
    if (current, target) == (S.NEW, S.QUOTED):
        _require(facts.has_priced_estimate, "quote_required", "Price the job before quoting it.")
        return office("quote")
    if target == S.DISPATCHED and current in (S.NEW, S.QUOTED):
        if current == S.NEW:
            _require(
                facts.dispatch_without_quote_allowed,
                "quote_required",
                "This job needs a quote before it can be dispatched.",
            )
        _require(
            facts.assignment_ready,
            "assignment_required",
            "Assign an on-duty driver and an in-service truck before dispatching.",
        )
        if current == S.QUOTED:
            # The accepted quote must still exist and match the job (no stale quote).
            _require(
                facts.has_priced_estimate,
                "quote_required",
                "The job's accepted quote is missing or no longer matches the job; "
                "re-quote before dispatching.",
            )
        return office("dispatch")
    if current in _RETURNABLE and target in (S.NEW, S.QUOTED):
        _require(has_reason, "reason_required", "Returning a job to the queue needs a reason.")
        if target == S.QUOTED:
            _require(facts.has_priced_estimate, "quote_required", "This job has no quote.")
        if can_dispatch:
            return office("return_to_queue")
        # The assigned driver can decline a job they haven't accepted yet (DISPATCH.md §8).
        _require(
            current == S.DISPATCHED and can_update_status and facts.actor_is_assignee,
            "forbidden",
            "Only dispatch staff, or the assigned driver before accepting, can do that.",
        )
        return Transition("decline", TransitionKind.FIELD, current.value, target.value, None)

    # ---- field progression
    if target == S.UNABLE_TO_SERVICE:
        _require(
            current in _UNABLE_FROM,
            "invalid_transition",
            "Unable-to-service is only possible on scene, loaded, or en route to destination.",
        )
        _require(has_reason, "reason_required", "Unable to service needs a reason.")
        return _field(
            "unable_to_service", current, target, has_reason, can_dispatch, can_update_status, facts
        )
    for a, b, name in field_path(service_type):
        if (current, target) == (a, b):
            return _field(name, current, target, has_reason, can_dispatch, can_update_status, facts)

    raise TransitionError(
        "invalid_transition",
        f"A {service_type} job can't go from {current.value} to {target.value}.",
    )


def _field(
    name: str,
    current: JobStatus,
    target: JobStatus,
    has_reason: bool,
    can_dispatch: bool,
    can_update_status: bool,
    facts: TransitionFacts,
) -> Transition:
    if can_update_status and facts.actor_is_assignee:
        return Transition(name, TransitionKind.FIELD, current.value, target.value, None)
    _require(
        can_dispatch,
        "not_assignee",
        "Only the assigned driver can update this job.",
    )
    # DD1: only the assigned driver can accept a job; nobody accepts on their behalf.
    _require(
        name != "accept",
        "driver_must_accept",
        "Only the assigned driver can accept a job.",
    )
    _require(
        has_reason,
        "reason_required",
        "Updating a driver's job on their behalf needs a reason.",
    )
    return Transition(
        name, TransitionKind.FIELD, current.value, target.value, None, on_behalf_of_driver=True
    )
