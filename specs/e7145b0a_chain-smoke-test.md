# Plan: Create requests/chain_smoke_test.txt

## Goal

Create a single file with one line of content. No other changes.

## Steps

1. **Create** `requests/chain_smoke_test.txt` containing exactly:
   ```
   adw_plan_build_test smoke test
   ```
2. **Verify** the file exists and contains only that one line (no trailing blank lines, no extra content).

## Verification

- `cat requests/chain_smoke_test.txt` should output exactly: `adw_plan_build_test smoke test`
- `wc -l requests/chain_smoke_test.txt` should report `1`
