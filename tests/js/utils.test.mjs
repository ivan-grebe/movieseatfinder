import { addDays, createRunGuard, getJson } from "../../src/web/scripts/utils.js";
import assert from "node:assert/strict";
import test from "node:test";

test("starting a run aborts the previous run's signal", () => {
  const guard = createRunGuard();
  const first = guard.start();
  const second = guard.start();

  assert.equal(first.aborted, true);
  assert.equal(second.aborted, false);
});

test("cancelling aborts the current run", () => {
  const guard = createRunGuard();
  const run = guard.start();

  guard.cancel();
  assert.equal(run.aborted, true);
});

test("addDays steps across month boundaries", () => {
  assert.equal(addDays("2026-07-30", 3), "2026-08-02");
});

test("getJson preserves AbortError instead of replacing it with a network error", async (t) => {
  const controller = new AbortController();

  t.mock.method(globalThis, "fetch", (_url, { signal }) => Promise.reject(signal.reason));
  controller.abort();
  await assert.rejects(getJson("/api/test", controller.signal), { name: "AbortError" });
});

test("getJson falls back to a friendly message when error JSON omits error text", async (t) => {
  t.mock.method(globalThis, "fetch", () =>
    Promise.resolve(new Response(JSON.stringify({}), { status: 500 })),
  );
  await assert.rejects(getJson("/api/test"), /search service returned an error/u);
});
