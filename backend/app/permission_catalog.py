"""Canonical permission keys and built-in role templates.

This is the single source of truth for permission keys used in code. Keys referenced by
``require_permission`` must exist here, so a typo fails loudly instead of silently
denying (or, worse, being "fixed" by granting something broader).

The role templates are **starter defaults**, not final product policy. The project owner
may change them. Changing a template does not alter roles already copied into
companies (ADR-0004: re-sync is an explicit, audited admin action).
"""

from __future__ import annotations

from dataclasses import dataclass

from app.models import PermissionScope


@dataclass(frozen=True)
class PermissionDef:
    key: str
    scope: PermissionScope
    description: str


@dataclass(frozen=True)
class RoleTemplateDef:
    key: str
    name: str
    description: str
    permissions: frozenset[str]


C, P = PermissionScope.COMPANY, PermissionScope.PLATFORM

PERMISSIONS: tuple[PermissionDef, ...] = (
    # Company administration
    PermissionDef("company.settings.manage", C, "Edit company profile and settings"),
    PermissionDef("company.members.view", C, "View company staff and memberships"),
    PermissionDef("company.members.manage", C, "Invite, suspend, and remove company members"),
    PermissionDef("company.roles.assign", C, "Assign and remove company roles"),
    PermissionDef("audit.view", C, "View the company audit trail"),
    # Dispatch (Milestone 2)
    PermissionDef("jobs.view", C, "View jobs assigned to you"),
    PermissionDef("jobs.view_all", C, "View all company jobs (dispatch board)"),
    PermissionDef("jobs.create", C, "Create service calls and jobs"),
    PermissionDef("jobs.dispatch", C, "Assign drivers and trucks to jobs"),
    PermissionDef("jobs.update_status", C, "Update job status"),
    PermissionDef("jobs.edit", C, "Correct job details and vehicle (recorded in job history)"),
    PermissionDef(
        "jobs.measurements.correct", C, "Correct recorded odometer readings (supervisor)"
    ),
    PermissionDef("customers.view", C, "View customers and their contacts"),
    PermissionDef("customers.manage", C, "Add and edit customers and their contacts"),
    # Fleet (docs/DISPATCH.md §2)
    PermissionDef("fleet.view", C, "View trucks and driver profiles"),
    PermissionDef("fleet.manage", C, "Add and edit trucks and driver profiles"),
    # Impound lot (Milestone 5)
    PermissionDef("impound.view", C, "View impounded vehicles, their history and parties"),
    PermissionDef(
        "impound.manage", C, "Take vehicles into impound, move them, place holds, record parties"
    ),
    PermissionDef("impound.release", C, "Lift holds and release impounded vehicles"),
    # Notices and letters (Milestone 6 groundwork): records only, no wording or deadlines
    PermissionDef("notices.view", C, "View notices and letters recorded on jobs"),
    PermissionDef(
        "notices.manage", C, "Record notices and letters to parties and what happened to them"
    ),
    # Payments and receivables (Milestone 7): records only, no money movement
    PermissionDef("payments.view", C, "View payments and balances on invoices"),
    PermissionDef("payments.record", C, "Record payments received against invoices"),
    PermissionDef("payments.adjust", C, "Record refunds and void payment entries"),
    PermissionDef("receivables.view", C, "View unpaid balances and aging"),
    # Pricing (docs/PRICING_ENGINE.md §11)
    PermissionDef("pricing.schedule.view", C, "View rate schedules"),
    PermissionDef("pricing.schedule.edit_draft", C, "Edit draft rate schedules"),
    PermissionDef("pricing.schedule.publish", C, "Publish rate schedule versions"),
    PermissionDef("pricing.quote.create", C, "Create estimates and quotes"),
    PermissionDef("pricing.quote.adjust", C, "Apply price adjustments with a reason"),
    PermissionDef(
        "pricing.quote.adjust_above_threshold", C, "Approve adjustments above the threshold"
    ),
    PermissionDef(
        "pricing.price_change.approve", C, "Approve price changes and discounts with a personal PIN"
    ),
    PermissionDef("pricing.invoice.issue", C, "Issue invoices"),
    PermissionDef("pricing.invoice.credit", C, "Issue credit notes"),
    PermissionDef("pricing.reprice_with_new_version", C, "Re-price under a newer schedule"),
    # Platform (never grantable to company roles; enforced by the database)
    PermissionDef("platform.tenants.manage", P, "Create, suspend, and offboard companies"),
    PermissionDef("platform.support_access", P, "Time-bound, audited support access"),
    PermissionDef("platform.rate_ceilings.manage", P, "Maintain regulatory rate ceilings"),
    PermissionDef("platform.pricing_templates.manage", P, "Maintain pricing templates"),
)

COMPANY_PERMISSION_KEYS = frozenset(p.key for p in PERMISSIONS if p.scope is C)
PLATFORM_PERMISSION_KEYS = frozenset(p.key for p in PERMISSIONS if p.scope is P)

ROLE_TEMPLATES: tuple[RoleTemplateDef, ...] = (
    RoleTemplateDef(
        "owner", "Owner", "Full control of the company account", COMPANY_PERMISSION_KEYS
    ),
    RoleTemplateDef(
        "dispatcher",
        "Dispatcher",
        "Takes calls, prices jobs, and dispatches drivers",
        frozenset({
            "company.members.view", "jobs.view", "jobs.view_all", "jobs.create",
            "jobs.dispatch", "jobs.update_status", "jobs.edit", "customers.view",
            "customers.manage", "fleet.view", "pricing.schedule.view", "pricing.quote.create",
            "impound.view", "impound.manage", "payments.view", "notices.view",
            "notices.manage",
        }),
    ),
    # Owner decision 2026-12-20: impound release isn't owner-only. Managers can release, and
    # an owner or manager can give a worker the extra "Impound release" role.
    RoleTemplateDef(
        "manager",
        "Manager",
        "Runs the yard: everything dispatch does, releases impounded vehicles, and gives "
        "staff roles up to their own access",
        frozenset({
            "company.members.view", "company.roles.assign", "jobs.view", "jobs.view_all",
            "jobs.create", "jobs.dispatch", "jobs.update_status", "jobs.edit", "customers.view",
            "customers.manage", "fleet.view", "pricing.schedule.view", "pricing.quote.create",
            "impound.view", "impound.manage", "impound.release", "payments.view",
            "notices.view", "notices.manage",
        }),
    ),
    RoleTemplateDef(
        "impound_release",
        "Impound release",
        "Extra role: may release impounded vehicles (an owner or manager gives it)",
        frozenset({"impound.view", "impound.release"}),
    ),
    RoleTemplateDef(
        "driver",
        "Driver",
        "Works assigned jobs",
        frozenset({"jobs.view", "jobs.update_status"}),
    ),
    RoleTemplateDef(
        "billing",
        "Billing",
        "Invoices, credits, and adjustments",
        frozenset({
            # jobs.view_all (read only): billing has to open a finished call to issue its
            # invoice or record a payment; without it they only reached a driver screen.
            "jobs.view", "jobs.view_all", "customers.view", "pricing.schedule.view",
            "pricing.quote.adjust",
            "pricing.invoice.issue", "pricing.invoice.credit", "audit.view", "impound.view",
            "payments.view", "payments.record", "receivables.view", "notices.view",
        }),
    ),
)


def _validate_catalog() -> None:
    keys = [p.key for p in PERMISSIONS]
    if len(keys) != len(set(keys)):
        raise RuntimeError("Duplicate permission keys in catalog.")
    for p in PERMISSIONS:
        prefix_is_platform = p.key.startswith("platform.")
        if prefix_is_platform != (p.scope is P):
            raise RuntimeError(f"Permission {p.key} scope does not match its prefix.")
    template_keys = [t.key for t in ROLE_TEMPLATES]
    if len(template_keys) != len(set(template_keys)):
        raise RuntimeError("Duplicate role template keys.")
    for t in ROLE_TEMPLATES:
        bad = t.permissions - COMPANY_PERMISSION_KEYS
        if bad:
            raise RuntimeError(f"Template {t.key} references non-company permissions {bad}.")


_validate_catalog()
