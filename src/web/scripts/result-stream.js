// Streams /api/search/stream and serves later paging, sorting, and filtering locally when complete.

export const StreamState = Object.freeze({
  // Replaced by a newer search or sort before finishing; waiters reject with an AbortError.
  Cancelled: "cancelled",
  // Finished at the seat-map cap without reaching every showtime.
  Capped: "capped",
  Complete: "complete",
  Failed: "failed",
  Streaming: "streaming",
});

/*
 * Params a later search may narrow and still be answered locally; any other change to the
 * params needs a new search.
 */
const NARROWABLE_PARAMS = new Set([
  "endTime",
  "excludeTheatre",
  "format",
  "includeTheatre",
  "startTime",
]);

function chronology(match) {
  return Number(`${match.date.replaceAll("-", "")}${match.time.replace(":", "")}`);
}

/** The same order as the server's search_sort_key. */
function compareMatches(sort) {
  return (a, b) => {
    const byTime = chronology(a) - chronology(b);
    const byDistance = a.theatre.distanceMiles - b.theatre.distanceMiles;
    const byName = a.theatre.name.localeCompare(b.theatre.name);

    if (sort === "nearest") {
      return byDistance || byTime || byName;
    }

    if (sort === "latest") {
      return -byTime || byDistance || byName;
    }

    return byTime || byDistance || byName;
  };
}

function lowerNames(params, name) {
  return new Set(params.getAll(name).map((value) => value.toLowerCase()));
}

function theatreAllowed(params) {
  const included = lowerNames(params, "includeTheatre");
  const excluded = lowerNames(params, "excludeTheatre");

  return (name) => {
    const lower = name.toLowerCase();

    return (included.size === 0 || included.has(lower)) && !excluded.has(lower);
  };
}

/** Whether every theatre the new filter allows was also allowed by the old one. */
function theatresNarrowed(before, after) {
  const beforeIncluded = lowerNames(before, "includeTheatre");
  const afterIncluded = lowerNames(after, "includeTheatre");

  if (afterIncluded.size > 0) {
    const allowedBefore = theatreAllowed(before);

    return [...afterIncluded].every((name) => allowedBefore(name));
  }

  if (beforeIncluded.size > 0) {
    // "All except some" can't be checked against an include list without the full theatre list.
    return false;
  }

  const afterExcluded = lowerNames(after, "excludeTheatre");

  return [...lowerNames(before, "excludeTheatre")].every((name) => afterExcluded.has(name));
}

function formatsNarrowed(before, after) {
  if (before.get("format") === "any") {
    return true;
  }

  const allowed = new Set(before.get("format").split(","));

  return (
    after.get("format") !== "any" &&
    after
      .get("format")
      .split(",")
      .every((format) => allowed.has(format))
  );
}

function sameOtherParams(before, after) {
  const keys = new Set([...before.keys(), ...after.keys()]);

  return [...keys].every(
    (key) =>
      NARROWABLE_PARAMS.has(key) ||
      before.getAll(key).join("\u0000") === after.getAll(key).join("\u0000"),
  );
}

/** Clone results with overrides as an already-settled snapshot. */
function derived(results, overrides) {
  const finished = {
    ...results,
    ...overrides,
  };

  finished.until = () => Promise.resolve(finished);
  return finished;
}

/** Open a streamed search. Its state updates as events arrive; `until` waits on it. */
export function streamSearch(params, sort) {
  const controller = new AbortController();
  const waiters = new Set();
  const results = {
    abort: abort,
    accessibleSeatsExcluded: true,
    checkedSeatMaps: 0,
    checkedShowtimes: 0,
    error: null,
    failedSeatMaps: 0,
    matches: [],
    params: params,
    sort: sort,
    state: StreamState.Streaming,
    until: until,
    zipCode: "",
  };

  function notify() {
    waiters.forEach((waiter) => waiter());
  }

  function abort() {
    if (results.state !== StreamState.Streaming) {
      return;
    }

    results.error = new DOMException("Search cancelled", "AbortError");
    results.state = StreamState.Cancelled;
    controller.abort(results.error);
    notify();
  }

  /** Resolve once `condition(results)` holds or the stream ends; reject on a stream error. */
  function until(condition) {
    return new Promise((resolve, reject) => {
      function check() {
        if (results.state === StreamState.Failed || results.state === StreamState.Cancelled) {
          waiters.delete(check);
          reject(results.error);
        } else if (results.state !== StreamState.Streaming || condition(results)) {
          waiters.delete(check);
          resolve(results);
        }
      }

      waiters.add(check);
      check();
    });
  }

  function apply(event) {
    if (event.type === "start") {
      results.zipCode = event.zipCode;
      results.checkedShowtimes = event.checkedShowtimes;
      results.accessibleSeatsExcluded = event.accessibleSeatsExcluded;
    } else {
      results.checkedSeatMaps = event.checkedSeatMaps;
      results.failedSeatMaps = event.failedSeatMaps;
      if (event.type === "match") {
        results.matches.push(event.match);
      } else if (event.type === "done") {
        if (results.checkedSeatMaps > 0 && results.failedSeatMaps === results.checkedSeatMaps) {
          throw new Error("Seat availability could not be checked. Please try again.");
        }

        results.state = event.complete ? StreamState.Complete : StreamState.Capped;
      }
    }
  }

  async function read() {
    const query = new URLSearchParams(params);

    query.set("sort", sort);
    const response = await fetch(`/api/search/stream?${query}`, {
      signal: controller.signal,
    });

    controller.signal.throwIfAborted();

    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(data.error || "The search service is temporarily unavailable.");
    }

    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    let buffer = "";

    for (;;) {
      // Events must be applied in order, so each read waits for the previous one.
      // oxlint-disable-next-line no-await-in-loop
      const { done, value } = await reader.read();

      controller.signal.throwIfAborted();

      if (done) {
        break;
      }

      buffer += value;
      const lines = buffer.split("\n");

      buffer = lines.pop();
      lines.forEach((line) => {
        if (line.trim()) {
          apply(JSON.parse(line));
        }
      });
      notify();
    }

    if (buffer.trim()) {
      apply(JSON.parse(buffer));
      notify();
    }

    if (results.state === StreamState.Streaming) {
      throw new Error("The search stopped early. Please try again.");
    }
  }

  read().catch((error) => {
    if (results.state === StreamState.Cancelled) {
      return;
    }

    results.error = error;
    results.state = StreamState.Failed;
    notify();
  });
  return results;
}

export function resortedResults(results, sort) {
  if (results.state !== StreamState.Complete || results.failedSeatMaps > 0) {
    return null;
  }

  return derived(results, {
    matches: results.matches.toSorted(compareMatches(sort)),
    sort: sort,
  });
}

/** Narrow a complete result set locally, or return null. Identical params return null to refetch live availability. */
export function narrowedResults(results, params) {
  const before = results.params;

  if (
    results.state !== StreamState.Complete ||
    results.failedSeatMaps > 0 ||
    before.toString() === params.toString() ||
    !sameOtherParams(before, params) ||
    !theatresNarrowed(before, params) ||
    !formatsNarrowed(before, params) ||
    params.get("startTime") < before.get("startTime") ||
    params.get("endTime") > before.get("endTime")
  ) {
    return null;
  }

  const allowedTheatre = theatreAllowed(params);
  let formats = null;

  if (params.get("format") !== "any") {
    formats = new Set(params.get("format").split(","));
  }

  const startTime = params.get("startTime");
  const endTime = params.get("endTime");

  return derived(results, {
    matches: results.matches.filter(
      (match) =>
        allowedTheatre(match.theatre.name) &&
        (!formats || formats.has(match.format)) &&
        match.time >= startTime &&
        match.time <= endTime,
    ),
    params: params,
  });
}

/** One page in the shape /api/search returns. */
export function pageOf(results, page, pageSize) {
  const end = page * pageSize;

  return {
    accessibleSeatsExcluded: results.accessibleSeatsExcluded,
    capped: results.state === StreamState.Capped,
    checkedSeatMaps: results.checkedSeatMaps,
    checkedShowtimes: results.checkedShowtimes,
    complete: results.state === StreamState.Complete,
    failedSeatMaps: results.failedSeatMaps,
    hasNextPage: results.matches.length > end,
    hasPreviousPage: page > 1,
    matches: results.matches.slice(end - pageSize, end),
    page: page,
    pageSize: pageSize,
    zipCode: results.zipCode,
  };
}
