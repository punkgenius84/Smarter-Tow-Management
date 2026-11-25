-- RLS spike policies for ADR-0007 (disposable database only; not a migration).
GRANT USAGE ON SCHEMA public TO stm_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO stm_app;
-- tenant tables: company_memberships, roles, membership_roles, role_permissions(via roles), audit_events, user_sessions? (global)
ALTER TABLE roles ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON roles
  USING (company_id = nullif(current_setting('app.company_id', true), '')::uuid)
  WITH CHECK (company_id = nullif(current_setting('app.company_id', true), '')::uuid);
ALTER TABLE membership_roles ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON membership_roles
  USING (company_id = nullif(current_setting('app.company_id', true), '')::uuid)
  WITH CHECK (company_id = nullif(current_setting('app.company_id', true), '')::uuid);
ALTER TABLE company_memberships ENABLE ROW LEVEL SECURITY;
-- membership lookup happens BEFORE a tenant is chosen, so allow a user to see their own memberships
CREATE POLICY tenant_or_self ON company_memberships
  USING (company_id = nullif(current_setting('app.company_id', true), '')::uuid
         OR user_id = nullif(current_setting('app.user_id', true), '')::uuid)
  WITH CHECK (company_id = nullif(current_setting('app.company_id', true), '')::uuid);
