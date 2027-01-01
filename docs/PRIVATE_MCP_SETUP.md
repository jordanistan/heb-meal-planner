# Private H-E-B Meal Planner + MCP

The public GitHub Pages demo is intentionally stateless and public. It is not a
place to store a real food log. This deployment serves the **same built planner
interface** from the repository, removes its demo-only API shim, and shares
one encrypted SQLite database between the private web API and MCP server.

The private integration is single-owner. It is designed for a trusted local
machine or home lab. **Do not publish its HTTP listener or Docker socket to
the Internet.** Public deployment needs a separately designed and tested
authentication/authorization boundary. No clinical profile, personal meals,
API key, or real food logs belong in this repository.

## 1. Start on the trusted host

Clone the full repository (including the checked-in Pages build) and switch
to the reviewed integration branch.

```bash
git clone https://github.com/jordanistan/heb-meal-planner.git
cd heb-meal-planner
git switch feature/private-meal-mcp
bash scripts/init-private.sh
docker compose --env-file .env.private -f compose.private.yml up -d --build
curl --fail http://127.0.0.1:8765/health
```

Open [http://localhost:8765/](http://localhost:8765/) for saved meal plans,
shopping links, and reports. Open the planner from there to build a new plan
or record an actual meal. The root dashboard indexes plans made from **either**
the app or MCP. After reload, open the saved plan from the dashboard. Unlike
the public demo, the private app does not insert sample food entries.

On a separate home-lab host, access the web app through an authenticated SSH
port forward (replace the example host with your own trusted host):

```bash
ssh -N -L 8765:127.0.0.1:8765 user@home-lab
```

All plan and log bodies are authenticated-encrypted using Fernet; SQLite
stores record kind, date, opaque random request IDs, and internal numeric IDs
as plaintext index metadata. Supply a random request ID (not a name or other
personal information). Back up both the trusted volume and .env.private
separately, securely, and do not lose the key. A missing or incorrect key
fails closed. The database volume survives container restart; do not run
`docker compose down -v` unless you deliberately want to erase it.

## 2. Local MCP client (Codex or other trusted stdio client)

On the same host, the MCP command is:

```bash
/absolute/path/to/heb-meal-planner/scripts/meal-mcp.sh
```

For Codex CLI, if supported by your installed version, register that
absolute command with `codex mcp add heb-meal-planner -- /absolute/path/to/heb-meal-planner/scripts/meal-mcp.sh`.
Test the first read action with "Find the Cilantro-Lime Chicken Tacos recipe."
Do not add the key to the client's config or chat.

For Python-only local development (not a Docker host), create a virtualenv
and install requirements-private.txt. Run scripts/init-private.sh, load its
environment in the local shell, then start:

```bash
set -a; source .env.private; set +a
python -m uvicorn app.private.web:app --host 127.0.0.1 --port 8765 --no-access-log
# In another trusted shell after sourcing the same environment:
python -m app.mcp_server
# Or local-only Streamable HTTP transport:
python -m app.mcp_server --transport streamable-http
```

The HTTP MCP endpoint is http://127.0.0.1:8766/mcp and must remain private.
Do not add a public port forward or set the MCP host to 0.0.0.0.

## 3. ChatGPT connection using Secure MCP Tunnel

The supported private-network option is OpenAI Secure MCP Tunnel, subject to
your account/workspace eligibility. Follow the live official setup guide:
https://developers.openai.com/api/docs/guides/secure-mcp-tunnels

1. On the trusted host, install the official tunnel-client release and check
   `tunnel-client help quickstart`.
2. In OpenAI Platform, create a tunnel associated with the intended ChatGPT
   workspace, not just the Platform organization. Use an appropriately scoped
   runtime key; keep literal credentials out of shell history and chat.
3. Configure a local stdio profile using the command from step 2. Follow the
   current CLI help; the documented shape is:
   ```bash
   tunnel-client init --sample sample_mcp_stdio_local --profile heb-meals \
     --tunnel-id YOUR_TUNNEL_ID \
     --mcp-command "/absolute/path/to/heb-meal-planner/scripts/meal-mcp.sh"
   tunnel-client doctor --profile heb-meals --explain
   tunnel-client run --profile heb-meals
   ```
4. With the tunnel healthy, visit ChatGPT Plugins, choose **Add custom MCP
   server**, select **Tunnel**, select that tunnel, and configure the appropriate
   authentication and access. Treat the authenticated, user-specific tunnel as
   the access boundary; do not share the plugin or enable unauthenticated public
   access. Review the tool list, add the plugin to a new chat, and verify a read.
5. Test with a **preview** (no write). Save a real plan only with the user's
   request. Confirm it appears at the private dashboard. Record food only after
   the user reports eating it, then verify it appears in the food log. Never
   use production records for synthetic tests.

See https://developers.openai.com/plugins/deploy/connect-chatgpt for the live
custom-plugin connection workflow. If your ChatGPT account cannot add a custom
MCP server, the private web app and local MCP client still work; don't expose a
private food log just to work around an account restriction.

## MCP tool inventory

| Tool | Purpose |
|---|---|
| find_recipes | Filter the 175-recipe catalogue |
| get_recipe | Ingredients, cooking steps and nutrition estimates |
| preview_meal_plan | Generate without saving |
| save_meal_plan | Persist the selected plan, schedule and shopping list |
| list_meal_plans | Find previously saved plans |
| get_meal_plan | Read complete saved plan |
| record_food_eaten | Record an explicitly reported meal, date, slot and servings |
| get_food_history | Read actual logged foods and nutrition estimates |
| compare_plan_to_food_log | Match planned recipe IDs to logged meals by date and slot |

Write tools require a unique request_id (e.g. a UUID) for safe retry. Reusing
the same request_id with different details is a conflict. Plan and food log
writes are separate actions. Future food logs are rejected; unlogged meals are
unknown, not automatically skipped or eaten. Nutrition and H-E-B prices are
approximate; missing custom-food nutrients are identified and totals may
underestimate actual intake. Verify product labels and checkout totals.
No clinical data is automatically copied from Health and no grocery order or
payment is placed.

## Implementation notes and rollback

The checked-in Python source was older than the bundled Pages app. This
integration restores the 175-recipe planner, nutrition and report Python
modules from the repository's own docs/app/demo/py.zip. The original legacy API
and public demo are unchanged; historical public-demo memory cannot be
recovered. The private deployment intentionally serves the **existing committed
compiled frontend**, not a new export from older frontend source. Reconcile
that source before regenerating the Pages assets or changing the bundled UI.

To stop the private service without erasing data:

```bash
docker compose --env-file .env.private -f compose.private.yml down
```

Stop the tunnel client and remove the local/custom plugin connection when
not needed. Back up the encrypted DB and key before upgrading. Test restoring
them together on a separate trusted host before relying on the backup.

## Verification

Run `python -m pip install -r requirements.txt` and `python -m pytest -q`.
Tests use temporary encryption keys and synthetic entries only. The MCP test
launches the actual stdio server and verifies a plan and food-log entry are
visible via the private HTTP API. Docker and tunnel readiness still must be
verified on the real host before using the deployment for personal data.
