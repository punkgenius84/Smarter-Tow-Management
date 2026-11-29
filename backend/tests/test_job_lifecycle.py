"""Pure, table-driven tests for the job state machine (docs/DISPATCH.md §3).

The expected transitions below are written out by hand from the design doc, independently
of ``app.job_lifecycle``, and every (status, target) pair of every service profile is
checked against them.
"""

import itertools

import pytest

from app.job_lifecycle import (
    TransitionError,
    TransitionFacts,
    TransitionKind,
    check_transition,
    profile_statuses,
)
from app.job_models import JobStatus, ServiceType

ALL = [s.value for s in JobStatus]
TERMINAL = {"completed", "cancelled", "unable_to_service"}
EVERYTHING = TransitionFacts(
    has_priced_estimate=True,
    dispatch_without_quote_allowed=True,
    assignment_ready=True,
    actor_is_assignee=True,
)

# --- the spec, by hand -------------------------------------------------------------------
COMMON = {
    ("new", "quoted"),
    ("new", "dispatched"),
    ("quoted", "dispatched"),
    ("dispatched", "new"),
    ("dispatched", "quoted"),
    ("accepted", "new"),
    ("accepted", "quoted"),
    ("dispatched", "accepted"),
    ("accepted", "en_route"),
    ("en_route", "on_scene"),
}
TOWING = COMMON | {
    ("on_scene", "loaded"),
    ("loaded", "en_route_to_dest"),
    ("en_route_to_dest", "at_dest"),
    ("at_dest", "completed"),
    ("on_scene", "unable_to_service"),
    ("loaded", "unable_to_service"),
    ("en_route_to_dest", "unable_to_service"),
}
ROADSIDE = COMMON | {("on_scene", "completed"), ("on_scene", "unable_to_service")}
TOWING_TYPES = ["tow", "transport", "accident_recovery"]
ROADSIDE_TYPES = ["jump_start", "lockout", "tire_change", "fuel_delivery", "winch_out"]


def spec_allows(service: str, current: str, target: str) -> bool:
    if current in TERMINAL or current == target or current == "on_hold":
        return False
    if target in ("on_hold", "cancelled"):
        return True
    table = TOWING if service in TOWING_TYPES else ROADSIDE
    return (current, target) in table


def go(
    service="tow",
    status="new",
    to="quoted",
    *,
    held=None,
    reason="because",
    dispatch=True,
    update=True,
    facts=EVERYTHING,
):
    return check_transition(
        service_type=service,
        status=status,
        held_from_status=held,
        to_status=to,
        reason=reason,
        can_dispatch=dispatch,
        can_update_status=update,
        facts=facts,
    )


def test_every_service_type_is_in_exactly_one_profile() -> None:
    assert set(TOWING_TYPES) | set(ROADSIDE_TYPES) == {s.value for s in ServiceType}
    assert not set(TOWING_TYPES) & set(ROADSIDE_TYPES)


@pytest.mark.parametrize("service", TOWING_TYPES + ROADSIDE_TYPES)
def test_exhaustive_transition_table(service: str) -> None:
    statuses = sorted(s.value for s in profile_statuses(service) if s != JobStatus.ON_HOLD)
    mismatches = []
    for current, target in itertools.product(statuses, ALL):
        try:
            go(service, current, target)
            allowed = True
        except TransitionError:
            allowed = False
        if allowed != spec_allows(service, current, target):
            mismatches.append((current, target, allowed))
    assert mismatches == []


def test_profiles() -> None:
    assert {"loaded", "en_route_to_dest", "at_dest"} <= {s.value for s in profile_statuses("tow")}
    assert not {"loaded", "en_route_to_dest", "at_dest"} & {
        s.value for s in profile_statuses("lockout")
    }


# --- hold / resume -----------------------------------------------------------------------


@pytest.mark.parametrize("status", sorted(set(ALL) - TERMINAL - {"on_hold"}))
def test_hold_remembers_exactly_what_it_paused(status: str) -> None:
    t = go("tow", status, "on_hold", reason=None)
    assert (t.name, t.held_from_status, t.kind) == ("hold", status, TransitionKind.OFFICE)
    back = go("tow", "on_hold", status, held=status, reason=None)
    assert (back.name, back.to_status, back.held_from_status) == ("resume", status, None)


@pytest.mark.parametrize("target", sorted(set(ALL) - {"cancelled", "on_hold"}))
def test_resume_only_to_the_held_status(target: str) -> None:
    if target == "en_route":
        return  # that's the valid resume for this case
    with pytest.raises(TransitionError) as exc:
        go("tow", "on_hold", target, held="en_route")
    assert exc.value.code == "resume_mismatch"


def test_hold_on_hold_rejected_and_cancel_from_hold_allowed() -> None:
    with pytest.raises(TransitionError) as exc:
        go("tow", "on_hold", "on_hold", held="accepted")
    assert exc.value.code == "no_change"
    assert go("tow", "on_hold", "cancelled", held="accepted").held_from_status is None


def test_hold_resume_hold_again_keeps_original() -> None:
    first = go("tow", "loaded", "on_hold")
    resumed = go("tow", "on_hold", "loaded", held=first.held_from_status)
    again = go("tow", resumed.to_status, "on_hold")
    assert again.held_from_status == "loaded"


# --- terminal states ---------------------------------------------------------------------


@pytest.mark.parametrize("status, target", itertools.product(sorted(TERMINAL), ALL))
def test_terminal_states_never_move(status: str, target: str) -> None:
    with pytest.raises(TransitionError) as exc:
        go("tow", status, target)
    assert exc.value.code == "job_closed"


# --- guards fail closed ------------------------------------------------------------------


@pytest.mark.parametrize(
    "status, target, missing, code",
    [
        ("new", "quoted", "has_priced_estimate", "quote_required"),
        ("new", "dispatched", "dispatch_without_quote_allowed", "quote_required"),
        ("new", "dispatched", "assignment_ready", "assignment_required"),
        ("quoted", "dispatched", "assignment_ready", "assignment_required"),
        ("quoted", "dispatched", "has_priced_estimate", "quote_required"),  # stale quote
        ("accepted", "quoted", "has_priced_estimate", "quote_required"),
    ],
)
def test_each_guard_blocks_without_its_fact(status, target, missing, code) -> None:
    facts = TransitionFacts(**{**EVERYTHING.__dict__, missing: False})
    with pytest.raises(TransitionError) as exc:
        go("tow", status, target, facts=facts)
    assert exc.value.code == code


def test_default_facts_fail_closed() -> None:
    for status, target in [("new", "quoted"), ("new", "dispatched"), ("quoted", "dispatched")]:
        with pytest.raises(TransitionError):
            go("tow", status, target, facts=TransitionFacts())
    # Hold / resume / cancel need no external facts.
    go("tow", "new", "on_hold", facts=TransitionFacts())
    go("tow", "new", "cancelled", facts=TransitionFacts())


# --- who may do it -----------------------------------------------------------------------


def test_office_transitions_need_dispatch_permission() -> None:
    for status, target in [
        ("new", "quoted"),
        ("new", "on_hold"),
        ("new", "cancelled"),
        ("accepted", "new"),  # dispatched → new by the assignee is a decline (tested below)
    ]:
        with pytest.raises(TransitionError) as exc:
            go("tow", status, target, dispatch=False)
        assert exc.value.code == "forbidden"
    with pytest.raises(TransitionError) as exc:
        go("tow", "on_hold", "accepted", held="accepted", dispatch=False)
    assert exc.value.code == "forbidden"


def test_assigned_driver_moves_their_own_job_without_a_reason() -> None:
    t = go("tow", "dispatched", "accepted", dispatch=False, reason=None)
    assert (t.kind, t.on_behalf_of_driver) == (TransitionKind.FIELD, False)


def test_unassigned_driver_cannot_move_a_job() -> None:
    not_assigned = TransitionFacts(**{**EVERYTHING.__dict__, "actor_is_assignee": False})
    with pytest.raises(TransitionError) as exc:
        go("tow", "dispatched", "accepted", dispatch=False, facts=not_assigned)
    assert exc.value.code == "not_assignee"


def test_dispatcher_on_behalf_of_driver_needs_a_reason() -> None:
    not_assigned = TransitionFacts(**{**EVERYTHING.__dict__, "actor_is_assignee": False})
    with pytest.raises(TransitionError) as exc:
        go("tow", "en_route", "on_scene", update=False, facts=not_assigned, reason="  ")
    assert exc.value.code == "reason_required"
    t = go(
        "tow", "en_route", "on_scene", update=False, facts=not_assigned, reason="Driver radioed in"
    )
    assert t.on_behalf_of_driver is True


def test_assignee_without_update_permission_cannot_move_job() -> None:
    # Being the assignee isn't enough without jobs.update_status (e.g. a revoked role).
    with pytest.raises(TransitionError) as exc:
        go("tow", "dispatched", "accepted", dispatch=False, update=False)
    assert exc.value.code == "not_assignee"


# --- reasons -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "status, target",
    [
        ("new", "cancelled"),
        ("en_route", "cancelled"),
        ("on_scene", "unable_to_service"),
        ("dispatched", "new"),
        ("accepted", "quoted"),
    ],
)
@pytest.mark.parametrize("reason", [None, "", "   "])
def test_reason_required(status, target, reason) -> None:
    with pytest.raises(TransitionError) as exc:
        go("tow", status, target, reason=reason)
    assert exc.value.code == "reason_required"


def test_unable_to_service_only_from_scene_or_loaded_or_to_destination() -> None:
    for status in ("new", "dispatched", "en_route", "at_dest"):
        with pytest.raises(TransitionError) as exc:
            go("tow", status, "unable_to_service")
        assert exc.value.code == "invalid_transition"


def test_bad_inputs() -> None:
    for kwargs in ({"to": "teleported"}, {"status": "lost"}, {"service": "airlift"}):
        with pytest.raises(TransitionError) as exc:
            go(**kwargs)
        assert exc.value.code == "invalid_status"


@pytest.mark.parametrize("reason", [None, "Driver said yes on the radio"])
@pytest.mark.parametrize("update", [True, False])
def test_dispatcher_cannot_accept_on_behalf_of_driver(reason, update) -> None:
    """DD1: drivers always accept explicitly; no on-behalf acceptance, even with a reason."""
    not_assigned = TransitionFacts(**{**EVERYTHING.__dict__, "actor_is_assignee": False})
    with pytest.raises(TransitionError) as exc:
        go("tow", "dispatched", "accepted", update=update, facts=not_assigned, reason=reason)
    assert exc.value.code == "driver_must_accept"


def test_assigned_driver_accepts_explicitly() -> None:
    t = go("lockout", "dispatched", "accepted", dispatch=False, reason=None)
    assert (t.name, t.kind, t.on_behalf_of_driver) == ("accept", TransitionKind.FIELD, False)


def test_assigned_driver_can_decline_before_accepting() -> None:
    t = go("tow", "dispatched", "new", dispatch=False, reason="Truck's too far away")
    assert (t.name, t.kind) == ("decline", TransitionKind.FIELD)


@pytest.mark.parametrize("reason", [None, "  "])
def test_decline_needs_reason(reason) -> None:
    with pytest.raises(TransitionError) as exc:
        go("tow", "dispatched", "new", dispatch=False, reason=reason)
    assert exc.value.code == "reason_required"


def test_decline_only_by_the_assignee_and_only_before_accepting() -> None:
    not_assigned = TransitionFacts(**{**EVERYTHING.__dict__, "actor_is_assignee": False})
    with pytest.raises(TransitionError) as exc:
        go("tow", "dispatched", "new", dispatch=False, facts=not_assigned)
    assert exc.value.code == "forbidden"
    with pytest.raises(TransitionError) as exc:  # after accepting, only dispatch can return it
        go("tow", "accepted", "new", dispatch=False)
    assert exc.value.code == "forbidden"


def test_dispatcher_returning_a_job_is_an_office_action() -> None:
    assert go("tow", "dispatched", "new").name == "return_to_queue"
