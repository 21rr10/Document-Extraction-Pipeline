# Day-2 Operations & Disaster Recovery Runbook

## 1. Routine Health Checks
```bash
# Verify golden dataset checksums, PII flags, schemas, and math invariants
uv run docpipe dataset verify --manifest datasets/manifest.json

# Check document run counts and operational KPIs
uv run docpipe status --db data/docpipe.db
uv run docpipe stats --db data/docpipe.db

# Verify SQLite integrity
uv run docpipe db verify --db data/docpipe.db
```

## 2. Online Backup & Restore
```bash
# Crash-safe snapshot while WAL database is active
uv run docpipe db backup --source data/docpipe.db --target data/backups/docpipe_$(date +%Y%m%d).db
uv run docpipe db verify --db data/backups/docpipe_$(date +%Y%m%d).db
```

## 3. Rotating `GEMINI_API_KEY`
1. Create a new key in Google AI Studio.
2. Update `GEMINI_API_KEY` in your local `.env` (never commit `.env`).
3. Restart running services (`docker compose restart api`).
4. Revoke the old key in Google AI Studio.

## 4. API Spend Modes
- **Mode A (default, `$0`):** `DOCPIPE_BILLING_MODE=free_tier`, `DOCPIPE_MAX_MONTHLY_USD=0.00`. `TIER_3` is blocked pre-flight by `BudgetGuard`.
- **Mode B (AI Pro `$10/mo` credits):** Link Cloud Billing on your primary AI Pro account, set `DOCPIPE_BILLING_MODE=ai_pro_credits` and `DOCPIPE_MAX_MONTHLY_USD=9.00` (leaves `$1` buffer below the `$10` monthly credit grant).
