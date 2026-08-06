# Plan: Create chain smoke test 2 marker file

## Goal

Create a single new file with one line of content. No other files are touched.

## Steps

1. **Create file** `requests/chain_smoke_test_2.txt` (relative to repo root `/home/sephirot/projects/local-llm-bench`).
2. **Write exactly one line** into it: `adw_plan_build_test smoke test 2`
   - No trailing newline beyond the single `\n` that terminates the line.
   - No extra whitespace, no BOM, no carriage returns.
3. **Verify** the file exists and contains exactly that content (one line).

## Verification

```bash
# File should exist and contain exactly one line:
cat requests/chain_smoke_test_2.txt
# Expected output:
# adw_plan_build_test smoke test 2

wc -l requests/chain_smoke_test_2.txt
# Expected: 1 line
```
