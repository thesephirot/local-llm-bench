# Plan: Create `requests/chain_smoke_test_3.txt`

## Goal

Create a single new file with exactly one line of content. No other files are touched.

## Steps

1. **Create the file** `requests/chain_smoke_test_3.txt` with exactly this content (one line, no trailing blank lines beyond the newline that terminates the line):
   ```
   adw_plan_build_test smoke test 3
   ```
2. **Verify** the file exists and contains only that single line.

## Verification

```bash
# File should exist
test -f requests/chain_smoke_test_3.txt

# Should contain exactly one line
wc -l < requests/chain_smoke_test_3.txt  # expects 1

# Content check
cat requests/chain_smoke_test_3.txt       # expects: adw_plan_build_test smoke test 3
```
