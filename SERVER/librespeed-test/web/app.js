"use strict";

(async function () {
  const byId = (id) => document.getElementById(id);
  const status = byId("status");
  const start = byId("start");
  const stop = byId("stop");
  const progress = byId("progress");
  const network = byId("network-type");
  const pendingActions = byId("pending-actions");
  const retrySave = byId("retry-save");
  const pendingKey = "librespeed:pending-result";
  const savedKey = "librespeed:last-result-id";
  const fields = { dlStatus: "download", ulStatus: "upload", pingStatus: "ping", jitterStatus: "jitter" };
  let engine = null;
  let last = null;
  let watchdog = null;
  let running = false;
  let settings;
  let pending = null;
  let saving = false;
  let startedAt;
  let startedTick;
  let measurementId;

  function sessionValue(key, value) {
    try {
      if (value === undefined) return sessionStorage.getItem(key);
      if (value === null) sessionStorage.removeItem(key);
      else sessionStorage.setItem(key, value);
    } catch (error) { console.warn("Session storage is unavailable"); }
    return null;
  }

  function createMeasurementId() {
    const bytes = new Uint8Array(16);
    // getRandomValues also works on the current HTTP/IP demo.
    crypto.getRandomValues(bytes);
    bytes[6] = (bytes[6] & 15) | 64;
    bytes[8] = (bytes[8] & 63) | 128;
    const hex = Array.from(bytes, (value) => value.toString(16).padStart(2, "0")).join("");
    return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
  }

  function deviceInfo() {
    const ua = navigator.userAgent;
    const ios = /iPhone|iPad|iPod/.test(ua) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
    const platform = ios ? "ios" : /Android/.test(ua) ? "android" : /Windows|Macintosh|Linux/.test(ua) ? "desktop" : "other";
    const browser = /Edg\/|EdgiOS|EdgA/.test(ua) ? "edge" : /Firefox|FxiOS/.test(ua) ? "firefox" :
      /Chrome|CriOS/.test(ua) ? "chrome" : /Safari/.test(ua) ? "safari" : "other";
    return { device_platform: platform, browser_family: browser };
  }

  async function requestJSON(url, options = {}) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 12000);
    try {
      const response = await fetch(url, { ...options, cache: "no-store", signal: controller.signal });
      if (!response.ok) {
        const error = new Error("Request failed");
        error.status = response.status;
        throw error;
      }
      return await response.json();
    } finally { clearTimeout(timeout); }
  }

  function disposeEngine() {
    clearTimeout(watchdog);
    if (engine) {
      clearInterval(engine.updater);
      if (engine.worker) engine.worker.terminate();
      engine = null;
    }
  }

  function renderStoredResult(result) {
    const mapping = { download_mbps: "download", upload_mbps: "upload", ping_ms: "ping", jitter_ms: "jitter" };
    for (const key of Object.keys(mapping)) {
      if (!Number.isFinite(result[key]) || result[key] < 0) throw new Error("Invalid stored result");
    }
    Object.entries(mapping).forEach(([key, id]) => { byId(id).textContent = result[key].toFixed(2); });
  }

  async function savePending() {
    if (!pending || saving) return;
    saving = true;
    start.disabled = true;
    retrySave.disabled = true;
    byId("discard-pending").disabled = true;
    network.disabled = true;
    pendingActions.hidden = true;
    let saved = false;
    setStatus("saving", "Đo xong. Đang lưu kết quả…");
    try {
      const receipt = await requestJSON("/api/v1/measurements", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(pending)
      });
      if (!receipt.database_saved || receipt.measurement_id !== pending.measurement_id) throw new Error("Unexpected save receipt");
      saved = true;
      const result = await requestJSON(`/api/v1/measurements/${encodeURIComponent(receipt.measurement_id)}`);
      if (result.measurement_id !== pending.measurement_id) throw new Error("Unexpected result ID");
      renderStoredResult(result);
      sessionValue(savedKey, result.measurement_id);
      sessionValue(pendingKey, null);
      pending = null;
      progress.value = 100;
      setStatus("completed", "Đã lưu và tải lại kết quả.");
    } catch (error) {
      clearMetrics();
      const message = error.status === 422 ? "Dữ liệu kết quả chưa hợp lệ. Hãy bỏ bản chờ và đo lại." :
        error.status === 409 ? "Mã lượt đo bị xung đột. Hãy bỏ bản chờ và đo lại." : saved ?
          "Kết quả đã lưu nhưng chưa tải lại được. Hãy thử lại." :
          "Chưa xác nhận lưu được kết quả. Bạn có thể thử lưu lại mà không cần đo lại.";
      setStatus("save-failed", message);
    } finally {
      saving = false;
      retrySave.disabled = false;
      byId("discard-pending").disabled = false;
      pendingActions.hidden = !pending;
      start.disabled = Boolean(pending);
      start.textContent = "Đo lại";
      network.disabled = Boolean(pending);
    }
  }

  function setStatus(state, message) {
    status.dataset.state = state;
    status.textContent = message;
  }

  function clearMetrics() {
    Object.values(fields).forEach((id) => { byId(id).textContent = "—"; });
    progress.value = 0;
  }

  function finish(state, message) {
    running = false;
    disposeEngine();
    start.disabled = false;
    stop.disabled = true;
    network.disabled = false;
    start.textContent = "Đo lại";
    if (state === "completed") progress.value = 100;
    else clearMetrics();
    setStatus(state, message);
  }

  function abort(message, state = "aborted") {
    if (!running) return;
    try { engine.abort(); } finally { finish(state, message); }
  }

  function validResult(data) {
    if (!data) return false;
    return Object.keys(fields).every((key) => {
      const value = Number(data[key]);
      return data[key] !== null && String(data[key]).trim() !== "" && Number.isFinite(value) && (key === "jitterStatus" ? value >= 0 : value > 0);
    });
  }

  byId("server").textContent = location.host;
  try { pending = JSON.parse(sessionValue(pendingKey) || "null"); } catch (error) { sessionValue(pendingKey, null); }
  if (pending && !/^[0-9a-f-]{36}$/i.test(pending.measurement_id || "")) {
    pending = null;
    sessionValue(pendingKey, null);
  }
  try {
    if (typeof Worker === "undefined" || typeof Speedtest !== "function") {
      throw new Error("Trình duyệt chưa tải được bộ đo. Hãy tải lại trang hoặc thử trình duyệt khác.");
    }
    const responses = await Promise.all([
      requestJSON("/test-config.json"), requestJSON("/api/v1/health/ready")
    ]);
    settings = responses[0];
    start.disabled = Boolean(pending);
    network.disabled = Boolean(pending);
    pendingActions.hidden = !pending;
    setStatus(pending ? "save-failed" : "ready", pending ?
      "Có kết quả đang chờ lưu hoặc tải lại. Hãy thử lưu lại." : "Sẵn sàng đo và lưu kết quả.");
    const lastSaved = sessionValue(savedKey);
    if (!pending && /^[0-9a-f-]{36}$/i.test(lastSaved || "")) {
      try {
        const result = await requestJSON(`/api/v1/measurements/${encodeURIComponent(lastSaved)}`);
        if (result.measurement_id !== lastSaved) throw new Error("Unexpected result ID");
        renderStoredResult(result);
        progress.value = 100;
        setStatus("completed", "Đã tải lại kết quả gần nhất đã lưu.");
      } catch (error) { if (error.status === 404) sessionValue(savedKey, null); }
    }
  } catch (error) {
    pendingActions.hidden = !pending;
    setStatus("failed", "Chưa kết nối được máy chủ đo hoặc máy chủ lưu kết quả. Hãy tải lại trang.");
  }

  start.addEventListener("click", () => {
    if (running || saving || pending || !settings) return;
    clearMetrics();
    last = null;
    running = true;
    start.disabled = true;
    stop.disabled = false;
    network.disabled = true;
    setStatus("running", "Đang bắt đầu phép đo…");
    try { measurementId = createMeasurementId(); } catch (error) {
      finish("failed", "Không tạo được mã lượt đo. Hãy thử trình duyệt khác.");
      return;
    }
    startedAt = new Date().toISOString();
    startedTick = performance.now();
    engine = new Speedtest();
    Object.entries(settings).forEach(([key, value]) => engine.setParameter(key, value));
    engine.onupdate = (data) => {
      if (!running) return;
      last = data;
      // Keep final metrics off-screen until they have been saved and fetched from the API.
      const phase = { 1: "Đang đo tải xuống…", 2: "Đang đo Ping và Jitter…", 3: "Đang đo tải lên…" }[data.testState];
      if (phase) setStatus("running", phase);
      if (data.testState === 2) progress.value = 10 * data.pingProgress;
      if (data.testState === 1) progress.value = 10 + 45 * data.dlProgress;
      if (data.testState === 3) progress.value = 55 + 45 * data.ulProgress;
    };
    engine.onend = (aborted) => {
      if (!running) return;
      if (aborted) finish("aborted", "Đã dừng. Bạn có thể bắt đầu một lượt đo mới.");
      else if (validResult(last)) {
        running = false;
        disposeEngine();
        stop.disabled = true;
        const configKeys = ["test_order", "count_ping", "time_dl_max", "time_ul_max", "time_dlGraceTime", "time_ulGraceTime", "time_auto", "enable_quirks"];
        const requested = Object.fromEntries(configKeys.map((key) => [key, settings[key]]));
        requested.overheadCompensationFactor = settings.overheadCompensationFactor ?? 1.06;
        pending = {
          measurement_id: measurementId, download_mbps: Number(last.dlStatus), upload_mbps: Number(last.ulStatus),
          ping_ms: Number(last.pingStatus), jitter_ms: Number(last.jitterStatus),
          started_at: startedAt, ended_at: new Date().toISOString(), duration_ms: Math.max(1, Math.round(performance.now() - startedTick)),
          network_type: network.value, ...deviceInfo(), requested_config: requested
        };
        sessionValue(pendingKey, JSON.stringify(pending));
        savePending();
      }
      else finish("failed", "Lượt đo chưa có đủ kết quả hợp lệ. Hãy kiểm tra kết nối và đo lại.");
    };
    try {
      engine.start();
      engine.worker.addEventListener("error", () => abort("Bộ đo gặp lỗi. Hãy tải lại trang và thử lại.", "failed"));
      watchdog = setTimeout(() => abort("Phép đo hết thời gian chờ. Hãy kiểm tra mạng và thử lại.", "failed"), 90000);
    } catch (error) {
      console.error(error);
      abort("Không khởi động được phép đo. Hãy tải lại trang và thử lại.", "failed");
    }
  });

  stop.addEventListener("click", () => abort("Đã dừng. Bạn có thể bắt đầu một lượt đo mới."));
  retrySave.addEventListener("click", savePending);
  byId("discard-pending").addEventListener("click", () => {
    if (saving) return;
    pending = null;
    sessionValue(pendingKey, null);
    pendingActions.hidden = true;
    start.disabled = !settings;
    network.disabled = false;
    clearMetrics();
    setStatus("ready", "Đã bỏ bản chờ trên trình duyệt. Bạn có thể đo lượt mới.");
  });
  window.addEventListener("offline", () => abort("Kết nối mạng bị gián đoạn. Hãy kết nối lại và đo lại.", "failed"));
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) abort("Lượt đo đã dừng khi trang chạy nền. Hãy giữ trang mở và đo lại.");
  });
})();
