const dispatchUrl =
  "https://api.github.com/repos/Vigggy/pac-occupancy/actions/workflows/pac-occupancy.yml/dispatches";

export default {
  async scheduled(event, env) {
    const scheduled_at = new Date(event.scheduledTime).toISOString();
    try {
      if (!env.GITHUB_DISPATCH_TOKEN) {
        throw new Error("GITHUB_DISPATCH_TOKEN is missing");
      }

      const response = await fetch(dispatchUrl, {
        method: "POST",
        headers: {
          Accept: "application/vnd.github+json",
          Authorization: `Bearer ${env.GITHUB_DISPATCH_TOKEN}`,
          "Content-Type": "application/json",
          "User-Agent": "pac-occupancy-scheduler",
          "X-GitHub-Api-Version": "2026-03-10",
        },
        body: JSON.stringify({ ref: "main", inputs: { collect: "true" } }),
        redirect: "manual",
        signal: AbortSignal.timeout(15_000),
      }).catch(() => {
        throw new Error("Unable to reach the GitHub dispatch endpoint");
      });

      if (response.status !== 200) {
        throw new Error(`GitHub dispatch returned HTTP ${response.status}`);
      }

      const run = await response.json().catch(() => null);
      if (!Number.isSafeInteger(run?.workflow_run_id) || run.workflow_run_id <= 0) {
        throw new Error("GitHub dispatch response has no valid workflow run ID");
      }

      console.log({ event: "pac_dispatch", scheduled_at, run_id: run.workflow_run_id });
    } catch (error) {
      console.error({ event: "pac_dispatch_failed", scheduled_at, reason: error.message });
      throw error;
    }
  },
};
