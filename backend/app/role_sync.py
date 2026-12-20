"""Give existing companies' built-in roles the permissions added to their templates since.

Built-in roles are copied into a company when it is provisioned and are never changed
automatically afterwards (ADR-0004; agreed rule in docs/AI_MESSAGES.md: "any re-sync is an
explicit, audited admin action, never automatic"). When a release adds permissions to a role
template (for example ``impound.*`` in Milestone 5), companies created earlier don't get them
until an operator runs this by hand::

    DATABASE_URL=postgresql+psycopg://stm_app:...@host/db python -m app.role_sync
    DATABASE_URL=... python -m app.role_sync --apply

Without ``--apply`` it only prints what it would add (dry run) and writes nothing.

Safety:

- **Additions only.** It never removes a permission from any role, so a company that took a
  permission away on purpose keeps it away only until this runs: the plan lists every
  addition per company and role so the operator can see that before applying.
- **Built-in roles only.** Only roles copied from a template (``template_id`` set) with the
  template's own key are touched; custom roles are never changed.
- **Company scope only.** Templates hold company-scoped permissions only (enforced by the
  database), so this can't hand out platform authority.
- **Audited.** One ``company.roles_synced`` audit event per company changed, with the operator
  identity and every permission added.
- **One transaction.** All changes commit together or not at all.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.authz import provision_company_roles, sync_permission_catalog
from app.models import (
    AuditEvent,
    Company,
    Permission,
    Role,
    RoleTemplate,
    role_permissions,
    role_template_permissions,
)
from app.operator_identity import operator_identity


@dataclass(frozen=True)
class Addition:
    company_id: UUID
    company_slug: str
    role_key: str
    role_id: UUID
    permission_keys: tuple[str, ...]


def plan(db: Session) -> list[Addition]:
    """Every built-in company role that lacks permissions its template now has."""
    sync_permission_catalog(db)
    perm_key = {p.id: p.key for p in db.scalars(select(Permission))}
    template_perms: dict[UUID, set[UUID]] = {}
    rtp = role_template_permissions.c
    for template_id, permission_id in db.execute(select(rtp.role_template_id, rtp.permission_id)):
        template_perms.setdefault(template_id, set()).add(permission_id)
    template_key = dict(db.execute(select(RoleTemplate.id, RoleTemplate.key)).all())
    role_perms: dict[UUID, set[UUID]] = {}
    for role_id, permission_id in db.execute(
        select(role_permissions.c.role_id, role_permissions.c.permission_id)
    ):
        role_perms.setdefault(role_id, set()).add(permission_id)
    out: list[Addition] = []
    rows = db.execute(
        select(Role, Company.slug)
        .join(Company, Company.id == Role.company_id)
        .where(Role.template_id.is_not(None))
        .order_by(Company.slug, Role.key)
    ).all()
    for role, slug in rows:
        if template_key.get(role.template_id) != role.key:
            continue  # a renamed or custom role that only started from a template
        missing = template_perms.get(role.template_id, set()) - role_perms.get(role.id, set())
        if missing:
            out.append(
                Addition(
                    company_id=role.company_id,
                    company_slug=slug,
                    role_key=role.key,
                    role_id=role.id,
                    permission_keys=tuple(sorted(perm_key[p] for p in missing)),
                )
            )
    return out


def missing_roles(db: Session) -> list[tuple[UUID, str, str]]:
    """(company id, slug, template key) for each built-in role a company doesn't have yet.

    New templates (like ``manager`` and ``impound_release``, 2026-12-20) reach companies
    created earlier only through this, by hand.
    """
    sync_permission_catalog(db)
    have = set(db.execute(select(Role.company_id, Role.key)).all())
    keys = list(db.scalars(select(RoleTemplate.key).order_by(RoleTemplate.key)))
    out = []
    for company_id, slug in db.execute(select(Company.id, Company.slug).order_by(Company.slug)):
        out.extend((company_id, slug, k) for k in keys if (company_id, k) not in have)
    return out


def add_missing_roles(db: Session, missing: list[tuple[UUID, str, str]], operator: dict) -> None:
    """Copy the missing built-in roles in, with a ``company.roles_synced`` audit per company."""
    by_company: dict[UUID, list[str]] = {}
    for company_id, _, key in missing:
        by_company.setdefault(company_id, []).append(key)
    for company_id, keys in by_company.items():
        provision_company_roles(db, company_id=company_id, actor_user_id=None)
        db.add(
            AuditEvent(
                company_id=company_id,
                actor_user_id=None,
                action="company.roles_synced",
                target_type="company",
                target_id=str(company_id),
                details={"added_roles": keys, **operator},
            )
        )
    db.flush()


def apply(db: Session, additions: list[Addition], operator: dict) -> None:
    perm_id = {p.key: p.id for p in db.scalars(select(Permission))}
    by_company: dict[UUID, dict[str, list[str]]] = {}
    for a in additions:
        db.execute(
            role_permissions.insert(),
            [{"role_id": a.role_id, "permission_id": perm_id[k]} for k in a.permission_keys],
        )
        by_company.setdefault(a.company_id, {})[a.role_key] = list(a.permission_keys)
    for company_id, added in by_company.items():
        db.add(
            AuditEvent(
                company_id=company_id,
                actor_user_id=None,
                action="company.roles_synced",
                target_type="company",
                target_id=str(company_id),
                details={"added": added, **operator},
            )
        )
    db.flush()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--apply", action="store_true", help="make the changes (default: dry run)")
    args = parser.parse_args(argv)
    from app.db import SessionLocal  # imported late so --help needs no database

    with SessionLocal() as db:
        additions = plan(db)
        missing = missing_roles(db)
        if not additions and not missing:
            print("Every built-in role already has its template's permissions. Nothing to do.")
            db.rollback()
            return 0
        for _, slug, key in missing:
            print(f"{slug}: add the built-in role {key}")
        for a in additions:
            print(f"{a.company_slug} / {a.role_key}: add {', '.join(a.permission_keys)}")
        if not args.apply:
            print("Dry run: nothing was changed. Re-run with --apply to add these.")
            db.rollback()
            return 0
        operator = operator_identity()
        add_missing_roles(db, missing, operator)
        apply(db, additions, operator)
        db.commit()
        print(f"Added {len(missing)} role(s) and permissions to {len(additions)} role(s).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
