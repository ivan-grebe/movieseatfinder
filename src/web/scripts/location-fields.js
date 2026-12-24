import { addDays, todayString } from "./utils.js";
import { loadSavedLocation, saveLocation } from "./saved-location.js";
import { setStatus } from "./ui.js";

const MAX_DATE_RANGE_DAYS = 14;

export function createLocationFields({
  elements: {
    endDateInput,
    locationStatus,
    radiusInput,
    radiusStatus,
    startDateInput,
    useLocationButton,
    zipInput,
  },
  onCriteriaChange,
  onLocated,
  onLocationInvalidated,
}) {
  let preciseLocation = null;
  // Bumped when the user types a ZIP, so a location answer that arrives later is ignored.
  let locationRequest = 0;
  // Edited fields waiting to be saved once theatres load.
  const unsavedEdits = new Set();

  function hasValidZip() {
    return /^\d{5}$/u.test(zipInput.value.trim());
  }

  function hasSearchLocation() {
    return hasValidZip() || preciseLocation !== null;
  }

  function hasValidRadius() {
    const radius = Number(radiusInput.value);

    return radius >= 1 && radius <= 100;
  }

  function enforceRadius(report = false) {
    if (hasValidRadius()) {
      radiusInput.setCustomValidity("");
      setStatus(radiusStatus, "");
      return true;
    }

    radiusInput.setCustomValidity("Enter a radius between 1 and 100 miles.");
    setStatus(radiusStatus, "Use a radius from 1 to 100 miles.", "error");
    if (report) {
      radiusInput.reportValidity();
    }

    return false;
  }

  function hasSearchBasics() {
    return hasSearchLocation() && enforceRadius();
  }

  function validate() {
    if (!hasSearchLocation()) {
      zipInput.setCustomValidity("Enter a ZIP code or allow location access first.");
      zipInput.reportValidity();
      return false;
    }

    return enforceRadius(true);
  }

  function syncEndDateBounds() {
    const today = todayString();

    startDateInput.min = today;
    if (!startDateInput.value || startDateInput.value < today) {
      startDateInput.value = today;
    }

    endDateInput.min = startDateInput.value;
    endDateInput.max = addDays(startDateInput.value, MAX_DATE_RANGE_DAYS);
    if (!endDateInput.value || endDateInput.value < startDateInput.value) {
      endDateInput.value = startDateInput.value;
    }

    if (endDateInput.value > endDateInput.max) {
      endDateInput.value = endDateInput.max;
    }
  }

  function withCoordinates(params) {
    if (preciseLocation) {
      params.set("lat", preciseLocation.latitude);
      params.set("lon", preciseLocation.longitude);
    }

    return params;
  }

  function areaParams() {
    return withCoordinates(
      new URLSearchParams({
        radius: radiusInput.value,
        zip: zipInput.value.trim(),
      }),
    );
  }

  function criteriaParams() {
    return withCoordinates(
      new URLSearchParams({
        endDate: endDateInput.value,
        radius: radiusInput.value,
        startDate: startDateInput.value,
        zip: zipInput.value.trim(),
      }),
    );
  }

  function showError(message) {
    zipInput.setCustomValidity(message);
    setStatus(locationStatus, message, "error");
  }

  /** Clear location errors and save the validated ZIP/radius once theatres load. */
  function markResolved() {
    zipInput.setCustomValidity("");
    setStatus(locationStatus, preciseLocation ? "Using location" : "", "");

    const changes = {};

    if (unsavedEdits.has("zip") && hasValidZip()) {
      changes.zip = zipInput.value.trim();
    }

    if (unsavedEdits.has("radius") && hasValidRadius()) {
      changes.radius = Number(radiusInput.value);
    }

    unsavedEdits.clear();
    if (Object.keys(changes).length > 0) {
      saveLocation(changes);
    }
  }

  /** Fill the fields from saved values, then from the URL, so a link's own values win. */
  function restore(params) {
    const { radius, zip } = loadSavedLocation();

    zipInput.value = zip || zipInput.value;
    radiusInput.value = radius || radiusInput.value;
    Object.entries(inputsByParam).forEach(([name, input]) => {
      if (params.has(name)) {
        input.value = params.get(name);
      }
    });
  }

  function setDates(startDate, endDate) {
    startDateInput.value = startDate;
    endDateInput.value = endDate;
  }

  function requestLocation() {
    if (!navigator.geolocation) {
      setStatus(locationStatus, "Location unavailable — use ZIP.", "error");
      return;
    }

    const request = ++locationRequest;

    setStatus(locationStatus, "Requesting your location…", "loading");
    useLocationButton.disabled = true;
    navigator.geolocation.getCurrentPosition(
      (position) => {
        if (request !== locationRequest) {
          return;
        }

        preciseLocation = position.coords;
        zipInput.value = "";
        zipInput.setCustomValidity("");
        setStatus(locationStatus, "Using location", "");
        useLocationButton.disabled = false;
        onLocated();
      },
      () => {
        if (request !== locationRequest) {
          return;
        }

        preciseLocation = null;
        onLocationInvalidated();
        setStatus(locationStatus, "Location blocked — use ZIP.", "error");
        useLocationButton.disabled = false;
      },
      {
        enableHighAccuracy: true,
        maximumAge: 300_000,
        timeout: 10_000,
      },
    );
  }

  const inputsByParam = {
    endDate: endDateInput,
    radius: radiusInput,
    startDate: startDateInput,
    zip: zipInput,
  };

  const today = todayString();

  setDates(today, addDays(today, 7));

  useLocationButton.addEventListener("click", requestLocation);
  zipInput.addEventListener("input", () => {
    locationRequest += 1;
    useLocationButton.disabled = false;
    onLocationInvalidated();
    zipInput.setCustomValidity("");
    const zip = zipInput.value.trim();

    if (zip) {
      preciseLocation = null;
      if (/^\d{0,5}$/u.test(zip)) {
        setStatus(locationStatus, "");
      } else {
        setStatus(locationStatus, "Use a 5-digit US ZIP code.", "error");
      }
    } else if (!preciseLocation) {
      setStatus(locationStatus, "");
    }

    unsavedEdits.add("zip");
    onCriteriaChange();
  });
  radiusInput.addEventListener("input", () => {
    enforceRadius();
    unsavedEdits.add("radius");
    onCriteriaChange();
  });
  [startDateInput, endDateInput].forEach((input) =>
    input.addEventListener("change", () => {
      syncEndDateBounds();
      onCriteriaChange();
    }),
  );

  return {
    areaParams: areaParams,
    criteriaParams: criteriaParams,
    hasSearchBasics: hasSearchBasics,
    hasSearchLocation: hasSearchLocation,
    hasValidRadius: hasValidRadius,
    markResolved: markResolved,
    restore: restore,
    setDates: setDates,
    showError: showError,
    syncEndDateBounds: syncEndDateBounds,
    validate: validate,
  };
}
