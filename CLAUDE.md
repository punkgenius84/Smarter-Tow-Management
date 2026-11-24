# Claude Code Instructions

Read and follow the repository-wide constitution in [AGENTS.md](AGENTS.md) before acting. It is authoritative for all tools and agents.

For product scope and confirmed decisions, use [docs/PROJECT_CONTEXT.md](docs/PROJECT_CONTEXT.md). For system boundaries, use [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and [docs/SECURITY.md](docs/SECURITY.md).

Load the relevant task skill from `.agents/skills/` before domain-heavy work. Use bounded subagents only for independent review, testing, or research; the lead agent integrates results. Do not create recursive agent chains.

Hooks, scripts, and CI checks are guardrails. Do not bypass them to force a change through. Never perform irreversible Git, database, billing, impound, lien, auction, or vehicle-release actions without explicit human authorization.
