# Azure PoC infrastructure (synthetic data only, not production)

Bicep, preflight and teardown for the free-trial proof of concept. Read `docs/AZURE_POC.md` first: it has the resource plan, cost, guardrails, run book and stop conditions.

- `main.bicep`, `modules/poc.bicep`: subscription-scope template (resource group + resources)
- `cost-plan.json`: worst-case cost model and the exact Retail Prices API meter for each line (planning prices are never used by the preflight)
- `preflight.py`: read-only checks; refuses unless everything is confirmed
- `teardown.py`: guarded deletion (dry run by default)
- `poc.parameters.example.json`: copy to `poc.parameters.json` (gitignored); never put the password in it
- `tests/`: `python -m pytest infra/azure-poc/tests` (CI also compiles the Bicep and checks the compiled template)
