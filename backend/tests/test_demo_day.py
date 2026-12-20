# ruff: noqa: F811 - pytest fixtures are imported from other test modules
"""The made-up demo day of calls (``python -m app.demo_day``): gates and what it creates."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.demo_day import seed_demo_day
from app.demo_seed import DemoSeedRefused, seed_demo_company
from app.demo_team import seed_demo_team
from app.impound_models import ImpoundRecord
from app.job_models import Job
from app.job_pricing import publish_schedule
from app.payments import receivables
from app.tenant import load_active_membership
from tests.pricing_fixtures import approve
from tests.test_demo_seed import catalog, company, member  # noqa: F401 - fixtures/helpers
from tests.test_demo_team import PASSWORD as TEAM_PASSWORD

NOW = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)


def demo_company(db: Session, *, publish=True, team=True):
    c = company(db, "demo-towing")
    m = member(db, c, "owner@demo.example", "owner")
    seeded = seed_demo_company(db, company_slug="demo-towing", owner_email="owner@demo.example",
                               env="test")
    owner = load_active_membership(db, user_id=m.user_id, company_id=c.id)
    if team:
        seed_demo_team(db, company_slug="demo-towing", owner_email="owner@demo.example",
                       password=TEAM_PASSWORD, env="test")
    if publish:
        publish_schedule(db, owner, version_id=seeded.rate_schedule_id,
                         approval=approve(db, owner))
    return c, owner


def statuses(db, c) -> dict[str, int]:
    return dict(db.execute(select(Job.status, func.count()).where(Job.company_id == c.id)
                           .group_by(Job.status)).all())


def test_fills_every_state(db: Session, catalog) -> None:
    c, owner = demo_company(db)
    result = seed_demo_day(db, company_slug="demo-towing", owner_email="owner@demo.example",
                           env="test")
    assert result.skipped == []
    counts = statuses(db, c)
    assert counts["completed"] >= 6
    for state in ("cancelled", "unable_to_service", "en_route", "loaded", "quoted", "new",
                  "on_hold"):
        assert counts.get(state) == 1, (state, counts)
    owed = receivables(db, owner)
    assert owed["total_outstanding_minor"] > 0
    assert {row["status"] for row in owed["rows"]} >= {"unpaid", "partial"}
    assert db.scalar(select(func.count()).select_from(ImpoundRecord)
                     .where(ImpoundRecord.company_id == c.id)) == 1
    paper = db.scalar(select(Job).where(Job.company_id == c.id, Job.paper_ref == "RS-DEMO-01"))
    assert paper is not None and paper.received_at < paper.created_at


def test_works_with_only_the_owner_driving(db: Session, catalog) -> None:
    c, _ = demo_company(db, team=False)
    result = seed_demo_day(db, company_slug="demo-towing", owner_email="owner@demo.example",
                           env="test")
    assert "Loaded, heading to the yard" not in result.jobs
    assert statuses(db, c).get("en_route") == 1


def test_refuses_without_a_published_schedule_twice_or_outside_dev(db: Session, catalog) -> None:
    demo_company(db, publish=False)
    with pytest.raises(DemoSeedRefused, match="Publish a rate schedule"):
        seed_demo_day(db, company_slug="demo-towing", owner_email="owner@demo.example",
                      env="test")
    with pytest.raises(DemoSeedRefused, match="development and test"):
        seed_demo_day(db, company_slug="demo-towing", owner_email="owner@demo.example",
                      env="production")


def test_refuses_a_company_that_already_has_calls(db: Session, catalog) -> None:
    demo_company(db)
    seed_demo_day(db, company_slug="demo-towing", owner_email="owner@demo.example", env="test")
    with pytest.raises(DemoSeedRefused, match="already has calls"):
        seed_demo_day(db, company_slug="demo-towing", owner_email="owner@demo.example",
                      env="test")
