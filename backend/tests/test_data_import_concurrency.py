# ruff: noqa: F811 - pytest fixtures are imported from other test modules
"""Two runs of the same customer import at once save each new customer once.

These COMMIT, so they use their own company (from ``test_jobs_concurrency``'s ``desk``);
the customers stay behind under that company's random name.
"""

import base64
import os
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session

from app.data_import import DataImportError, preview_import, run_import
from app.job_models import Customer
from app.tenant import load_active_membership
from tests.test_jobs_concurrency import desk  # noqa: F401 - fixture

CSV = base64.b64encode(b"Customer Name\r\nRace Pat\r\nRace Sam\r\n").decode()
MAPPING = {"name": 0}


@pytest.fixture
def engine(pg_engine):
    eng = create_engine(os.environ["DATABASE_URL"], pool_size=6, max_overflow=2)
    yield eng
    eng.dispose()


def test_two_runs_of_the_same_file_at_once_save_each_customer_once(engine, desk) -> None:
    company_id, users = desk
    with Session(engine) as s:
        actor = load_active_membership(s, user_id=users[0], company_id=company_id)
        preview = preview_import(s, actor, filename="t.csv", content_base64=CSV, mapping=MAPPING)
        s.commit()
    barrier = threading.Barrier(2)

    def attempt(user_id):
        with Session(engine) as s:
            s.execute(text("SET lock_timeout = '10s'"))
            actor = load_active_membership(s, user_id=user_id, company_id=company_id)
            barrier.wait()
            try:
                done = run_import(s, actor, filename="t.csv", content_base64=CSV,
                                  mapping=MAPPING, expected_sha256=preview["file_sha256"],
                                  expected_plan_sha256=preview["plan_sha256"])
                s.commit()
                return done["created"]
            except DataImportError:
                s.rollback()
                return "refused"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = sorted(pool.map(attempt, users), key=str)
    # One run saves both customers; the other waits, sees them, and is told to preview again.
    assert results == [2, "refused"]
    with Session(engine) as s:
        count = s.scalar(select(func.count()).select_from(Customer).where(
            Customer.company_id == company_id, Customer.display_name.like("Race %")))
    assert count == 2
