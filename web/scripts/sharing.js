import { strToU8, zlibSync } from "fflate";
import { formatNiceDate } from "./utils.js";

function base64Url(bytes) {
  return btoa(String.fromCharCode(...bytes))
    .replaceAll("+", "-")
    .replaceAll("/", "_")
    .replaceAll("=", "");
}

export function compactShareUrl(searchUrl, match) {
  const source = new URL(searchUrl);
  const params = new URLSearchParams({
    address: match.theatre.address,
    adjacentSeats: source.searchParams.get("adjacentSeats"),
    amenities: match.amenities,
    date: match.date,
    excludeAccessible: source.searchParams.get("excludeAccessible"),
    format: match.format,
    genres: match.genres.join(", "),
    movie: match.movieTitle,
    poster: match.poster,
    rating: match.rating,
    runtime: match.runtime,
    showtime: match.showtimeHashCode,
    theatre: match.theatre.name,
    ticket: match.ticketUrl,
    time: match.displayTime,
  });

  const seatGrid = source.searchParams.get("seatGrid");

  if (seatGrid) {
    const bitmap = new Uint8Array(29);

    for (const cell of seatGrid.split(",")) {
      const [row, column] = cell.split(":").map(Number);
      const index = row * 15 + column;

      bitmap[Math.floor(index / 8)] |= 1 << (index % 8);
    }

    params.set("seatGrid", base64Url(bitmap));
  }

  const compressed = zlibSync(strToU8(params.toString()), {
    level: 9,
  });
  const token = base64Url(compressed);

  return new URL(`/s/${token}`, source.origin).href;
}

function getSearchShareData(searchUrl, match) {
  const params = new URL(searchUrl).searchParams;
  const movie = match.movieTitle;
  const details = [];
  const seats = Number(params.get("adjacentSeats"));

  if (seats > 1) {
    details.push(`${seats} seats together`);
  } else {
    details.push("1 seat");
  }

  details.push(formatNiceDate(match.date), match.displayTime, match.format, match.theatre.name);
  return {
    text: [movie, details.join(" · ")].join("\n"),
    title: `${movie} — Movie Seat Finder`,
  };
}

export function createShareButton(searchUrl, match) {
  const mobile =
    /Android|iPhone|iPad|iPod/u.test(navigator.userAgent) ||
    (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  const shareMeta = getSearchShareData(searchUrl, match);
  const nativeShare =
    mobile &&
    Boolean(
      navigator.canShare?.({
        ...shareMeta,
        url: new URL("/s/", searchUrl).href,
      }),
    );
  let shareUrl = "";

  function getShareUrl() {
    if (!shareUrl) {
      shareUrl = compactShareUrl(searchUrl, match);
    }

    return shareUrl;
  }
  const button = document.createElement("button");

  button.type = "button";
  button.className = "buy-btn share-btn";
  const defaultLabel = nativeShare ? "Share showtime" : "Copy showtime link";
  const label = document.createElement("span");

  label.className = "share-label";
  label.textContent = defaultLabel;
  label.setAttribute("aria-hidden", "true");
  const feedback = document.createElement("span");

  feedback.className = "share-feedback";
  feedback.setAttribute("role", "status");
  feedback.setAttribute("aria-hidden", "true");
  button.append(label, feedback);
  button.setAttribute("aria-label", defaultLabel);
  let resetTimer = 0;

  function resetFeedback() {
    button.classList.remove("has-feedback");
    button.setAttribute("aria-label", defaultLabel);
    feedback.setAttribute("aria-hidden", "true");
    button.title = "";
  }

  function showFeedback(text, title) {
    feedback.textContent = text;
    feedback.setAttribute("aria-hidden", "false");
    button.classList.add("has-feedback");
    button.setAttribute("aria-label", text);
    button.title = title;
  }

  button.addEventListener("click", async () => {
    globalThis.clearTimeout(resetTimer);
    resetFeedback();
    button.disabled = true;
    try {
      if (nativeShare) {
        await navigator.share({
          ...shareMeta,
          url: getShareUrl(),
        });
      } else {
        await navigator.clipboard.writeText(getShareUrl());
        showFeedback("Copied!", "Showtime link copied to clipboard.");
        resetTimer = globalThis.setTimeout(resetFeedback, 2000);
      }
    } catch (error) {
      if (nativeShare) {
        if (error.name !== "AbortError") {
          showFeedback("Share failed — retry", "Could not open sharing. Click to try again.");
        }
      } else {
        showFeedback(
          "Copy failed — retry",
          "Could not copy the showtime link. Click to try again.",
        );
      }
    } finally {
      button.disabled = false;
    }
  });
  return button;
}
