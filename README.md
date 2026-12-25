# Binance-AI-Analyst

## External scan watchdog (Bothosting)

The optional `runner.py` process is a lightweight scheduler. It does **not** call Binance or perform market analysis; it only checks GitHub Actions and dispatches the existing `market-scan.yml` workflow if no main-branch scan has started for 8 minutes. GitHub Actions continues to run the actual scanner and send Telegram reports.

### Bothosting configuration

After this change is merged:

1. Set the deployment main file to `runner.py` (instead of `analyst.py`).
2. Add a secret environment variable named `GITHUB_TOKEN`. Create a GitHub fine-grained personal access token restricted to this repository, with **Actions: Read and write** permission. Do not paste the token into chat or commit it to the repository.
3. Optional variables:
   - `GITHUB_REPOSITORY` = `samvict/Binance-AI-Analyst`
   - `GITHUB_WORKFLOW_FILE` = `market-scan.yml`
   - `GITHUB_BRANCH` = `main`
   - `CHECK_INTERVAL_SECONDS` = `60`
   - `MAX_SCAN_AGE_SECONDS` = `480`
4. Restart/redeploy the Bothosting process and confirm logs show the watchdog started and reports recent or dispatched scans.

The GitHub token is only used to read workflow run status and dispatch the workflow. No Binance API keys or Binance account permissions are needed on Bothosting.

This is a recovery scheduler, not a hard real-time guarantee. GitHub may queue workflows, and Binance market-data availability still depends on the runner's permitted network access.
