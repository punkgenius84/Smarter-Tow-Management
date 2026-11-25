"""RLS spike against the real migrated schema: evidence for ADR-0007.

Not part of the app or test suite. To reproduce on a disposable local PostgreSQL 16:

    -- as a superuser
    CREATE DATABASE rls_spike OWNER smarter_tow;
    CREATE ROLE stm_app LOGIN PASSWORD 'app';
    # migrate as the owner
    cd backend && DATABASE_URL=postgresql+psycopg://smarter_tow:<pw>@localhost:5433/rls_spike alembic upgrade head
    # install the spike policies as the owner, then run
    psql -U smarter_tow -d rls_spike -f docs/spikes/rls_setup.sql
    python -I docs/spikes/rls_spike.py

Adjust the connection strings below for your environment. Never run against real data.
"""
import uuid

import psycopg
from sqlalchemy import create_engine, text

OWNER = "postgresql://smarter_tow:x@localhost:5433/rls_spike"
APP = "postgresql://stm_app:app@localhost:5433/rls_spike"
SUPER = "host=/tmp port=5433 user=postgres dbname=rls_spike"

A, B = uuid.uuid4(), uuid.uuid4()
UA, UB = uuid.uuid4(), uuid.uuid4()
results = []


def report(name, ok, detail=""):
    results.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")


# ---- seed as owner
with psycopg.connect(OWNER) as c:
    c.execute("INSERT INTO companies(id,name,slug) VALUES (%s,'A','a'),(%s,'B','b')", (A, B))
    c.execute("INSERT INTO users(id,email,display_name) VALUES (%s,'ua@x','ua'),(%s,'ub@x','ub')", (UA, UB))
    c.execute("INSERT INTO company_memberships(id,company_id,user_id,status) VALUES (gen_random_uuid(),%s,%s,'active'),(gen_random_uuid(),%s,%s,'active')", (A, UA, B, UB))
    c.execute("INSERT INTO roles(id,company_id,key,name) VALUES (gen_random_uuid(),%s,'owner','A owner'),(gen_random_uuid(),%s,'owner','B owner')", (A, B))
    for i in range(20000):  # volume for plan check
        c.execute("INSERT INTO roles(id,company_id,key,name) VALUES (gen_random_uuid(),%s,%s,'x')", (B, f"r{i}"))
    c.execute("ANALYZE roles")

# 1. owner bypasses RLS (no FORCE)
with psycopg.connect(OWNER) as c:
    n = c.execute("SELECT count(*) FROM roles").fetchone()[0]
    report("1. table OWNER bypasses RLS without FORCE", n > 2, f"owner sees {n} rows with no tenant set")

# 2. superuser always bypasses
with psycopg.connect(SUPER) as c:
    n = c.execute("SELECT count(*) FROM roles").fetchone()[0]
    report("2. superuser bypasses RLS (even with FORCE)", n > 2, f"superuser sees {n} rows")

# 3. app role, no tenant set -> zero rows (fail closed)
with psycopg.connect(APP) as c:
    n = c.execute("SELECT count(*) FROM roles").fetchone()[0]
    report("3. app role with NO tenant set sees nothing", n == 0, f"{n} rows")

# 4. app role, tenant A -> only A
with psycopg.connect(APP) as c, c.transaction():
    c.execute("SELECT set_config('app.company_id', %s, true)", (str(A),))
    rows = c.execute("SELECT company_id FROM roles").fetchall()
    report("4. tenant A sees only A rows", {r[0] for r in rows} == {A}, f"{len(rows)} rows")

# 5. WITH CHECK blocks inserting into another tenant
with psycopg.connect(APP) as c:
    try:
        with c.transaction():
            c.execute("SELECT set_config('app.company_id', %s, true)", (str(A),))
            c.execute("INSERT INTO roles(id,company_id,key,name) VALUES (gen_random_uuid(),%s,'evil','x')", (B,))
        report("5. WITH CHECK blocks cross-tenant INSERT", False, "insert succeeded")
    except psycopg.errors.InsufficientPrivilege as e:
        report("5. WITH CHECK blocks cross-tenant INSERT", True, str(e).splitlines()[0][:70])

# 6. cross-tenant UPDATE affects 0 rows (invisible)
with psycopg.connect(APP) as c, c.transaction():
    c.execute("SELECT set_config('app.company_id', %s, true)", (str(A),))
    cur = c.execute("UPDATE roles SET name='pwned' WHERE company_id=%s", (B,))
    report("6. cross-tenant UPDATE touches 0 rows", cur.rowcount == 0, f"rowcount={cur.rowcount}")

# 7/8. pooled connection leakage: SET (session) leaks, set_config(..., true) / SET LOCAL does not
eng = create_engine(APP.replace("postgresql://", "postgresql+psycopg://"), pool_size=1, max_overflow=0)
with eng.connect() as conn:
    conn.execute(text("SELECT set_config('app.company_id', :c, false)"), {"c": str(A)})  # session-level
    conn.commit()
with eng.connect() as conn:  # same pooled connection, "next request"
    leaked = conn.execute(text("SELECT count(*) FROM roles")).scalar()
    report("7. session-level SET LEAKS to next pooled request", leaked > 0, f"next request saw {leaked} A rows without setting tenant")
    conn.execute(text("RESET app.company_id")); conn.commit()
with eng.connect() as conn:
    with conn.begin():
        conn.execute(text("SELECT set_config('app.company_id', :c, true)"), {"c": str(A)})  # transaction-local
        conn.execute(text("SELECT 1"))
with eng.connect() as conn:
    n = conn.execute(text("SELECT count(*) FROM roles")).scalar()
    report("8. transaction-local setting does NOT leak", n == 0, f"next request saw {n} rows")
eng.dispose()

# 9. membership lookup before tenant chosen: self-visibility policy
with psycopg.connect(APP) as c, c.transaction():
    c.execute("SELECT set_config('app.user_id', %s, true)", (str(UA),))
    rows = c.execute("SELECT company_id FROM company_memberships").fetchall()
    report("9. user can find own memberships before tenant set (self policy)", {r[0] for r in rows} == {A}, f"{len(rows)} rows")

# 10. FK checks still work across RLS (RI runs as owner) -> composite FK rejects cross-tenant link regardless
with psycopg.connect(OWNER) as c:
    ma = c.execute("SELECT id FROM company_memberships WHERE company_id=%s", (A,)).fetchone()[0]
    rb = c.execute("SELECT id FROM roles WHERE company_id=%s AND key='owner'", (B,)).fetchone()[0]
with psycopg.connect(APP) as c:
    try:
        with c.transaction():
            c.execute("SELECT set_config('app.company_id', %s, true)", (str(A),))
            c.execute("INSERT INTO membership_roles(company_id,membership_id,role_id) VALUES (%s,%s,%s)", (A, ma, rb))
        report("10. composite FK still rejects cross-tenant link under RLS", False)
    except psycopg.errors.ForeignKeyViolation:
        report("10. composite FK still rejects cross-tenant link under RLS", True, "ForeignKeyViolation")

# 11. unique-constraint existence oracle across tenants (global uniques leak)
with psycopg.connect(APP) as c:
    try:
        with c.transaction():
            c.execute("INSERT INTO companies(id,name,slug) VALUES (gen_random_uuid(),'X','b')")
        report("11. global unique (companies.slug) reveals other tenant's slug", False)
    except psycopg.errors.UniqueViolation:
        report("11. global unique (companies.slug) reveals other tenant's slug", True, "UniqueViolation: existence oracle (acceptable for slugs; avoid for PII)")

# 12. plan: index used with RLS predicate
with psycopg.connect(APP) as c, c.transaction():
    c.execute("SELECT set_config('app.company_id', %s, true)", (str(A),))
    plan = "\n".join(r[0] for r in c.execute("EXPLAIN SELECT * FROM roles").fetchall())
    report("12. RLS predicate uses company_id index", "ix_roles_company_id" in plan or "uq_role" in plan, plan.splitlines()[0][:80])

# 13. FORCE RLS makes owner subject too
with psycopg.connect(OWNER) as c:
    c.execute("ALTER TABLE roles FORCE ROW LEVEL SECURITY")
    n = c.execute("SELECT count(*) FROM roles").fetchone()[0]
    report("13. FORCE RLS applies policy to the owner (migrations would need a bypass role)", n == 0, f"owner now sees {n}")
    c.execute("ALTER TABLE roles NO FORCE ROW LEVEL SECURITY")

print(f"\n{sum(ok for _, ok, _ in results)}/{len(results)} expectations confirmed")
