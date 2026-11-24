# Smarter Tow Management — Agent and Engineering Constitution

This file is the repository-wide operating contract for AI agents and human contributors. Read it before planning or changing code. It applies regardless of editor, model, or agent platform.

## 1. Product truth

- Product name: **Smarter Tow Management**.
- Product audience: towing companies of different sizes; first operating profile is Florida.
- Product shape: multi-tenant web platform, responsive for office and driver workflows.
- Confirmed decisions and open questions live in `docs/PROJECT_CONTEXT.md`.
- Architecture choices in proposal status are not settled until recorded in a decision record.

## 2. Non-negotiable engineering rules

- Preserve tenant isolation in every API, query, background job, file operation, cache key, export, and report.
- Never trust a tenant/company ID supplied by the browser as authorization. Resolve membership and scope from the authenticated server-side identity.
- Never expose one company's records to another company, including through search, counts, autocomplete, logs, attachments, or exports.
- Keep pricing calculations deterministic, explainable, versioned, and reproducible. Persist a pricing snapshot with each accepted quote/job/invoice as appropriate.
- Do not silently rewrite historical invoices, completed job totals, or rate snapshots when configuration changes.
- Record security-sensitive and financially meaningful actions in an append-only audit trail.
- Validate all external inputs. Treat OCR, VIN decoders, email parsing, AI output, and third-party feeds as untrusted until validated.
- Never let an AI agent autonomously authorize vehicle release, lien/auction action, stolen-vehicle disposition, refunds, rate overrides, or other legally/financially consequential actions.
- Do not invent vehicle specifications, legal deadlines, fee authority, integration status, or source provenance.
- Do not commit secrets, access tokens, production data, personal data, or private customer documents.
- Do not add dependencies, services, cloud resources, or paid APIs without explaining why and recording material trade-offs.

## 3. Required change workflow

1. Inspect the relevant files and current repository state before editing.
2. State the intended outcome and identify risks or assumptions.
3. Make the smallest coherent change that solves the task.
4. Add/update unit, integration, and/or end-to-end tests for changed behavior.
5. Run relevant formatting, lint, type checks, tests, and builds; report exactly what ran and what did not.
6. Review the diff for tenant-scope gaps, data leakage, secret exposure, migration safety, and unintended changes.
7. Summarize exact paths changed, rationale, test results, remaining risks, and follow-up work.

Never claim a test passed if it was not run. Never claim a feature is complete based only on a scaffold or mock.

## 4. Database and migrations

- All schema changes require reviewed, versioned migrations.
- Prefer additive, backward-compatible migrations; document data backfills and rollback/forward-recovery strategy.
- Use explicit foreign keys, constraints, indexes, and tenant-aware uniqueness rules.
- Avoid destructive migrations without a documented backup and recovery plan.
- Tests must prove that cross-tenant reads and writes are rejected.

## 5. API and application design

- Keep business rules in tested domain/service layers, not duplicated across UI components.
- Validate requests at the boundary and enforce authorization again in the service/data layer.
- Use typed request/response schemas and stable error semantics.
- Make external side effects idempotent where possible; use retry-safe background jobs and a dead-letter/review path.
- Preserve timestamps, timezone assumptions, actor identity, and source provenance.

## 6. AI agent boundaries

- Use skills for task-specific domain knowledge; load only what is relevant.
- Delegate bounded review, test, or research tasks to subagents. Give each a clear scope, allowed files/tools, and expected output.
- Subagents report findings; the lead agent owns integration and final decisions.
- No unbounded or recursive subagent spawning.
- Hooks and CI checks are deterministic guardrails, not substitutes for tests or human review.
- MCP servers and plugins must be least-privilege, explicitly configured, and treated as external trust boundaries.
- Never send customer PII, credentials, or confidential business records to an external model/tool unless the data flow is explicitly approved.

## 7. Git discipline

- Keep `main` stable.
- Use descriptive, focused branches and commits; avoid branch proliferation.
- Do not force-push, rewrite history, delete branches, merge PRs, or alter user work without explicit authorization.
- Do not overwrite existing files without first inspecting them.
- Keep generated files and local secrets out of commits unless explicitly required.
- Update documentation when product behavior, architecture, or operational procedures change.

## 8. Definition of done

A change is done only when its behavior is implemented, tests are added and run, authorization and tenant boundaries are checked, docs are updated where needed, and the final report accurately states limitations. A placeholder, mock, TODO, or unverified integration must be labeled as such.
