# Cloudflare timer

Cloudflare Workers Free can dispatch the PAC workflow every 15 minutes, including when the laptop is offline. The Worker calls GitHub once per tick. GitHub Actions collects the data and updates the charts.

## Setup and cutover

1. Sign in to the Cloudflare Free account and authorize Wrangler. Create a 90-day fine-grained [GitHub token](https://github.com/settings/personal-access-tokens/new) for `Vigggy/pac-occupancy` only, with **Actions: Read and write**.
2. From this directory, run `node --test worker.test.mjs` with Node.js 22 or newer. Run `npx wrangler deploy --dry-run` to validate the Cloudflare bundle.
3. Deploy a temporary copy of `wrangler.jsonc` from this directory with `triggers.crons` set to `[]`. In the resulting Worker, open **Settings → Variables and Secrets**, add `GITHUB_DISPATCH_TOKEN` as a **Secret**, and deploy the binding. Enter the token directly in Cloudflare.
4. Remove the native GitHub `schedule` event from [pac-occupancy.yml](../.github/workflows/pac-occupancy.yml) and its job condition from the default branch. Keep `workflow_dispatch` and the `PAC_COLLECTION_ENABLED` check. Deploy the checked-in Cloudflare configuration with `npx wrangler deploy`, which activates the timer. Propagation can take up to 15 minutes.

## Check collection

In Cloudflare, open **Observability** for `pac-occupancy-scheduler` and filter logs for `pac_dispatch` or `pac_dispatch_failed`. Match each successful event's `run_id` to the [GitHub Actions run](https://github.com/Vigggy/pac-occupancy/actions). Check the first four consecutive ticks for five CSV rows each. During PAC opening hours, eligible readings also appear in the heatmaps.

To pause scheduled dispatches, set `triggers.crons` to `[]` and deploy the configuration. For an immediate pause in collection, clear the `PAC_COLLECTION_ENABLED` repository variable. To get a one-off reading with collection enabled, use **Run workflow** on GitHub and select **Collect one live snapshot**.

Before the token expires, create a replacement with the same repository and permissions, replace the Worker secret, check the next tick, and revoke the old token. If deployment fails during the cutover, remove the Cloudflare trigger and restore the native GitHub cron until the Cloudflare issue is resolved.
