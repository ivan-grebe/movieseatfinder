import {
  narrowedResults,
  pageOf,
  resortedResults,
  streamSearch,
} from "../../src/web/scripts/result-stream.js";
import assert from "node:assert/strict";
import test from "node:test";

function abortableFetch(_url, { signal }) {
  return new Promise((_resolve, reject) => {
    signal.addEventListener("abort", () => reject(signal.reason), { once: true });
  });
}

function startSearch(params = new URLSearchParams(), sort = "earliest") {
  return streamSearch(params, sort);
}

function makeMatch(
  id,
  { date = "2026-07-20", distance = 2, format = "IMAX", theatre = "Alpha", time = "19:00" } = {},
) {
  return {
    date: date,
    format: format,
    showtimeHashCode: id,
    theatre: {
      distanceMiles: distance,
      name: theatre,
    },
    time: time,
  };
}

function splitNdjsonResponse(events) {
  const payload = `${events.map((event) => JSON.stringify(event)).join("\n")}\n`;
  const midpoint = Math.floor(payload.length / 2);
  const encoder = new TextEncoder();
  const chunks = [
    encoder.encode(payload.slice(0, midpoint)),
    encoder.encode(payload.slice(midpoint)),
  ];
  let index = 0;

  return new Response(
    new ReadableStream({
      pull(controller) {
        if (index < chunks.length) {
          controller.enqueue(chunks[index]);
          index += 1;
        } else {
          controller.close();
        }
      },
    }),
  );
}

async function completedStream(t, matches, params) {
  const events = [
    {
      accessibleSeatsExcluded: true,
      checkedShowtimes: matches.length,
      type: "start",
      zipCode: "10001",
    },
    ...matches.map((match, index) => ({
      checkedSeatMaps: index + 1,
      failedSeatMaps: 0,
      match: match,
      type: "match",
    })),
    { checkedSeatMaps: matches.length, complete: true, failedSeatMaps: 0, type: "done" },
  ];

  t.mock.method(globalThis, "fetch", () => Promise.resolve(splitNdjsonResponse(events)));
  const results = startSearch(params, "earliest");

  await results.until(() => false);
  return results;
}

test("cancelling before a response rejects existing and future waiters", async (t) => {
  t.mock.method(globalThis, "fetch", abortableFetch);
  const results = startSearch();
  const first = assert.rejects(
    results.until(() => false),
    { name: "AbortError" },
  );
  const second = assert.rejects(
    results.until(() => false),
    { name: "AbortError" },
  );

  results.abort();
  results.abort();
  assert.equal(results.state, "cancelled");
  await Promise.all([first, second]);
  await assert.rejects(
    results.until(() => true),
    { name: "AbortError" },
  );
});

test("cancelling while reading the body rejects a pending page wait", async (t) => {
  const started = Promise.withResolvers();

  t.mock.method(globalThis, "fetch", (_url, { signal }) => {
    const body = new ReadableStream({
      pull() {
        started.resolve();
      },
      start(controller) {
        signal.addEventListener("abort", () => controller.error(signal.reason), { once: true });
      },
    });

    return Promise.resolve(new Response(body));
  });
  const results = startSearch();
  const pending = assert.rejects(
    results.until((current) => current.matches.length > 20),
    { name: "AbortError" },
  );

  await started.promise;
  results.abort();
  await pending;
  assert.equal(results.state, "cancelled");
});

test("a late response cannot revive a cancelled search", async (t) => {
  const response = Promise.withResolvers();

  t.mock.method(globalThis, "fetch", () => response.promise);
  const results = startSearch();

  results.abort();
  response.resolve(new Response(`${JSON.stringify({ complete: true, type: "done" })}\n`));
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(results.state, "cancelled");
  await assert.rejects(
    results.until(() => false),
    { name: "AbortError" },
  );
});

for (const complete of [true, false]) {
  test(`aborting preserves a ${complete ? "complete" : "capped"} search`, async (t) => {
    t.mock.method(globalThis, "fetch", () =>
      Promise.resolve(new Response(`${JSON.stringify({ complete, type: "done" })}\n`)),
    );
    const results = startSearch();

    await results.until(() => false);
    results.abort();
    assert.equal(results.state, complete ? "complete" : "capped");
    assert.equal(await results.until(() => false), results);
  });
}

test("aborting a failed search preserves the original error", async (t) => {
  const error = new TypeError("Network failure");

  t.mock.method(globalThis, "fetch", () => Promise.reject(error));
  const results = startSearch();

  await assert.rejects(
    results.until(() => false),
    error,
  );
  results.abort();
  assert.equal(results.state, "failed");
  await assert.rejects(
    results.until(() => false),
    error,
  );
});

test("streams split NDJSON chunks into ordered matches", async (t) => {
  const first = makeMatch("early-far", {
    distance: 8,
    format: "IMAX",
    theatre: "Beta",
    time: "14:00",
  });
  const second = makeMatch("late-near", {
    distance: 1,
    format: "Dolby Cinema",
    theatre: "Alpha",
    time: "21:00",
  });
  const results = await completedStream(t, [first, second], new URLSearchParams());

  assert.equal(results.state, "complete");
  assert.deepEqual(
    results.matches.map((match) => match.showtimeHashCode),
    ["early-far", "late-near"],
  );
});

test("resorts, narrows, and pages a complete search", async (t) => {
  const params = new URLSearchParams({
    endTime: "23:59",
    format: "any",
    movie: "Test",
    radius: "25",
    startTime: "00:00",
    zip: "10001",
  });
  const first = makeMatch("early-far", {
    distance: 8,
    format: "IMAX",
    theatre: "Beta",
    time: "14:00",
  });
  const second = makeMatch("late-near", {
    distance: 1,
    format: "Dolby Cinema",
    theatre: "Alpha",
    time: "21:00",
  });
  const results = await completedStream(t, [first, second], params);
  const nearest = resortedResults(results, "nearest");

  assert.deepEqual(
    nearest.matches.map((match) => match.showtimeHashCode),
    ["late-near", "early-far"],
  );

  const page1 = pageOf(nearest, 1, 1);
  const page2 = pageOf(nearest, 2, 1);

  assert.equal(page1.capped, false);
  assert.equal(page1.complete, true);
  assert.equal(page1.hasPreviousPage, false);
  assert.equal(page1.hasNextPage, true);
  assert.equal(page1.matches[0].showtimeHashCode, "late-near");
  assert.equal(page2.hasPreviousPage, true);
  assert.equal(page2.hasNextPage, false);
  assert.equal(page2.matches[0].showtimeHashCode, "early-far");

  const narrower = new URLSearchParams(params);

  narrower.set("format", "IMAX");
  narrower.set("endTime", "18:00");
  const filtered = narrowedResults(results, narrower);

  assert.deepEqual(
    filtered.matches.map((match) => match.showtimeHashCode),
    ["early-far"],
  );
  assert.equal(narrowedResults(results, new URLSearchParams(params)), null);
});

test("capped streams report capped=true and incomplete streams skip local reuse", async (t) => {
  const params = new URLSearchParams({
    endTime: "23:59",
    format: "any",
    movie: "Test",
    radius: "25",
    startTime: "00:00",
    zip: "10001",
  });
  const first = makeMatch("m1", { format: "IMAX", time: "14:00" });

  t.mock.method(globalThis, "fetch", () =>
    Promise.resolve(
      splitNdjsonResponse([
        { accessibleSeatsExcluded: true, checkedShowtimes: 200, type: "start", zipCode: "10001" },
        { checkedSeatMaps: 1, failedSeatMaps: 0, match: first, type: "match" },
        { checkedSeatMaps: 150, complete: false, failedSeatMaps: 0, type: "done" },
      ]),
    ),
  );
  const capped = startSearch(params, "earliest");

  await capped.until(() => false);
  const page = pageOf(capped, 1, 20);

  assert.equal(page.capped, true);
  assert.equal(page.complete, false);
  assert.equal(resortedResults(capped, "nearest"), null);

  t.mock.method(globalThis, "fetch", () =>
    Promise.resolve(
      splitNdjsonResponse([
        { accessibleSeatsExcluded: true, checkedShowtimes: 2, type: "start", zipCode: "10001" },
        { checkedSeatMaps: 1, failedSeatMaps: 0, match: first, type: "match" },
        { checkedSeatMaps: 2, complete: true, failedSeatMaps: 1, type: "done" },
      ]),
    ),
  );
  const incomplete = startSearch(params, "earliest");

  await incomplete.until(() => false);
  const narrower = new URLSearchParams(params);

  narrower.set("format", "IMAX");
  assert.equal(resortedResults(incomplete, "nearest"), null);
  assert.equal(narrowedResults(incomplete, narrower), null);
});

test("flushes final NDJSON event without a trailing newline and fails when every seat map fails", async (t) => {
  t.mock.method(globalThis, "fetch", () =>
    Promise.resolve(
      new Response(
        JSON.stringify({ checkedSeatMaps: 0, complete: true, failedSeatMaps: 0, type: "done" }),
      ),
    ),
  );
  const noNewline = startSearch();

  await noNewline.until(() => false);
  assert.equal(noNewline.state, "complete");

  t.mock.method(globalThis, "fetch", () =>
    Promise.resolve(
      splitNdjsonResponse([
        { accessibleSeatsExcluded: true, checkedShowtimes: 2, type: "start", zipCode: "10001" },
        { checkedSeatMaps: 2, complete: true, failedSeatMaps: 2, type: "done" },
      ]),
    ),
  );
  const allFailed = startSearch();

  await assert.rejects(
    allFailed.until(() => false),
    /Seat availability could not be checked/u,
  );
});
