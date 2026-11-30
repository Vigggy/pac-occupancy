import assert from "node:assert/strict";
import { test } from "node:test";
import worker from "./worker.mjs";

const scheduled_at = "2026-11-29T20:03:00.000Z";
const event = { scheduledTime: Date.parse(scheduled_at) };
const env = { GITHUB_DISPATCH_TOKEN: "mock-secret" };

test("a tick dispatches live collection and logs the GitHub run ID", async (t) => {
  const fetch = t.mock.method(globalThis, "fetch", async (url, options) => {
    assert.equal(
      url,
      "https://api.github.com/repos/Vigggy/pac-occupancy/actions/workflows/pac-occupancy.yml/dispatches",
    );
    assert.equal(options.method, "POST");
    assert.equal(options.headers.Authorization, "Bearer mock-secret");
    assert.equal(options.headers["X-GitHub-Api-Version"], "2026-03-10");
    assert.equal(options.redirect, "manual");
    assert.deepEqual(JSON.parse(options.body), { ref: "main", inputs: { collect: "true" } });
    return Response.json({ workflow_run_id: 123 });
  });
  const log = t.mock.method(console, "log", () => {});

  await worker.scheduled(event, env);

  assert.equal(fetch.mock.callCount(), 1);
  assert.deepEqual(log.mock.calls[0].arguments, [{ event: "pac_dispatch", scheduled_at, run_id: 123 }]);
});

for (const status of [302, 401, 403, 429, 500]) {
  test(`HTTP ${status} fails the tick without retrying or logging the response body`, async (t) => {
    const fetch = t.mock.method(globalThis, "fetch", async () => new Response("mock-secret", { status }));
    const log = t.mock.method(console, "error", () => {});

    await assert.rejects(worker.scheduled(event, env), { message: `GitHub dispatch returned HTTP ${status}` });

    assert.equal(fetch.mock.callCount(), 1);
    assert.deepEqual(log.mock.calls[0].arguments, [
      { event: "pac_dispatch_failed", scheduled_at, reason: `GitHub dispatch returned HTTP ${status}` },
    ]);
  });
}

test("a network failure omits the raw exception and does not retry", async (t) => {
  const fetch = t.mock.method(globalThis, "fetch", async () => {
    throw new Error("mock-secret");
  });
  const log = t.mock.method(console, "error", () => {});

  await assert.rejects(worker.scheduled(event, env), { message: "Unable to reach the GitHub dispatch endpoint" });
  assert.equal(fetch.mock.callCount(), 1);
  assert.match(JSON.stringify(log.mock.calls[0].arguments), /Unable to reach/);
  assert.doesNotMatch(JSON.stringify(log.mock.calls[0].arguments), /mock-secret/);
});

test("a missing token fails before making a request", async (t) => {
  const fetch = t.mock.method(globalThis, "fetch", async () => assert.fail("unexpected fetch"));
  t.mock.method(console, "error", () => {});

  await assert.rejects(worker.scheduled(event, {}), { message: "GITHUB_DISPATCH_TOKEN is missing" });
  assert.equal(fetch.mock.callCount(), 0);
});

test("an invalid GitHub response fails without logging the body", async (t) => {
  t.mock.method(globalThis, "fetch", async () => new Response("mock-secret"));
  const log = t.mock.method(console, "error", () => {});

  await assert.rejects(worker.scheduled(event, env), { message: "GitHub dispatch response has no valid workflow run ID" });
  assert.doesNotMatch(JSON.stringify(log.mock.calls[0].arguments), /mock-secret/);
});
