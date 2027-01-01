# Private MCP integration verification

## Status: conditional, not deployed

This branch is a reviewed integration candidate. It is not a live ChatGPT
connection and must be deployed only inside a trusted single-owner environment.

### Executed checks

- Original source baseline: 15 tests passed.
- Updated repository: 24 tests passed (15 existing, 9 new).
- MCP protocol test: real stdio subprocess, initialize, list tools,
  preview without a write, save a plan, read it through private HTTP API,
  record a synthetic food entry, confirm it in the HTTP food log, check
  plan-vs-log match.
- Storage: encrypted payload inspected on disk; reopen using the correct key,
  incorrect/missing keys rejected; retry deduplication and conflict rejection.
- HTTP: 175 recipes, saved dashboard and plan/nutrition reports, CSV
  formula-injection guard, missing/invalid input, no future meal records,
  cross-origin write and untrusted host rejected; real Pages index served
  without the in-memory shim.
- Diff whitespace check: passed.

### Not verified

- Full browser E2E: attempted local Chromium and Playwright browser
  installation, but the environment lacked the browser executable and the
  CDN download failed. HTTP tests and compiled frontend request-contract
  inspection passed; interactive browser smoke test remains required.
- Docker image/Compose runtime: Docker not installed in the test environment.
- Secure MCP Tunnel, ChatGPT custom plugin registration, backup/restore on the
  target host, account eligibility and live shopping data: not verified.
- Full dependency security audit / SBOM refresh: not performed. Existing
  compiled Pages assets predate the checked-in newer frontend dependencies.

### Next release gate

Deploy the private Compose stack on the intended trusted host, run the health
check, verify the web application interactively with synthetic data in a
separate test store, then run the official tunnel-client doctor, add the MCP
plugin to the intended private workspace, and verify one read-only call.
Do not expose the unauthenticated local endpoints publicly. Do not enter
private food data before the real deployment's access boundary is verified.

Rollback: stop the private stack and tunnel; retain encrypted data and key.
No changes to the public Pages build or production deployment are included.
