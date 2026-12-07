(() => {
  function reset(host) {
    window.VeederGraphSection.destroyCharts(host);
    host.preflightRows = [];
    host.preflightReadings = [];
    host.overrideReasons = {};
    host.confirmedTokens = {};
  }

  function canConfirm(host) {
    if (!host.preflightRows || host.preflightRows.length === 0) {
      return false;
    }

    for (const row of host.preflightRows) {
      if (!host.confirmedTokens[row.preflight_token]) {
        return false;
      }
      if (row.decision === "outside_threshold_requires_override") {
        const reason = `${host.overrideReasons[row.preflight_token] ?? ""}`.trim();
        if (reason.length < 5) {
          return false;
        }
      }
    }

    return true;
  }

  async function runPreflight(host, readings) {
    host.submitting = true;
    host.showStatus("Validating readings...", "info");

    try {
      const response = await fetch("/atg/api/v1/readings/validate-preflight/", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": document.querySelector('[name=csrfmiddlewaretoken]').value,
        },
        body: JSON.stringify({
          store: host.selectedStore.store_pk,
          readings,
        }),
      });

      const payload = await response.json();
      if (!response.ok) {
        throw new Error(payload?.error?.message || "Preflight validation failed.");
      }

      host.preflightRows = payload?.data?.rows || [];
      host.preflightReadings = readings;
      host.confirmedTokens = {};
      host.overrideReasons = {};

      host.preflightRows.forEach((row) => {
        host.confirmedTokens[row.preflight_token] =
          row.decision === "within_threshold";
        host.overrideReasons[row.preflight_token] = "";
      });

      host.$nextTick(() => window.VeederGraphSection.renderCharts(host));
      host.showStatus("Check each reading before saving.", "info");
    } catch (error) {
      host.showStatus(error.message, "error");
    } finally {
      host.submitting = false;
    }
  }

  function validationMessage(errors) {
    if (typeof errors === "string") {
      return errors;
    }
    if (typeof errors?.error?.message === "string") {
      return errors.error.message;
    }
    return Object.values(errors ?? {})
      .map(validationMessage)
      .filter(Boolean)
      .join(" ");
  }

  async function saveReadings(host) {
    if (host.submitting || !canConfirm(host)) {
      return;
    }

    host.submitting = true;
    host.showStatus("Saving readings...", "info");

    try {
      const form = host.$refs.entryForm;
      const response = await fetch(form.dataset.createUrl, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": form.elements.csrfmiddlewaretoken.value,
        },
        body: JSON.stringify({
          store: host.selectedStore.store_pk,
          ticket_timestamp: host.readingTime || null,
          notes: host.notes,
          readings: host.preflightReadings,
          preflight_tokens: host.preflightRows.map((row) => row.preflight_token),
          preflight_override_reasons: host.overrideReasons,
        }),
      });

      if (!response.ok) {
        const payload = await response.json().catch(() => null);
        throw new Error(validationMessage(payload) || "Could not save readings.");
      }

      window.location.assign(form.dataset.historyUrl);
    } catch (error) {
      host.showStatus(error.message, "error");
      host.submitting = false;
    }
  }

  function editReadings(host) {
    reset(host);
    host.showStatus("Edit the readings, then validate them again.", "info");
  }

  window.VeederPreflightSection = {
    reset,
    canConfirm,
    runPreflight,
    saveReadings,
    editReadings,
  };
})();
