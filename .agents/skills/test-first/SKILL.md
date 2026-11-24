---
name: test-first
description: Use when adding features, fixing bugs, changing domain behavior, writing migrations, or modifying permissions and integrations.
---

# Test-First Engineering Skill

## Workflow
1. State the expected behavior and at least one failure/edge case.
2. Locate the existing test conventions and fixtures.
3. Add or adjust a test that demonstrates the behavior.
4. Implement the smallest change to satisfy it.
5. Run the focused test, then related suites.
6. Review coverage gaps and unintended side effects.

## Project-critical test categories
- Tenant isolation and permission matrix.
- Pricing precedence, rounding, effective dates, and snapshot immutability.
- Job state machine and duplicate/out-of-order events.
- Idempotent imports and webhooks.
- Vehicle specification provenance and confidence.
- Impound holds, release authorization, and evidence history.
- Timezone and deadline calculations.

Never report unexecuted tests as passing. Do not replace meaningful assertions with mocks that merely repeat implementation assumptions.
