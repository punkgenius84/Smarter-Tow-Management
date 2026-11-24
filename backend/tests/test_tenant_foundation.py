import uuid

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.db import Base
from app.models import Company, CompanyMembership, MembershipStatus, User
from app.tenant import TenantAccessDenied, require_active_membership, scope_to_company


@pytest.fixture
def session():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        yield db


def test_membership_guard_accepts_only_matching_active_membership(session: Session) -> None:
    company = Company(name="Example Towing", slug="example-towing")
    user = User(email="dispatcher@example.test", display_name="Dispatcher")
    session.add_all([company, user])
    session.flush()
    membership = CompanyMembership(
        company_id=company.id,
        user_id=user.id,
        status=MembershipStatus.ACTIVE.value,
    )

    assert require_active_membership(
        membership, user_id=user.id, company_id=company.id
    ) is membership


@pytest.mark.parametrize("wrong_field", ["user", "company", "status", "missing"])
def test_membership_guard_fails_closed(session: Session, wrong_field: str) -> None:
    company_id, user_id = uuid.uuid4(), uuid.uuid4()
    membership = CompanyMembership(
        company_id=company_id,
        user_id=user_id,
        status=MembershipStatus.ACTIVE.value,
    )
    if wrong_field == "user":
        user_id = uuid.uuid4()
    elif wrong_field == "company":
        company_id = uuid.uuid4()
    elif wrong_field == "status":
        membership.status = MembershipStatus.SUSPENDED.value
    else:
        membership = None

    with pytest.raises(TenantAccessDenied):
        require_active_membership(
            membership, user_id=user_id, company_id=company_id
        )


def test_scope_to_company_filters_rows(session: Session) -> None:
    first = Company(name="First Towing", slug="first-towing")
    second = Company(name="Second Towing", slug="second-towing")
    first_user = User(email="first@example.test", display_name="First")
    second_user = User(email="second@example.test", display_name="Second")
    session.add_all([first, second, first_user, second_user])
    session.flush()
    first_membership = CompanyMembership(
        company_id=first.id,
        user_id=first_user.id,
        status=MembershipStatus.ACTIVE.value,
    )
    second_membership = CompanyMembership(
        company_id=second.id,
        user_id=second_user.id,
        status=MembershipStatus.ACTIVE.value,
    )
    session.add_all([first_membership, second_membership])
    session.flush()

    rows = session.scalars(
        scope_to_company(select(CompanyMembership), CompanyMembership, first.id)
    ).all()

    assert [row.id for row in rows] == [first_membership.id]
    assert second_membership.id not in [row.id for row in rows]


def test_scope_helper_rejects_global_model() -> None:
    with pytest.raises(TypeError):
        scope_to_company(select(User), User, uuid.uuid4())



def test_company_membership_is_unique_per_user_and_company(session: Session) -> None:
    from sqlalchemy.exc import IntegrityError

    company = Company(name="Unique Towing", slug="unique-towing")
    user = User(email="owner@example.test", display_name="Owner")
    session.add_all([company, user])
    session.flush()
    session.add(
        CompanyMembership(
            company_id=company.id,
            user_id=user.id,
            status=MembershipStatus.ACTIVE.value,
        )
    )
    session.commit()

    session.add(
        CompanyMembership(
            company_id=company.id,
            user_id=user.id,
            status=MembershipStatus.ACTIVE.value,
        )
    )
    with pytest.raises(IntegrityError):
        session.commit()
