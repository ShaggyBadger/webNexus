function tankGaugeApp() {
  return {
    step: 1,
    storeNumber: "",
    storeData: null,
    tanks: [],
    selectedTank: null,
    readingMode: "measured_inches",
    inputs: {
      deliveryGallons: "",
      currentInches: "",
      currentUllage: "",
    },
    results: null,
    calculationError: null,
    selectedDisplayMode: "MATHEMATICAL",
    activeProfileKey: null,
    chartData: null,
    chartInstance: null,
    chartRequestGeneration: 0,
    calculationRequestGeneration: 0,
    loading: {
      store: false,
      calculate: false,
      chart: false,
    },
    error: null,
    info: null,
    csrfToken: document.querySelector('meta[name="csrf-token"]')?.content || "",

    get canFetchStore() {
      const raw = `${this.storeNumber ?? ""}`.trim();
      return raw.length > 0;
    },

    get canCalculate() {
      const validReading = this.usingUllage
        ? this.ullageCapacity !== null && this.ullageGallons !== null
        : this.isNonnegativeNumber(this.inputs.currentInches);
      return !!this.selectedTank && validReading && this.isNonnegativeNumber(this.inputs.deliveryGallons);
    },

    get usingUllage() {
      return this.readingMode === "gravitate_ullage";
    },

    get ullageCapacity() {
      return this.results?.ullage_capacity ?? this.selectedTank?.ullage_capacity ?? null;
    },

    get ullageGallons() {
      const raw = this.inputs.currentUllage.trim();
      if (!/^(?:(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?|\.\d+)$/.test(raw)) {
        return null;
      }
      const gallons = Number(raw.replaceAll(",", ""));
      return Number.isFinite(gallons) ? gallons : null;
    },

    isNonnegativeNumber(value) {
      return String(value).trim() !== "" && Number.isFinite(Number(value)) && Number(value) >= 0;
    },

    get activeProfile() {
      if (!this.results || !this.results.profiles) {
        return null;
      }
      return this.results.profiles[this.activeProfileKey] || null;
    },

    get hasMultipleProfiles() {
      if (!this.results || !this.results.profiles) {
        return false;
      }
      return Boolean(this.results.profiles.OFFICIAL && this.results.profiles.MATHEMATICAL);
    },

    get resolvedDisplayMode() {
      if (!this.selectedTank) {
        return "MATHEMATICAL";
      }
      if (this.isModeAvailable(this.selectedDisplayMode)) {
        return this.selectedDisplayMode;
      }
      if (this.isModeAvailable("MATHEMATICAL")) {
        return "MATHEMATICAL";
      }
      return "OFFICIAL";
    },

    get selectedLimits() {
      if (!this.selectedTank) {
        return null;
      }
      if (this.results?.active_profile?.capacity) {
        return this.results.active_profile.capacity;
      }
      const limitsByMode = this.selectedTank.limits_by_mode || {};
      return limitsByMode[this.resolvedDisplayMode] || this.selectedTank.limits || null;
    },

    get selectedLimitWarnings() {
      return this.selectedLimits?.warnings || [];
    },

    get activeProfileWarnings() {
      return this.activeProfile?.warnings || [];
    },

    get chartTableRows() {
      const officialChart = this.chartData?.series?.official_chart || [];
      const generatedCurve = this.chartData?.series?.generated_curve || [];
      if (officialChart.length === 0 && generatedCurve.length === 0) {
        return [];
      }

      const officialByInches = new Map(
        officialChart.map((point) => [Number(point.inches), Number(point.gallons)]),
      );
      const veederByInches = new Map(
        generatedCurve.map((point) => [Number(point.inches), Number(point.gallons)]),
      );

      const allInches = Array.from(
        new Set([...officialByInches.keys(), ...veederByInches.keys()]),
      ).sort((left, right) => left - right);

      return allInches.map((inches) => {
        const officialGallons = officialByInches.has(inches)
          ? officialByInches.get(inches)
          : null;
        const veederGallons = veederByInches.has(inches) ? veederByInches.get(inches) : null;

        let deltaGallons = null;
        let deltaPercent = null;
        if (officialGallons !== null && veederGallons !== null) {
          deltaGallons = veederGallons - officialGallons;
          if (officialGallons !== 0) {
            deltaPercent = (deltaGallons / officialGallons) * 100;
          }
        }

        return {
          inches,
          officialGallons,
          veederGallons,
          deltaGallons,
          deltaPercent,
        };
      });
    },

    get activeModeReason() {
      const selectedAvailability = this.getModeAvailability(this.selectedDisplayMode);
      if (!selectedAvailability) {
        return null;
      }
      return selectedAvailability.available ? null : selectedAvailability.reason;
    },

    get prefersReducedMotion() {
      return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    },

    get vaporManifoldTag() {
      const vm = this.storeData?.vapor_manifold;
      if (vm === null || vm === undefined) {
        return { label: "VAPOR MANIFOLD: UNKNOWN", cssClass: "vapor-manifold-unknown" };
      }
      if (vm === true) {
        return { label: "VAPOR MANIFOLD: YES", cssClass: "vapor-manifold-yes" };
      }
      return { label: "VAPOR MANIFOLD: NO", cssClass: "vapor-manifold-no" };
    },

    get showVaporManifoldTag() {
      return this.storeData !== null;
    },

    scrollToStep(stepRef) {
      this.$nextTick(() => {
        const target = this.$refs[stepRef];
        if (!target) {
          return;
        }

        target.scrollIntoView({
          behavior: this.prefersReducedMotion ? "auto" : "smooth",
          block: "start",
        });
      });
    },

    resetStoreState() {
      this.step = 1;
      this.storeData = null;
      this.tanks = [];
      this.resetTankState();
    },

    resetTankState() {
      this.invalidateCalculation();
      this.selectedTank = null;
      this.selectedDisplayMode = "MATHEMATICAL";
      this.readingMode = "measured_inches";
      this.inputs.deliveryGallons = "";
      this.inputs.currentInches = "";
      this.inputs.currentUllage = "";
      this.chartData = null;
      this.destroyChart();
    },

    invalidateCalculation() {
      this.calculationRequestGeneration += 1;
      if (this.loading.calculate || this.results || this.calculationError) {
        this.info = null;
      }
      this.loading.calculate = false;
      this.calculationError = null;
      if (this.results) {
        this.results = null;
        this.activeProfileKey = null;
        this.step = Math.min(this.step, 3);
        this.renderChart();
      }
    },

    setReadingMode(mode) {
      if (this.readingMode !== mode) {
        this.readingMode = mode;
        this.invalidateCalculation();
      }
    },

    preferredModeForTank(tank) {
      const availableModes = tank?.available_modes || [];
      const hasMath = availableModes.some(
        (item) => item.mode === "MATHEMATICAL" && item.available,
      );
      if (hasMath) {
        return "MATHEMATICAL";
      }
      return "OFFICIAL";
    },

    init() {
      this.$nextTick(() => this.$refs.storeNumberInput?.focus());
    },

    clearMessages() {
      this.error = null;
      this.info = null;
    },

    changeStore() {
      this.storeNumber = "";
      this.clearMessages();
      this.resetStoreState();
      this.scrollToStep("storeStepCard");
      this.$nextTick(() => this.$refs.storeNumberInput?.focus());
    },

    getModeAvailability(mode) {
      const availableModes = this.results?.available_modes || this.selectedTank?.available_modes || [];
      return availableModes.find((item) => item.mode === mode) || null;
    },

    isModeAvailable(mode) {
      const modeAvailability = this.getModeAvailability(mode);
      return Boolean(modeAvailability && modeAvailability.available);
    },

    async setDisplayMode(mode) {
      if (!this.isModeAvailable(mode)) {
        return;
      }
      if (this.selectedDisplayMode === mode) {
        return;
      }

      this.selectedDisplayMode = mode;
      if (this.loading.calculate) {
        this.invalidateCalculation();
      }
      this.activeProfileKey = this.resolvedDisplayMode;

      if (this.canCalculate && !this.loading.calculate) {
        await this.calculateTelemetry();
      }
    },

    destroyChart() {
      if (this.chartInstance) {
        this.chartInstance.destroy();
      }
      this.chartInstance = null;
    },

    buildReadingDotDataset() {
      const profile = this.activeProfile;
      if (!profile) {
        return null;
      }
      if (profile.initial_inches == null || profile.initial_gallons == null) {
        return null;
      }
      return {
        label: this.results.input_mode === "gravitate_ullage" ? "Estimated current level" : "Current Reading",
        data: [{ x: profile.initial_inches, y: profile.initial_gallons }],
        backgroundColor: "#50fa7b",
        borderColor: "#ffffff",
        borderWidth: 2,
        showLine: false,
        pointRadius: 6,
        pointHoverRadius: 9,
        order: 0,
      };
    },

    formatChartGallons(value) {
      if (value === null || value === undefined || Number.isNaN(value)) {
        return "-";
      }
      return Number(value).toFixed(1);
    },

    formatDeltaCell(row) {
      if (row.deltaGallons === null || row.deltaGallons === undefined) {
        return "-";
      }
      const gallons = `${row.deltaGallons >= 0 ? "+" : ""}${Number(row.deltaGallons).toFixed(1)} gal`;
      if (row.deltaPercent === null || row.deltaPercent === undefined) {
        return gallons;
      }
      const pct = `${row.deltaPercent >= 0 ? "+" : ""}${Number(row.deltaPercent).toFixed(1)}%`;
      return `${gallons} (${pct})`;
    },

    deltaClass(row) {
      if (row.deltaGallons === null || row.deltaGallons === undefined) {
        return "text-muted-custom";
      }
      if (row.deltaGallons > 0) {
        return "text-tactical-warning";
      }
      if (row.deltaGallons < 0) {
        return "text-info";
      }
      return "text-muted-custom";
    },

    async apiGet(url, fallbackMessage) {
      const response = await fetch(url);
      let data = null;
      try {
        data = await response.json();
      } catch (error) {
        data = null;
      }

      if (!response.ok) {
        throw new Error(this.extractErrorMessage(data, fallbackMessage));
      }
      return this.extractSuccessData(data);
    },

    async apiPost(url, payload, fallbackMessage) {
      const response = await fetch(url, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": this.csrfToken,
        },
        body: JSON.stringify(payload),
      });

      let data = null;
      try {
        data = await response.json();
      } catch (error) {
        data = null;
      }

      if (!response.ok) {
        throw new Error(this.extractErrorMessage(data, fallbackMessage));
      }
      return this.extractSuccessData(data);
    },

    extractSuccessData(data) {
      if (data && data.status === "success" && data.data !== undefined) {
        return data.data;
      }
      return data;
    },

    extractErrorMessage(data, fallbackMessage) {
      if (!data) {
        return fallbackMessage;
      }

      if (typeof data.error === "string") {
        return data.error;
      }

      if (data.error && typeof data.error.message === "string") {
        return data.error.message;
      }

      return fallbackMessage;
    },

    async fetchStoreTanks() {
      if (!this.canFetchStore || this.loading.store) {
        return;
      }

      this.loading.store = true;
      this.clearMessages();
      this.resetStoreState();
      this.info = "Loading store data...";

      try {
        const normalizedStoreNumber = `${this.storeNumber}`.trim();
        this.storeNumber = normalizedStoreNumber;
        const data = await this.apiGet(
          `/tankgauge/api/stores/${normalizedStoreNumber}/tanks/`,
          "Store not found or unavailable.",
        );
        this.storeData = data.store;
        this.tanks = (data.tanks || []).slice().sort((a, b) => {
          const left = a.tank_index || 999;
          const right = b.tank_index || 999;
          return left - right;
        });

        if (this.tanks.length === 0) {
          this.error = "No tanks are mapped for this store.";
          this.info = null;
          return;
        }

        const primaryId = this.storeData.store_num || this.storeData.riso_num;
        this.info = `Store ${primaryId} loaded. Select a tank to continue.`;
        this.step = 2;
        this.scrollToStep("tankStepCard");

        if (this.tanks.length === 1) {
          this.info = "One tank found. Auto-selected for faster entry.";
          await this.selectTank(this.tanks[0]);
        }
      } catch (error) {
        this.error = error.message;
        this.info = null;
      } finally {
        this.loading.store = false;
      }
    },

    async fetchClosestStore() {
      if (!navigator.geolocation || this.loading.store) {
        this.error = "Geolocation is not available in this browser.";
        return;
      }

      this.clearMessages();
      this.info = "Detecting your location...";
      navigator.geolocation.getCurrentPosition(
        async (position) => {
          this.loading.store = true;
          try {
            const lat = position.coords.latitude;
            const lon = position.coords.longitude;
            const data = await this.apiGet(
              `/tankgauge/api/closest-store/?lat=${lat}&lon=${lon}`,
              "Unable to locate nearest store.",
            );

            if (!data.results || data.results.length === 0) {
              throw new Error("No nearby stores found.");
            }

            this.storeNumber = data.results[0].store_num;
            this.loading.store = false;
            await this.fetchStoreTanks();
          } catch (error) {
            this.error = error.message;
            this.info = null;
          } finally {
            this.loading.store = false;
          }
        },
        () => {
          this.error = "Geolocation permission denied or unavailable.";
          this.info = null;
        },
      );
    },

    async selectTank(tank) {
      this.chartRequestGeneration += 1;
      const switchingTanks = this.selectedTank && this.selectedTank.id !== tank.id;
      if (switchingTanks) {
        this.invalidateCalculation();
        this.inputs.deliveryGallons = "";
        this.inputs.currentInches = "";
        this.inputs.currentUllage = "";
      }
      this.selectedTank = tank;
      if (!tank.ullage_capacity) {
        this.readingMode = "measured_inches";
      }
      this.destroyChart();
      this.chartData = null;
      this.selectedDisplayMode = this.preferredModeForTank(tank);
      this.activeProfileKey = this.resolvedDisplayMode;
      this.step = 3;
      this.info = `Tank ${tank.tank_index || "?"} selected. Enter delivery telemetry.`;
      this.scrollToStep("inputStepCard");
      this.$nextTick(() => this.$refs.deliveryGallonsInput?.focus());
      await this.fetchChartData();
    },

    async calculateTelemetry() {
      if (!this.canCalculate || this.loading.calculate) {
        return;
      }

      this.loading.calculate = true;
      const requestGeneration = ++this.calculationRequestGeneration;
      this.calculationError = null;
      this.clearMessages();
      this.info = "Running telemetry calculation...";

      try {
        const payload = {
          store_id: this.storeData.store_num,
          fuel_type: this.selectedTank.fuel_type,
          tank_id: this.selectedTank.id,
          tank_index: this.selectedTank.tank_index,
          delivery_gallons: Number(this.inputs.deliveryGallons),
          display_mode: this.selectedDisplayMode,
        };
        if (this.usingUllage) {
          payload.current_ullage_gallons = this.ullageGallons;
        } else {
          payload.current_inches = Number(this.inputs.currentInches);
        }

        const result = await this.apiPost(
          "/tankgauge/api/calculate-tank/",
          payload,
          "Calculation failed.",
        );
        if (requestGeneration !== this.calculationRequestGeneration) {
          return;
        }
        this.results = result;
        if (this.results.status === "SUCCESS") {
          this.activeProfileKey = this.results.mode;
        } else {
          this.activeProfileKey = null;
        }
        this.step = 4;
        this.info = "Calculation complete. Review tank fill projection.";
        this.scrollToStep("resultsStepCard");
        this.renderChart();
      } catch (error) {
        if (requestGeneration === this.calculationRequestGeneration) {
          this.calculationError = error.message;
          this.info = null;
        }
      } finally {
        if (requestGeneration === this.calculationRequestGeneration) {
          this.loading.calculate = false;
        }
      }
    },

    async fetchChartData() {
      if (!this.selectedTank) {
        return;
      }

      this.loading.chart = true;
      this.error = null;
      const requestGeneration = this.chartRequestGeneration;

      try {
        const chartData = await this.apiGet(
          `/tankgauge/api/tanks/${this.selectedTank.id}/chart-data/`,
          "Failed to fetch chart data.",
        );
        if (requestGeneration !== this.chartRequestGeneration) {
          return;
        }
        this.chartData = chartData;
        this.renderChart();
      } catch (error) {
        this.error = error.message;
      } finally {
        if (requestGeneration === this.chartRequestGeneration) {
          this.loading.chart = false;
        }
      }
    },

    renderChart() {
      const canvas = document.getElementById("tankChart");
      if (!canvas || !this.chartData?.series || !window.TankChartRenderer) {
        return;
      }

      this.destroyChart();
      const readingDataset = this.buildReadingDotDataset();
      this.chartInstance = window.TankChartRenderer.render(canvas, this.chartData, {
        overlays: readingDataset ? [readingDataset] : [],
      });
    },
  };
}

document.addEventListener("alpine:init", () => {
  Alpine.data("tankGaugeApp", tankGaugeApp);
});
