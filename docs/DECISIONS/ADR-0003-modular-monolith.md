# ADR-0003: Start With a Modular Monolith

- **Status:** Proposed
- **Date:** 2026-11-23

## Context
The product needs multiple domains—dispatch, pricing, fleet, impound, compliance, billing, and integrations—but the project is at its foundation stage. Early microservices would add deployment, observability, data consistency, and operational overhead before scale and team boundaries are known.

## Decision
Start with a modular monolith with explicit domain boundaries, typed interfaces, and a shared PostgreSQL database. Keep integrations behind adapters and background jobs. Revisit service extraction only when measurable scaling, isolation, or team-ownership needs justify it.

## Consequences
- Faster initial delivery and simpler local development.
- Requires discipline to prevent cross-module coupling.
- Domain boundaries and tenant scope must be tested.
- Future extraction remains possible if modules avoid depending on each other's private internals.

## Revisit when
Operational load, deployment needs, security isolation, or independent team ownership demonstrate a concrete reason to split a module.
