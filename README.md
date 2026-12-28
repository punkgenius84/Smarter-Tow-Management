# Smarter Tow Management

**A modern operating platform for towing and roadside-assistance businesses.**

Smarter Tow Management is a web-first towing operations platform designed to bring dispatch, pricing, drivers, fleet, vehicle inventory, impounds, liens, auctions, invoicing, and reporting into one coherent system.

The product is being designed for two horizons: a practical first deployment for a towing company and a commercially scalable service for multiple independent towing companies. Multi-company isolation is a foundation requirement—not a feature to retrofit later.

> **Project status (2026-12-27):** In hands-on testing by the owner, with made-up data in GitHub Codespaces. The core workflow is built and runs end to end in the web app: call intake, quote, dispatch, driver steps, invoice and recorded payments. **It is not production-ready.** No staging or production environment exists, no hosting provider is chosen, and monitoring, a restore drill on the real host, privacy and retention notices, an independent security review and Florida legal review are still open. See the [roadmap's status snapshot](docs/ROADMAP.md#status-snapshot-2026-12-27-main--4c7ce3c).

## Product goals

- Dispatch calls, assign drivers and trucks, and track jobs from intake through completion.
- Calculate estimates and final charges using platform defaults, company schedules, and authorized customer or contract rates.
- Give drivers a fast, mobile-friendly workflow for jobs, status updates, photos, signatures, and completion.
- Manage fleet, equipment, inspections, maintenance, and vehicle suitability.
- Track impounded vehicles, storage, releases, lien notices, and auctions with auditable timelines.
- Manage customers, motor clubs, commercial accounts, invoices, payments, and operational reporting.
- Integrate with authorized external services through controlled, observable adapters.
- Protect each company's records, users, pricing, and documents from every other company.

## Confirmed direction

| Area | Decision |
|---|---|
| Product | Smarter Tow Management |
| Initial market | Florida, United States |
| Audience | Internal company use and future multi-company commercial use |
| Platform | Web application |
| Driver experience | Responsive mobile web; PWA capability is desirable |
| Pricing | Platform defaults plus company-specific schedules and overrides |
| Architecture | Multi-tenant from the beginning |
| Existing vehicle intelligence | Evaluate reuse of the separate Tow-App vehicle/VIN/ground-clearance work |

## Development coordination

This project uses a shared GitHub workflow for human-led development with multiple AI collaborators.

- [AI coordination rules](docs/AI_COORDINATION.md) — ownership, handoffs, and review expectations.
- [Development log](docs/DEVELOPMENT_LOG.md) — implementation status and handoff notes.
- [Development roadmap](docs/ROADMAP.md) — milestones and exit criteria.

GitHub branches, pull requests, commits, issues, and CI are the shared source of truth. Review the active work and coordination log before starting overlapping changes.

## Documentation

- [Project context and product blueprint](docs/PROJECT_CONTEXT.md)
- [GUI design blueprint](docs/GUI_DESIGN.md) — dark-first visual system, dashboard, dispatch board, job detail, and driver mobile UX.
- [Architecture](docs/ARCHITECTURE.md)
- [Data model](docs/DATA_MODEL.md)
- [Security](docs/SECURITY.md) and the [December 2026 internal review](docs/SECURITY_REVIEW_2026-12.md)
- [Dispatch HTTP API](docs/API.md): request context, error contract, routes (step 6A; not production-ready)
- [Subscription billing decisions](docs/BILLING.md): trial, plans, renewal, failed payments (decided, not built)
- [Owner setup guide](docs/OWNER_SETUP.md): outside accounts (Stripe, email, texting) and the rules for their keys (for later)
- **First owner account (run once at installation):** the operator runs `python -m app.bootstrap`. Exact steps, the required database role, and the back-up-first warning are in [backend/README.md → First owner](backend/README.md#first-owner-bootstrap-run-once); the owner's side is in [docs/OWNER_SETUP.md](docs/OWNER_SETUP.md).
- [Integrations](docs/INTEGRATIONS.md)
- [Website tow requests](docs/WEB_REQUESTS.md): the form on a company's own website feeds a review queue
- [Deployment](docs/DEPLOYMENT.md) and [operations](docs/OPERATIONS.md): release contract, settings, probes and logs (written and tested in CI, not deployed)
- [Testing in Codespaces](docs/CODESPACES_START.md)
- [Florida compliance research checklist](docs/FLORIDA_COMPLIANCE.md)

## Technology

- **Web app:** React 18 and TypeScript, built with Vite (`frontend/`).
- **API:** Python 3.12+ and FastAPI, with SQLAlchemy 2 and Alembic migrations (`backend/`).
- **Database:** PostgreSQL 16 in development and CI.
- **CI:** GitHub Actions runs six jobs on every pull request and on `main`: backend checks, backend checks on the SQLAlchemy 2.0 floor, frontend build, dependency and secret scans, a container release rehearsal, and the Azure proof-of-concept guardrails.

This is what the code uses today. None of it is deployed for customers, and the production host is undecided ([ADR-0009](docs/DECISIONS/ADR-0009-deployment-and-recovery-baseline.md)).

## Development principles

1. Tenant isolation and authorization are enforced on the server and tested.
2. Historic jobs, quotes, and invoices retain immutable pricing snapshots.
3. Every important operational or financial change is attributable and auditable.
4. External data is validated; missing information is never silently invented.
5. Integrations fail safely, are idempotent where possible, and expose retry/error states.
6. Legal deadlines, fees, notices, and statutory workflows are verified before production use.
7. Keep `main` stable; use focused branches and reviewed changes.
8. Never commit credentials, customer personal information, or production data.

## Current scope

The first useful release is the core workflow: company setup, users and roles, customers, drivers, trucks, rate configuration, tow-call intake, estimate, dispatch, driver status updates, job completion, invoice generation with a saved rate snapshot, and basic history/reporting. That workflow is in `main` and in the owner's testing.

Also in `main`: truck inspections and maintenance, impound custody and release, recorded payments (records only, no card processing), account statements, customer and past-call import, a QuickBooks export file, and website tow requests.

Not built: card processing, subscription billing and self-service sign-up, Florida notice deadlines, lien and auction workflows, motor-club connections, a live QuickBooks connection, and a native driver app.

## License

This repository is proprietary. See [LICENSE](LICENSE). No open-source reuse rights are granted.

## Important

This repository is a software project, not legal advice or a substitute for company operating procedures. Florida towing, storage, notice, lien, auction, privacy, payment, and record-retention requirements must be reviewed against current authoritative sources and qualified professional advice before production use.
