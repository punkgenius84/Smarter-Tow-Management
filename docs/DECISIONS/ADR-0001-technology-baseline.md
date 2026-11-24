# ADR-0001: Initial Technology Baseline

- **Status:** Accepted as a provisional implementation baseline
- **Date:** 2026-11-23

## Context

The project needs a practical foundation that supports a responsive web client, typed API contracts, relational data, background work, and multi-tenant authorization. The initial release should be maintainable by a small team and should not begin as a distributed microservice system.

## Decision

Start with:
- React + TypeScript + Vite for the web client.
- Python 3.12+ and FastAPI for the API.
- PostgreSQL for persistent relational data.
- Pytest for backend tests and Vitest as frontend tests are introduced.
- Docker Compose for local PostgreSQL development.
- GitHub Actions for baseline CI.

This is a starting point, not a permanent constraint. Pin and validate actual runtime versions in CI and deployment configuration.

## Consequences

- Shared API schemas and explicit validation are required.
- Database migrations must be introduced before persistent domain models are added.
- Start as a modular monolith; do not split services without evidence.
- Hosting, identity provider, queue, object storage, and realtime provider remain open decisions.
- Revisit this ADR if the stack creates material cost, security, or maintainability problems.
