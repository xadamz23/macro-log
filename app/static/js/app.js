// Global UI glue: HTMX error toasts and the Alpine components used by the templates.

function showToast(message, isError) {
  const slot = document.getElementById("toast");
  if (!slot) return;
  const el = document.createElement("div");
  el.className = "toast glass-strong is-popover" + (isError ? " error" : "");
  el.textContent = message;
  slot.replaceChildren(el);
  setTimeout(() => el.remove(), 4000);
}

document.addEventListener("htmx:responseError", (event) => {
  const { xhr } = event.detail;
  showToast(xhr.getResponseHeader("X-Error-Message") || `Something went wrong (${xhr.status})`, true);
});
document.addEventListener("htmx:sendError", () => {
  showToast("Network error, check your connection", true);
});

// A smaller JPEG copy of a photo, used for both the preview and the upload. A full-size camera photo (12 MP is ~48 MB
// decoded) inside the blurred sheet made iOS drop and repaint it, so the sheet flickered. Claude doesn't use more
// detail than this, and it converts formats the API won't take, such as HEIC.
async function shrinkPhoto(file, maxSide = 1568) {
  const full = URL.createObjectURL(file);
  try {
    const img = new Image();
    img.src = full;
    await img.decode();
    const scale = Math.min(1, maxSide / Math.max(img.naturalWidth, img.naturalHeight));
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(img.naturalWidth * scale);
    canvas.height = Math.round(img.naturalHeight * scale);
    canvas.getContext("2d").drawImage(img, 0, 0, canvas.width, canvas.height);
    const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.85));
    return blob || file;
  } catch {
    return file; // couldn't decode it here; send the original and let the server decide
  } finally {
    URL.revokeObjectURL(full);
  }
}

// Native date picker in the day header; an empty value means the picker was cleared.
// A UPC-E (small packages, e.g. cans) is a UPC-A with zeros left out; the lookups know products by the full UPC-A.
function expandUpcE(code) {
  if (!/^[01]\d{7}$/.test(code)) return code;
  const [system, a, b, c, d, e, last, check] = code;
  const middle = {
    0: `${a}${b}${last}0000${c}${d}${e}`,
    1: `${a}${b}${last}0000${c}${d}${e}`,
    2: `${a}${b}${last}0000${c}${d}${e}`,
    3: `${a}${b}${c}00000${d}${e}`,
    4: `${a}${b}${c}${d}00000${e}`,
  }[last] ?? `${a}${b}${c}${d}${e}0000${last}`;
  return `${system}${middle}${check}`;
}

function jumpToDay(value, today) {
  if (!value) return;
  window.location.assign(value >= today ? "/" : `/day/${value}`);
}

// Desktop shortcuts (the same width as the sidebar layout): N or / opens the log sheet with the food search focused
// (from another page, N goes to Today with it open), and ← / → step through days on the day page.
const desktop = window.matchMedia("(min-width: 1100px)");
document.addEventListener("keydown", (event) => {
  if (!desktop.matches || event.defaultPrevented || event.metaKey || event.ctrlKey || event.altKey) return;
  if (event.target.closest("input, textarea, select, [contenteditable]")) return;
  // Not display: a drawer stays shown while it slides away.
  if (document.querySelector(".sheet[data-sheet=edit]")?.inert === false) return;
  const sheet = document.querySelector(".sheet:not([data-sheet=edit])");
  const sheetOpen = sheet && !sheet.inert;
  if (event.key === "n" || event.key === "/") {
    if (!sheet) {
      if (event.key === "n") window.location.assign("/?log=1");
      return;
    }
    event.preventDefault();
    if (!sheetOpen) window.dispatchEvent(new CustomEvent("open-log"));
    setTimeout(() => (sheet.querySelector(".food-search") || sheet.querySelector("#entry-name"))?.focus({ preventScroll: true }), 0);
  } else if ((event.key === "ArrowLeft" || event.key === "ArrowRight") && !sheetOpen) {
    const link = document.querySelector(`a.day-nav[aria-label="${event.key === "ArrowLeft" ? "Previous" : "Next"} day"]`);
    if (link) {
      event.preventDefault();
      link.click();
    }
  }
});

// Desktop: a logged entry's edit form opens in the edit drawer (today.html) rather than in its row.
document.addEventListener("htmx:configRequest", (event) => {
  if (desktop.matches && event.detail.verb === "get" && /^\/entries\/\d+\/edit$/.test(event.detail.path)) {
    event.detail.parameters.sheet = "1";
  }
});

document.addEventListener("alpine:init", () => {
  // Calories follow 4P + 4C + 9F until the user types their own number.
  Alpine.data("macroForm", () => ({
    caloriesTouched: false,
    init() {
      const value = this.field("calories").value;
      this.caloriesTouched = value !== "" && Number(value) !== this.computed();
    },
    field(name) {
      return this.$root.querySelector(`[name=${name}]`);
    },
    num(name) {
      const value = parseFloat((this.field(name).value || "0").replace(",", "."));
      return Number.isFinite(value) ? value : 0;
    },
    computed() {
      return Math.round(4 * this.num("protein") + 4 * this.num("carbs") + 9 * this.num("fat"));
    },
    autofill() {
      if (this.caloriesTouched) return;
      const calories = this.computed();
      this.field("calories").value = calories ? calories : "";
    },
  }));

  // Filters the log sheet's tiles by name; names arrive lowercased from the template.
  Alpine.data("foodSearch", () => ({
    q: "",
    matches(name) {
      const query = this.q.trim().toLowerCase();
      return !query || name.includes(query);
    },
    any(names) {
      return names.some((name) => this.matches(name));
    },
    // Read from the tiles so any section listing foods with data-name is covered.
    noMatches() {
      const names = [...this.$root.querySelectorAll("[data-name]")].map((el) => el.dataset.name);
      return this.q.trim() !== "" && !this.any(names);
    },
  }));

  // Log sheet's "Log with Claude". Photo mode: camera or library → preview; Describe mode: a text box. Either posts to
  // /entries/estimate, and Claude's estimate comes back as a card to check: "Log it" posts it to /entries like the
  // manual form, and "Edit" copies it into the manual form. Shown only when the server has an API key. On a failed
  // estimate the photo and text stay, so a retry is one tap.
  const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  // Packaged food in shops: UPC and EAN. How often the camera's frame is checked for one.
  const SCAN_FORMATS = ["ean_13", "upc_a", "ean_8", "upc_e"];
  const SCAN_EVERY_MS = 150;
  const DICTATE_SILENCE_MS = 10000;
  const DICTATE_MAX_MS = 120000;
  const DICTATE_FATAL = new Set(["not-allowed", "service-not-allowed", "audio-capture", "language-not-supported"]);
  // Adds a spoken phrase to the text, keeping words they overlap on once. In continuous mode Chrome on Android repeats
  // earlier words in later results, in whole ("a coke", "a coke and fries"), in part ("a large coke", "large coke and
  // fries") or as the same phrase again, so the longest run of words that ends `text` and starts `next` is dropped from
  // `next`. Words are compared without case or punctuation.
  const wordKey = (word) => word.toLowerCase().replace(/[^\p{L}\p{N}']/gu, "");
  function mergeSpoken(text, next) {
    const have = text.split(" ").filter(Boolean);
    const add = next.replace(/\s+/g, " ").trim().split(" ").filter(Boolean);
    const haveKeys = have.map(wordKey);
    const addKeys = add.map(wordKey);
    for (let k = Math.min(have.length, add.length); k > 0; k--) {
      if (haveKeys.slice(-k).every((key, i) => key === addKeys[i])) return [...have, ...add.slice(k)].join(" ");
    }
    return [...have, ...add].join(" ");
  }
  // One session's results as text; each result event carries every result of the session so far.
  const joinResults = (results) => [...results].reduce((text, result) => mergeSpoken(text, result[0].transcript), "");
  Alpine.data("claudeLog", () => ({
    // null (rows in the sheet) → "pick" → "preview" (photo only) → "check" with Claude; "scan" → "barcode" for a
    // barcode (barcodeScan), whose not-found answer can go on to "pick" in label mode.
    step: null,
    mode: "photo",
    label: false, // photographing a Nutrition Facts panel for a barcode nobody had
    barcode: "", // that barcode, saved with the quick food
    picked: null,
    upload: null,
    url: "",
    what: "",
    fork: true,
    busy: false,
    waitMessage: "",
    waitTimer: null,
    canDictate: Boolean(SpeechRecognition),
    listening: false,
    recognizer: null,
    session: 0, // bumped per recognition session; Alpine proxies `recognizer`, so it can't be compared by identity
    silenceTimer: null,
    capTimer: null,
    destroy() {
      clearTimeout(this.waitTimer);
      this.cancelDictating();
      if (this.url) URL.revokeObjectURL(this.url);
    },
    start() {
      this.mode = "photo";
      this.label = false;
      this.barcode = "";
      this.step = "pick";
    },
    claudeStep() {
      return ["pick", "preview", "check"].includes(this.step);
    },
    startScan() {
      this.step = "scan";
    },
    labelPhoto(barcode) {
      this.mode = "photo";
      this.label = true;
      this.barcode = barcode;
      this.step = "pick";
    },
    // "Enter manually" for a barcode nobody had: the manual form, carrying the barcode in case it's saved.
    manual(barcode) {
      const form = document.getElementById("entry-form");
      form.querySelector("[name=barcode]").value = barcode;
      this.step = null;
      this.$nextTick(() => form.scrollIntoView({ block: "start", behavior: "smooth" }));
    },
    setMode(mode) {
      this.cancelDictating();
      this.mode = mode;
      if (mode === "describe") this.$nextTick(() => this.$refs.describe.focus());
    },
    // Chrome scrolls a focused field only just into view, which leaves the form's Estimate button under the keyboard.
    // Once the keyboard has resized the viewport, scroll the sheet the rest of the way. With no resize (the keyboard
    // was already up, or desktop) the fallback runs, and "nearest" doesn't move a button that's already in view.
    showSubmit(event) {
      const button = event.target.form.querySelector("[type=submit]");
      let timer = setTimeout(reveal, 600);
      function settle() {
        clearTimeout(timer);
        timer = setTimeout(reveal, 150);
      }
      function reveal() {
        window.removeEventListener("resize", settle);
        button.scrollIntoView({ block: "nearest", behavior: "smooth" });
      }
      window.addEventListener("resize", settle);
    },
    startWaiting() {
      this.cancelDictating();
      this.busy = true;
      this.waitMessage = "Estimating macros…";
      this.waitTimer = setTimeout(() => {
        this.waitMessage = "Still working, almost there…";
      }, 10000);
    },
    stopWaiting() {
      clearTimeout(this.waitTimer);
      this.busy = false;
    },
    finished(event) {
      this.stopWaiting();
      if (event.detail.successful) this.step = "check";
    },
    async choose(event) {
      const file = event.target.files[0];
      event.target.value = "";
      if (!file) return;
      this.picked = file;
      const upload = await shrinkPhoto(file);
      if (this.picked !== file) return; // another photo was picked meanwhile
      if (this.url) URL.revokeObjectURL(this.url);
      this.upload = upload;
      this.url = URL.createObjectURL(upload);
      this.step = "preview";
    },
    // The file inputs have no name, so htmx leaves them out and the shrunk copy is added here instead.
    attach(event) {
      event.detail.formData.set("photo", this.upload, this.upload.name || "meal.jpg");
    },
    // "Edit" on the estimate: fill the manual form with it and go back to the sheet, where it can be changed and logged.
    edit(estimate) {
      const form = document.getElementById("entry-form");
      for (const key of ["name", "protein", "fat", "carbs", "calories"]) {
        form.querySelector(`[name=${key}]`).value = estimate.elements[key].value;
      }
      // From a barcode: its serving and the barcode itself, for a quick food saved from the form.
      for (const key of ["serving_label", "barcode"]) {
        if (estimate.elements[key]) form.querySelector(`[name=${key}]`).value = estimate.elements[key].value;
      }
      Alpine.$data(form).caloriesTouched = true; // keep Claude's calories unless the user changes them
      this.step = null;
      this.$nextTick(() => form.scrollIntoView({ block: "start", behavior: "smooth" }));
    },
    // Dictation runs until Done, a pause of DICTATE_SILENCE_MS with no new words, or DICTATE_MAX_MS in all; a pause
    // mid-sentence doesn't end it. `listening` is that intent, so the button flips to the mic the moment Done is tapped.
    dictate() {
      if (this.listening) {
        this.stopDictating();
        return;
      }
      this.cancelDictating(); // a session still finishing after Done
      this.listening = true;
      this.armSilence();
      this.capTimer = setTimeout(() => this.stopDictating(), DICTATE_MAX_MS);
      this.listen(true);
    },
    // One recognition session. Browsers still end a continuous session on their own now and then (a long silence, a
    // network blip), so an end nobody asked for starts a fresh session that carries on from the text so far.
    listen(first = false) {
      const recognizer = new SpeechRecognition();
      recognizer.lang = navigator.language || "en-US";
      recognizer.continuous = true;
      // Interim results stream the words into the field as they're said, so it's clear the mic is hearing you. Each
      // result event carries the whole session so far, so it replaces what was said after `before` each time.
      recognizer.interimResults = true;
      const before = this.what.trim();
      const session = ++this.session;
      const startedAt = Date.now();
      let fatal = false;
      let heard = false;
      recognizer.onresult = (event) => {
        if (this.session !== session) return;
        const said = joinResults(event.results);
        if (said) heard = true;
        // Merged with `before` too, as a restarted session can open by repeating what the last one ended on.
        this.what = mergeSpoken(before, said);
        if (this.listening) this.armSilence();
      };
      recognizer.onerror = (event) => {
        if (DICTATE_FATAL.has(event.error)) fatal = true;
        if (event.error === "not-allowed" || event.error === "service-not-allowed") {
          showToast("Microphone access is off for this site", true);
        }
      };
      recognizer.onend = () => {
        if (this.session !== session) return;
        this.recognizer = null;
        // Carry on unless Done was tapped or the mic can't work. A session that ended within a second would only end
        // again, so that stops too rather than restarting in a loop. Android beeps on every start and ends a session
        // after a few quiet seconds, so only a session that heard words (or the first, to give time to start talking)
        // is restarted: a pause costs one beep, and if the next session hears nothing either, dictation ends.
        if (this.listening && !fatal && Date.now() - startedAt > 1000 && (heard || first)) this.listen();
        else this.endDictation();
      };
      this.recognizer = recognizer;
      try {
        recognizer.start();
      } catch {
        this.recognizer = null;
        this.endDictation();
      }
    },
    armSilence() {
      clearTimeout(this.silenceTimer);
      this.silenceTimer = setTimeout(() => this.stopDictating(), DICTATE_SILENCE_MS);
    },
    endDictation() {
      clearTimeout(this.silenceTimer);
      clearTimeout(this.capTimer);
      this.listening = false;
    },
    // Done, the silence timeout or the cap: stop listening, but let the last words still land in the field.
    stopDictating() {
      this.endDictation();
      if (this.recognizer) this.recognizer.stop();
    },
    // The field is going away (submitted, sheet reset, step changed): drop anything still on its way.
    cancelDictating() {
      this.endDictation();
      this.session++;
      const recognizer = this.recognizer;
      this.recognizer = null;
      if (recognizer) recognizer.abort();
    },
    // The sheet keeps its body between opens, so clear everything before it slides back up.
    reset() {
      this.stopWaiting();
      this.cancelDictating();
      if (this.url) URL.revokeObjectURL(this.url);
      Object.assign(this, { step: null, picked: null, upload: null, url: "", what: "", fork: true, label: false, barcode: "" });
    },
    back() {
      this.cancelDictating();
      if (this.step === "check") this.step = this.upload && this.mode === "photo" ? "preview" : "pick";
      else if (this.step === "preview") this.step = "pick";
      else this.step = this.label ? "barcode" : null; // label mode goes back to the barcode's not-found answer
    },
  }));

  // The camera for Scan a barcode, inside claudeLog (whose `step` it shares) and logSheet (whose `open` it watches).
  // The camera runs only while the scan step shows in an open sheet on a visible page, so its light never stays on.
  // A detected code goes through the type-the-number form, so a typed and a scanned code take the same path.
  Alpine.data("barcodeScan", () => {
    let stream = null; // outside Alpine's reactive proxy: a proxied MediaStream can't be a video's srcObject
    let detector = null;
    let timer = null;
    let starting = false;
    return {
      canScan: "BarcodeDetector" in window && Boolean(navigator.mediaDevices?.getUserMedia),
      code: "",
      busy: false,
      cameraError: "",
      torch: false,
      torchOn: false,
      title: "",
      init() {
        this.$watch("step", (step) => (step === "scan" ? this.startCamera() : this.stopCamera()));
        this.$watch("open", (open) => (open && this.step === "scan" ? this.startCamera() : this.stopCamera()));
        this.onVisibility = () => (document.hidden ? this.stopCamera() : this.step === "scan" && this.startCamera());
        document.addEventListener("visibilitychange", this.onVisibility);
      },
      destroy() {
        this.stopCamera();
        document.removeEventListener("visibilitychange", this.onVisibility);
      },
      async startCamera() {
        if (!this.canScan || stream || starting || this.busy) return;
        starting = true;
        this.cameraError = "";
        try {
          if (!detector) {
            const supported = await BarcodeDetector.getSupportedFormats();
            const formats = SCAN_FORMATS.filter((format) => supported.includes(format));
            if (!formats.length) {
              this.canScan = false;
              return;
            }
            detector = new BarcodeDetector({ formats });
          }
          const media = await navigator.mediaDevices.getUserMedia({
            video: { facingMode: { ideal: "environment" }, width: { ideal: 1280 } },
            audio: false,
          });
          // Back, closed or hidden while the permission prompt or the camera was starting.
          if (this.step !== "scan" || !this.open || document.hidden) {
            media.getTracks().forEach((track) => track.stop());
            return;
          }
          stream = media;
          const video = this.$refs.video;
          video.srcObject = media;
          await video.play();
          this.torch = Boolean(media.getVideoTracks()[0]?.getCapabilities?.().torch);
          this.detect();
        } catch (err) {
          this.stopCamera();
          this.cameraError = err?.name === "NotAllowedError" ? "Camera access is off for this site" : "Couldn’t start the camera";
        } finally {
          starting = false;
        }
      },
      stopCamera() {
        clearTimeout(timer);
        if (stream) stream.getTracks().forEach((track) => track.stop());
        stream = null;
        if (this.$refs.video) this.$refs.video.srcObject = null;
        this.torch = false;
        this.torchOn = false;
      },
      detect() {
        clearTimeout(timer);
        timer = setTimeout(async () => {
          if (!stream) return;
          try {
            const [found] = await detector.detect(this.$refs.video);
            if (found && stream) return this.found(found.format === "upc_e" ? expandUpcE(found.rawValue) : found.rawValue);
          } catch {
            // A frame that isn't ready yet; try the next one.
          }
          if (stream) this.detect();
        }, SCAN_EVERY_MS);
      },
      found(value) {
        this.stopCamera();
        navigator.vibrate?.(40);
        this.code = value;
        this.$nextTick(() => this.$refs.lookup.requestSubmit());
      },
      toggleTorch() {
        const track = stream?.getVideoTracks()[0];
        if (!track) return;
        const on = !this.torchOn;
        track.applyConstraints({ advanced: [{ torch: on }] }).then(() => (this.torchOn = on), () => {});
      },
      looked(event) {
        this.busy = false;
        if (event.detail.successful) {
          this.title = document.getElementById("barcode-result").querySelector("[data-title]")?.dataset.title || "";
          this.step = "barcode";
        } else if (this.step === "scan" && this.open) {
          this.startCamera(); // the error toast says what went wrong; keep scanning
        }
      },
    };
  });

  // Bottom sheet; its body comes with the page and with the response to every write, so opening makes no request.
  Alpine.data("logSheet", (autoOpen) => ({
    open: false,
    init() {
      // x-show doesn't transition its first state, so on desktop (/?log=1 from the sidebar on another page) open a
      // frame later to get the drawer's slide. Phones have no slide and open at once, as before.
      if (autoOpen) {
        if (window.matchMedia("(min-width: 1100px)").matches) requestAnimationFrame(() => this.show());
        else this.show();
      }
      // Returning from another app can leave the focused field hidden under the keyboard.
      document.addEventListener("visibilitychange", () => {
        const el = document.activeElement;
        if (this.open && !document.hidden && this.$root.contains(el)) {
          setTimeout(() => el.scrollIntoView({ block: "center" }), 300);
        }
      });
    },
    show() {
      // A failed submit re-renders the form with the bad values as its defaults, so form.reset() can't blank it.
      const blank = this.$root.querySelector("#entry-form-blank").content.firstElementChild.cloneNode(true);
      this.$root.querySelector("#entry-form").replaceWith(blank);
      htmx.process(blank);
      this.open = true;
      // x-show only hides the sheet, so it would reopen where it was last scrolled.
      this.$nextTick(() => {
        this.$refs.sheet.scrollTop = 0;
      });
    },
    hide() {
      this.open = false;
    },
  }));

  // Desktop edit drawer: the form arrives by htmx (HX-Trigger-After-Swap: open-edit); a save or delete closes it.
  Alpine.data("editSheet", () => ({
    open: false,
    init() {
      this.$refs.sheet.addEventListener("htmx:afterRequest", (event) => {
        const { verb } = event.detail.requestConfig;
        if ((verb === "put" || verb === "delete") && event.detail.xhr.status < 300) this.hide();
      });
    },
    show() {
      this.open = true;
      this.$nextTick(() => {
        this.$refs.sheet.scrollTop = 0;
        this.$refs.sheet.querySelector("input:not([type=hidden])")?.focus({ preventScroll: true });
      });
    },
    hide() {
      this.open = false;
    },
  }));

  // Chart instances live outside Alpine's reactive proxy (Chart.js breaks when proxied).
  Alpine.data("historyCharts", (initialDays) => {
    let charts = [];
    return {
      days: initialDays,
      init() {
        this.load();
      },
      destroy() {
        charts.forEach((chart) => chart.destroy());
        charts = [];
      },
      setRange(days) {
        this.days = days;
        this.load();
      },
      async load() {
        const response = await fetch(`/history/data?days=${this.days}`);
        if (!response.ok) {
          showToast("Couldn't load charts", true);
          return;
        }
        this.render(await response.json());
      },
      render(data) {
        this.destroy();
        const css = getComputedStyle(document.documentElement);
        const color = (name) => css.getPropertyValue(name).trim();
        Chart.defaults.color = color("--muted");
        Chart.defaults.borderColor = color("--border");
        const labels = data.labels.map((iso) => iso.slice(5));
        const base = {
          responsive: true,
          maintainAspectRatio: false,
          interaction: { mode: "index", intersect: false },
        };
        const legend = { labels: { boxWidth: 12, filter: (item) => !item.text.endsWith("target") } };
        const targetLine = (label, values, lineColor) => ({
          type: "line", label, data: values, borderColor: lineColor, borderDash: [6, 4],
          borderWidth: 1.5, pointRadius: 0, stepped: true, spanGaps: true,
        });
        charts = [
          new Chart(this.$refs.calories, {
            type: "bar",
            data: {
              labels,
              datasets: [
                { type: "bar", label: "Calories", data: data.series.calories, backgroundColor: color("--cal"), borderRadius: 4 },
                targetLine("Calories target", data.targets.calories, color("--muted")),
              ],
            },
            options: { ...base, plugins: { legend } },
          }),
          new Chart(this.$refs.macros, {
            type: "line",
            data: {
              labels,
              datasets: ["protein", "fat", "carbs"].flatMap((key) => [
                {
                  label: key[0].toUpperCase() + key.slice(1), data: data.series[key],
                  borderColor: color(`--${key}`), backgroundColor: color(`--${key}`),
                  tension: 0.25, pointRadius: 2, spanGaps: false,
                },
                targetLine(`${key} target`, data.targets[key], color(`--${key}`)),
              ]),
            },
            options: { ...base, plugins: { legend } },
          }),
        ];
      },
    };
  });

  // Weight chart: daily weigh-ins as dots, the smoothed trend as a line.
  Alpine.data("weightChart", (initialDays) => {
    let chart = null;
    return {
      days: initialDays,
      init() {
        this.load();
      },
      destroy() {
        chart?.destroy();
        chart = null;
      },
      setRange(days) {
        this.days = days;
        this.load();
      },
      async load() {
        const response = await fetch(`/weight/data?days=${this.days}`);
        if (!response.ok) {
          showToast("Couldn't load chart", true);
          return;
        }
        this.render(await response.json());
      },
      render(data) {
        this.destroy();
        const css = getComputedStyle(document.documentElement);
        const color = (name) => css.getPropertyValue(name).trim();
        Chart.defaults.color = color("--muted");
        Chart.defaults.borderColor = color("--border");
        const monthDay = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric", timeZone: "UTC" });
        chart = new Chart(this.$refs.chart, {
          type: "line",
          data: {
            labels: data.labels.map((iso) => monthDay.format(new Date(iso))),
            datasets: [
              {
                label: "Daily weigh-in", data: data.weights, showLine: false,
                pointRadius: 2.5, pointBackgroundColor: color("--muted") + "80", pointBorderWidth: 0,
              },
              {
                label: "Trend", data: data.trend, borderColor: color("--accent"), backgroundColor: color("--accent"),
                borderWidth: 2.5, pointRadius: 0, tension: 0.3, spanGaps: true,
              },
            ],
          },
          options: {
            responsive: true,
            maintainAspectRatio: false,
            interaction: { mode: "index", intersect: false },
            plugins: { legend: { labels: { usePointStyle: true, boxWidth: 8, boxHeight: 8 } } },
            scales: {
              x: { grid: { display: false }, ticks: { maxRotation: 0, autoSkip: true, maxTicksLimit: 5 } },
              y: { grace: 1, ticks: { precision: 0, maxTicksLimit: 6 } },
            },
          },
        });
      },
    };
  });
});

// Prefetch: as a finger or mouse button goes down on a link inside [data-prefetch] (the bottom
// nav, the sidebar, the day arrows), ask the service worker to start loading its page, so it's on
// its way before the tap ends (see sw.js). Only when the worker is in charge (without it this
// would just be a second request). Links elsewhere aren't prefetched: a finger landing on a list
// to scroll it shouldn't load pages. A tap fires touchstart and then mousedown: one is enough.
let lastPrefetch = { href: "", at: 0 };
function prefetch(event) {
  const link = event.target.closest?.("[data-prefetch] a[href]");
  if (!link || link.hasAttribute("download") || !navigator.serviceWorker?.controller) return;
  if (link.closest('[hx-boost="false"]')) return;
  const url = new URL(link.href);
  url.hash = "";
  if (url.origin !== location.origin) return;
  if (url.href === lastPrefetch.href && Date.now() - lastPrefetch.at < 2000) return;
  lastPrefetch = { href: url.href, at: Date.now() };
  fetch(url, { headers: { "HX-Request": "true", "HX-Boosted": "true", "X-Prefetch": "1" } }).catch(() => {});
}
document.addEventListener("touchstart", prefetch, { passive: true });
document.addEventListener("mousedown", prefetch);

if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => navigator.serviceWorker.register("/sw.js"));
}
