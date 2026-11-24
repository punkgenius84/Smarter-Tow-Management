---
name: towing-domain
description: Use when designing or implementing towing dispatch, service jobs, rate calculations, fleet suitability, impounds, storage, liens, notices, releases, auctions, or towing-company workflows.
---

# Towing Operations Domain Skill

## Read first
- `docs/PROJECT_CONTEXT.md`
- `docs/SECURITY.md`
- Relevant architecture decisions in `docs/DECISIONS/`

## Workflow
1. Identify the operating actor (dispatcher, driver, company admin, lot staff, billing, compliance).
2. Identify the job/vehicle/customer lifecycle state and allowed transitions.
3. Identify which company owns the record and which roles may act.
4. Identify required evidence, timestamps, location, source, and audit events.
5. Separate operational convenience from legal authority.
6. Define acceptance criteria and failure/exception cases before coding.

## Rules
- Do not assume every tow type has the same pricing, authorization, storage, notice, or release rules.
- Do not hardcode legal deadlines or fees without current authoritative research and documented compliance approval.
- Never treat an automated stolen-vehicle match as a confirmed stolen status.
- Never release, retain, lien, or auction a vehicle based only on AI output.
- Show vehicle-specification source and confidence; do not invent ground clearance, dimensions, or capacity.
- A truck being available does not mean it is suitable; evaluate capabilities and equipment.
- Preserve original job facts and a full event trail when correcting data.

## Expected output
Describe the workflow, actors/permissions, state transitions, data/evidence needed, exception paths, tenant scope, tests, and any legal/source verification still required.
