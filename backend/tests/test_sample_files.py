# ruff: noqa: F811 - pytest fixtures are imported from other test modules
"""The made-up sample import files in docs/samples import the way their README says."""

from __future__ import annotations

import base64
from pathlib import Path

from app import call_import, data_import
from tests.test_api import shop  # noqa: F401 - fixture
from tests.test_assignments import catalog  # noqa: F401

SAMPLES = Path(__file__).resolve().parents[2] / "docs" / "samples"


def encoded(name: str) -> str:
    return base64.b64encode((SAMPLES / name).read_bytes()).decode()


def test_customer_sample(db, shop) -> None:
    content = encoded("customers-sample.csv")
    read = data_import.read_file(db, shop.owner, filename="customers-sample.csv",
                                 content_base64=content)
    preview = data_import.preview_import(db, shop.owner, filename="customers-sample.csv",
                                         content_base64=content, mapping=read["suggested"])
    counts = preview["counts"]
    assert (counts["create"], counts["repeat"], counts["skip"]) == (10, 1, 1), counts
    done = data_import.run_import(db, shop.owner, filename="customers-sample.csv",
                                  content_base64=content, mapping=read["suggested"],
                                  expected_sha256=preview["file_sha256"],
                                  expected_plan_sha256=preview["plan_sha256"])
    assert done["created"] == 10

    calls = encoded("past-calls-sample.csv")
    read = call_import.read_file(db, shop.owner, filename="past-calls-sample.csv",
                                 content_base64=calls)
    preview = call_import.preview_import(db, shop.owner, filename="past-calls-sample.csv",
                                         content_base64=calls, mapping=read["suggested"],
                                         source="TowBook")
    counts = preview["counts"]
    assert (counts["create"], counts["skip"], counts["new_customers"]) == (12, 1, 0), counts
