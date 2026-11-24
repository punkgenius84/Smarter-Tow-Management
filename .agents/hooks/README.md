# Deterministic Hooks and Guardrails

This directory is reserved for small, auditable scripts that enforce repeatable repository checks.

## Policy
- Prefer checks that fail with a clear explanation over scripts that silently rewrite files.
- Hooks must be deterministic and fast; expensive suites belong in CI.
- Never run destructive shell commands, database mutations, deployments, or external writes from an automatic hook.
- Never bypass a failed check automatically.
- Any local hook must be opt-in, documented, and easy to disable by a human maintainer.
- CI is the authoritative shared enforcement layer; local hooks are convenience only.

## Planned checks
1. Secret and credential pattern detection.
2. Formatting and lint checks for changed files.
3. Migration naming and safety checks once migrations exist.
4. Tenant-scope review reminders for new tenant-owned models and endpoints.

No local Git hook is installed by this document. Add scripts only when the rule can be checked reliably and false positives are understood.
