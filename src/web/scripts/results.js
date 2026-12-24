import { createLoadingIndicator, setSummary } from "./ui.js";
import { createShareButton } from "./sharing.js";
import { formatNiceDate } from "./utils.js";
import { logTicketClick } from "./tracking.js";

const SVG_NAMESPACE = "http://www.w3.org/2000/svg";
const ICON_FILM = [
  [
    "rect",
    {
      height: "16",
      rx: "2",
      width: "18",
      x: "3",
      y: "4",
    },
  ],
  [
    "path",
    {
      d: "M7 4v16M17 4v16M3 9h4M3 14h4M17 9h4M17 14h4",
    },
  ],
];
const ICON_CALENDAR = [
  [
    "rect",
    {
      height: "16",
      rx: "2",
      width: "18",
      x: "3",
      y: "4.5",
    },
  ],
  [
    "path",
    {
      d: "M3 9h18M8 2.5v4M16 2.5v4",
    },
  ],
];
const ACCESSIBLE_SEAT_TYPES = new Set(["wheelchair", "companion"]);

function createLegendItem(label, className) {
  const item = document.createElement("span");

  item.className = "legend-item";
  const swatch = document.createElement("span");

  swatch.className = "legend-swatch";
  if (className) {
    swatch.classList.add(className);
  }

  item.append(swatch, document.createTextNode(label));
  return item;
}

function renderRealSeatMap(seatMap, accessibleSeatsExcluded) {
  const layout = seatMap.layout;
  const hasBackground = Boolean(layout.backgroundSvg);

  const wrapper = document.createElement("div");

  wrapper.className = "real-seat-map";
  const title = document.createElement("div");

  title.className = "real-seat-map-title";
  const titleLabel = document.createElement("span");

  titleLabel.textContent = "Live Fandango seat map";
  const titleCount = document.createElement("span");

  titleCount.textContent = `${seatMap.availableSeatCount} available / ${seatMap.totalSeatCount} total`;
  title.append(titleLabel, titleCount);
  wrapper.append(title);

  if (!hasBackground) {
    const screen = document.createElement("div");

    screen.className = "real-screen";
    screen.title = "Screen";
    screen.textContent = "SCREEN";
    wrapper.append(screen);
  }

  const stage = document.createElement("div");

  stage.className = "real-seat-map-stage";
  if (hasBackground) {
    stage.classList.add("has-background");
  }

  const { width, height } = layout;

  stage.style.aspectRatio = `${width} / ${height}`;
  stage.style.minHeight = "150px";
  if (hasBackground) {
    const background = document.createElement("img");

    background.className = "real-seat-map-background";
    background.alt = "";
    background.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(layout.backgroundSvg)}`;
    stage.append(background);
  }

  layout.seats.forEach((seat) => {
    const node = document.createElement("span");
    const isAvailable = seat.status === "A";
    let accessibilityType = "";

    if (ACCESSIBLE_SEAT_TYPES.has(seat.type)) {
      accessibilityType = seat.type;
    }

    const isExcluded = isAvailable && accessibilityType && accessibleSeatsExcluded;
    const isSelectable = isAvailable && !isExcluded;

    node.className = isSelectable ? "real-seat available" : "real-seat unavailable";
    if (accessibilityType) {
      node.classList.add("accessible");
    }

    if (seat.matched) {
      node.classList.add("matched");
    }

    const titleParts = [seat.id || "Seat"];

    titleParts.push(isAvailable ? "available" : "unavailable");
    if (accessibilityType) {
      titleParts.push(accessibilityType);
    }

    if (isExcluded) {
      titleParts.push("excluded by filter");
    }

    node.title = titleParts.join(" - ");
    node.style.left = `${(seat.x / width) * 100}%`;
    node.style.top = `${(seat.y / height) * 100}%`;
    node.style.width = `${(Math.max(seat.width, 1) / width) * 100}%`;
    node.style.height = `${(Math.max(seat.height, 1) / height) * 100}%`;
    stage.append(node);
  });
  wrapper.append(stage);

  const legend = document.createElement("div");

  legend.className = "seat-map-legend";
  legend.append(createLegendItem("Available", ""));
  if (!accessibleSeatsExcluded) {
    legend.append(createLegendItem("Accessible", "accessible"));
  }

  const unavailableLabel = accessibleSeatsExcluded ? "Unavailable / excluded" : "Unavailable";

  legend.append(
    createLegendItem(unavailableLabel, "unavailable"),
    createLegendItem("Matches", "matched"),
  );
  wrapper.append(legend);
  return wrapper;
}

function createIcon(definition) {
  const svg = document.createElementNS(SVG_NAMESPACE, "svg");

  Object.entries({
    fill: "none",
    stroke: "currentColor",
    "stroke-linecap": "round",
    "stroke-linejoin": "round",
    "stroke-width": "2",
    viewBox: "0 0 24 24",
  }).forEach(([name, value]) => svg.setAttribute(name, value));
  definition.forEach(([tagName, attributes]) => {
    const child = document.createElementNS(SVG_NAMESPACE, tagName);

    Object.entries(attributes).forEach(([name, value]) => child.setAttribute(name, value));
    svg.append(child);
  });
  return svg;
}

function makeTag(text, iconDefinition) {
  const tag = document.createElement("span");

  tag.className = "tag";
  const icon = document.createElement("span");

  icon.className = "tag-icon";
  icon.append(createIcon(iconDefinition));
  tag.append(icon);
  tag.append(document.createTextNode(text));
  return tag;
}

function pluralSuffix(count) {
  return count === 1 ? "" : "s";
}

function formatResultsSummary(data, shared) {
  const matches = data.matches;

  if (shared) {
    if (matches[0].seatMap.bestGroup.length === 0) {
      return "No seats currently match the shared seat preferences.";
    }

    return "Live seat availability for this shared showtime.";
  }

  const showingStart = (data.page - 1) * data.pageSize + 1;
  const showingEnd = showingStart + matches.length - 1;
  const pageText = `Showing ${showingStart}-${showingEnd} matching showtime${pluralSuffix(matches.length)}`;
  const incomplete = data.failedSeatMaps > 0;
  const capped = Boolean(data.capped);

  if (capped && incomplete) {
    return `${pageText} - checked the first ${data.checkedSeatMaps} of ${data.checkedShowtimes} candidate showtimes (${data.failedSeatMaps} could not be checked). Retry or narrow dates, times, radius, or theatres to check the rest.`;
  }

  if (capped) {
    return `${pageText} - checked the first ${data.checkedSeatMaps} of ${data.checkedShowtimes} candidate showtimes. Narrow dates, times, radius, or theatres to check the rest.`;
  }

  if (incomplete) {
    return `${pageText}. Results are incomplete: ${data.failedSeatMaps} seat map${pluralSuffix(data.failedSeatMaps)} could not be checked. Please retry the search.`;
  }

  return `${pageText} - checked ${data.checkedSeatMaps} seat map${pluralSuffix(data.checkedSeatMaps)} from ${data.checkedShowtimes} candidate showtime${pluralSuffix(data.checkedShowtimes)}.`;
}

export function createResultsView({ results, summary, resultsToolbar, pagination, onPageChange }) {
  let lastPaginationData = null;

  function beginReorder() {
    results.style.minHeight = `${Math.ceil(results.getBoundingClientRect().height)}px`;
    results.classList.add("is-reordering");
  }

  function endReorder() {
    results.classList.remove("is-reordering");
    results.style.removeProperty("min-height");
  }

  function renderPagination(data) {
    lastPaginationData = data;
    pagination.classList.remove("is-loading", "has-error");
    pagination.removeAttribute("aria-busy");
    const hasPrevious = data.hasPreviousPage;
    const hasNext = data.hasNextPage;

    if (!hasPrevious && !hasNext) {
      pagination.hidden = true;
      pagination.replaceChildren();
      return;
    }

    pagination.hidden = false;
    pagination.replaceChildren();
    const previous = document.createElement("button");

    previous.type = "button";
    previous.className = "btn-small";
    previous.textContent = "Previous";
    previous.setAttribute("aria-label", "Previous page of results");
    previous.disabled = !hasPrevious;
    previous.addEventListener("click", () => onPageChange(data.page - 1));

    const label = document.createElement("span");

    label.className = "pagination-label";
    label.setAttribute("role", "status");
    label.textContent = `Page ${data.page}`;

    const next = document.createElement("button");

    next.type = "button";
    next.className = "btn-small";
    next.textContent = "Next";
    next.setAttribute("aria-label", "Next page of results");
    next.disabled = !hasNext;
    next.addEventListener("click", () => onPageChange(data.page + 1));
    pagination.append(previous, label, next);
  }

  function setPageLoading() {
    pagination.classList.add("is-loading");
    pagination.classList.remove("has-error");
    pagination.setAttribute("aria-busy", "true");
    pagination
      .querySelector(".pagination-label")
      .prepend(...createLoadingIndicator("Loading results. "));
    pagination.querySelectorAll("button").forEach((button) => {
      button.disabled = true;
    });
  }

  function lockPagination() {
    pagination.querySelectorAll("button").forEach((button) => {
      button.disabled = true;
    });
  }

  function endPageLoading(errorMessage) {
    if (lastPaginationData) {
      renderPagination(lastPaginationData);
    }

    if (!errorMessage) {
      return;
    }

    pagination.classList.add("has-error");
    const label = pagination.querySelector(".pagination-label");

    label.textContent = errorMessage;
  }

  function render(data, { isUpdate, searchUrl, shared }) {
    const matches = data.matches;

    results.replaceChildren();
    const incomplete = data.failedSeatMaps > 0;
    const capped = Boolean(data.capped);

    resultsToolbar.hidden = shared || matches.length === 0;
    renderPagination(data);

    if (matches.length === 0) {
      setSummary(summary, "", true);
      const hint = document.createElement("div");

      hint.className = "empty-state";
      hint.setAttribute("role", "status");
      const title = document.createElement("strong");

      title.textContent = "No matching showtimes";
      const hintText = document.createElement("p");

      hintText.textContent = "Try widening the time range, seat area, or dates.";
      if (incomplete && capped) {
        title.textContent = "Search incomplete";
        hintText.textContent = `Checked the first ${data.checkedSeatMaps} of ${data.checkedShowtimes} candidate showtimes, and ${data.failedSeatMaps} seat map${pluralSuffix(data.failedSeatMaps)} could not be checked. Retry or narrow your dates, times, radius, or theatres.`;
      } else if (incomplete) {
        title.textContent = "Search incomplete";
        hintText.textContent =
          "Some seat availability could not be checked. Retry before changing your preferences.";
      } else if (capped) {
        title.textContent = `No matches in the first ${data.checkedSeatMaps} showtimes`;
        hintText.textContent = `Checked the first ${data.checkedSeatMaps} of ${data.checkedShowtimes} candidate showtimes without finding seats. Narrow your dates, times, radius, or theatres to check the rest.`;
      }

      hint.append(title, hintText);
      results.append(hint);
      return;
    }

    setSummary(summary, formatResultsSummary(data, shared), false);

    matches.forEach((match, index) => {
      const item = document.createElement("article");

      item.className = "result";
      item.dataset.showtime = match.showtimeHashCode;
      if (isUpdate) {
        item.classList.add("result-update");
      }

      item.setAttribute(
        "aria-label",
        `${match.movieTitle} at ${match.theatre.name}, ${formatNiceDate(match.date)} ${match.displayTime}`,
      );
      if (!isUpdate) {
        item.style.animationDelay = `${Math.min(index, 5) * 80}ms`;
      }

      const body = document.createElement("div");

      body.className = "result-body";

      if (match.poster) {
        const poster = document.createElement("img");

        poster.className = "result-poster";
        poster.src = match.poster;
        poster.alt = `${match.movieTitle} poster`;
        poster.loading = "lazy";
        poster.addEventListener("error", () => poster.remove());
        body.append(poster);
      }

      const details = document.createElement("div");

      details.className = "result-details";
      const top = document.createElement("div");

      top.className = "result-top";
      const title = document.createElement("h2");

      title.className = "result-title";
      title.textContent = match.theatre.name;
      top.append(title);
      if (Number.isFinite(match.theatre.distanceMiles)) {
        const distance = document.createElement("span");

        distance.className = "result-distance";
        distance.textContent = `${match.theatre.distanceMiles.toFixed(1)} mi`;
        top.append(distance);
      }

      details.append(top);

      if (match.theatre.address) {
        const address = document.createElement("p");

        address.className = "result-addr";
        address.textContent = match.theatre.address;
        details.append(address);
      }

      const movie = document.createElement("p");

      movie.className = "result-movie";
      movie.textContent = match.movieTitle;
      details.append(movie);
      const submetaParts = [match.rating, match.runtime, match.genres.join(", ")].filter(Boolean);

      if (submetaParts.length > 0) {
        const submeta = document.createElement("p");

        submeta.className = "result-submeta";
        submeta.textContent = submetaParts.join("  ·  ");
        details.append(submeta);
      }

      const meta = document.createElement("div");

      meta.className = "result-meta";
      meta.append(makeTag(match.format, ICON_FILM));
      meta.append(makeTag(`${formatNiceDate(match.date)} · ${match.displayTime}`, ICON_CALENDAR));
      details.append(meta);
      body.append(details);
      item.append(body);

      if (match.amenities) {
        const amenities = document.createElement("p");

        amenities.className = "result-amenities";
        amenities.textContent = match.amenities;
        item.append(amenities);
      }

      item.append(renderRealSeatMap(match.seatMap, data.accessibleSeatsExcluded));
      const actions = document.createElement("div");

      actions.className = "result-actions";
      if (match.ticketUrl) {
        const link = document.createElement("a");

        link.className = "buy-btn";
        link.href = match.ticketUrl;
        link.textContent = "Get tickets";
        link.target = "_blank";
        link.rel = "noreferrer";
        link.addEventListener("click", logTicketClick);
        actions.append(link);
      }

      actions.append(createShareButton(searchUrl, match));
      item.append(actions);
      results.append(item);
    });
  }

  function renderError(message) {
    results.replaceChildren();
    pagination.replaceChildren();
    lastPaginationData = null;
    resultsToolbar.hidden = true;
    setSummary(summary, message, true);
  }

  function focusShowtime(showtime) {
    const card = [...results.querySelectorAll(".result")].find(
      (item) => item.dataset.showtime === showtime,
    );

    card.tabIndex = -1;
    card.focus({
      preventScroll: true,
    });
    card.scrollIntoView({
      behavior: "instant",
      block: "start",
    });
    card.classList.add("shared-showtime");
    globalThis.setTimeout(() => card.classList.remove("shared-showtime"), 2500);
  }

  function updateSummary(data) {
    if (data.matches.length === 0) {
      return;
    }

    setSummary(summary, formatResultsSummary(data, false), false);
  }

  return {
    beginReorder: beginReorder,
    endPageLoading: endPageLoading,
    endReorder: endReorder,
    focusShowtime: focusShowtime,
    lockPagination: lockPagination,
    render: render,
    renderError: renderError,
    setPageLoading: setPageLoading,
    updateSummary: updateSummary,
  };
}
