// Neckar Pegel: loads /api/dashboard and fills the page. No framework, no build step.
// All times from the API are UTC; they are shown in German local time.
"use strict";

(() => {
  const TZ = "Europe/Berlin";
  const NS = "http://www.w3.org/2000/svg";
  const fmtTime = new Intl.DateTimeFormat("de-DE", { timeZone: TZ, hour: "2-digit", minute: "2-digit" });
  const fmtDay = new Intl.DateTimeFormat("de-DE", { timeZone: TZ, weekday: "short" });
  const fmtHour = new Intl.DateTimeFormat("de-DE", { timeZone: TZ, hour: "numeric", hourCycle: "h23" });
  const localHour = (ms) => Number(fmtHour.formatToParts(ms).find((p) => p.type === "hour").value);
  const fmtDate = new Intl.DateTimeFormat("de-DE", { timeZone: TZ, day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
  const $ = (id) => document.getElementById(id);

  let latest = null;     // last successful API answer
  let hours = 6;         // selected history window
  let timer = null;

  try {
    const saved = Number(localStorage.getItem("neckar.hours"));
    if ([6, 24, 72].includes(saved)) hours = saved;
  } catch (e) { /* storage may be blocked */ }

  // ---------------------------------------------------------------- helpers
  const num = (x, digits = 0) =>
    x === null || x === undefined ? "–" : x.toLocaleString("de-DE", { minimumFractionDigits: digits, maximumFractionDigits: digits });
  const time = (iso) => fmtTime.format(new Date(iso));
  const minutesAgo = (iso) => Math.max(0, Math.round((Date.now() - Date.parse(iso)) / 60000));

  function ago(iso) {
    const m = minutesAgo(iso);
    if (m < 1) return "gerade eben";
    if (m < 60) return `vor ${m} Min.`;
    const h = Math.floor(m / 60);
    if (h < 48) return `vor ${h} Std.`;
    return `vor ${Math.floor(h / 24)} Tagen`;
  }

  function compass(deg) {
    const names = ["N", "NO", "O", "SO", "S", "SW", "W", "NW"];
    return names[Math.round(((deg % 360) + 360) % 360 / 45) % 8];
  }

  function trendText(t, unit = "cm") {
    if (!t) return "keine Daten";
    const sign = t.change > 0 ? "+" : t.change < 0 ? "−" : "±";
    return `${t.arrow} ${t.text}, ${sign}${num(Math.abs(t.change))} ${unit}`;
  }

  function el(tag, attrs = {}, text) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function svg(tag, attrs = {}, text) {
    const node = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
    if (text !== undefined) node.textContent = text;
    return node;
  }

  // ------------------------------------------------------------------ alerts
  function renderAlerts(d, error) {
    const box = $("alerts");
    box.replaceChildren();
    const add = (text, kind = "") => box.append(el("p", { class: `alert ${kind}`.trim() }, text));
    if (error) add(error, "error");
    if (!d) return;
    if (d.is_placeholder) add("Testbetrieb: Die Seite zeigt künstliche Beispieldaten, keine echten Messwerte.", "info");
    if (!d.current) add("Für den Pegel Kirchentellinsfurt liegen gerade keine Messwerte vor.", "error");
    else if (d.current.stale) add(`Der letzte Messwert ist ${ago(d.current.time)} eingegangen und damit veraltet. Die Ampel kann falsch sein.`);
    if (!d.forecast) add("Gerade liegt keine Vorhersage vor.");
    else if (d.forecast.stale) add(`Die Vorhersage wurde zuletzt ${ago(d.forecast.issued_at)} berechnet.`);
  }

  // ------------------------------------------------------------------ status
  function renderStatus(d) {
    const card = $("status-card");
    const c = d.current;
    const t = d.thresholds;
    $("scale-low").textContent = `Steg trocken unter ${num(t.low_cm)} cm`;
    $("scale-high").textContent = `Strömung zu stark über ${num(t.high_cm)} cm`;
    if (!c) {
      card.dataset.status = "loading";
      $("status-label").textContent = "Keine Messwerte";
      $("level").textContent = "–";
      return;
    }
    card.dataset.status = c.status.key;
    $("status-label").textContent = c.status.label;
    $("status-detail").textContent = c.status.detail;
    $("level").textContent = num(c.level_cm);
    $("hero-trend").textContent = c.trend ? `${c.trend.arrow} ${c.trend.text}` : "";
    $("trend").textContent = trendText(c.trend);
    $("discharge").textContent = c.discharge_m3s === null ? "–" : `${num(c.discharge_m3s, 1)} m³/s`;

    // Scale from 60 cm below the lower to 60 cm above the upper threshold.
    const lo = t.low_cm - 60, hi = t.high_cm + 60, span = hi - lo;
    const pct = (v) => ((Math.min(hi, Math.max(lo, v)) - lo) / span) * 100;
    const stops = [
      ["var(--stop-zone)", lo, t.low_cm], ["var(--caution-zone)", t.low_cm, t.low_cm + t.margin_cm],
      ["var(--ok-zone)", t.low_cm + t.margin_cm, t.high_cm - t.margin_cm],
      ["var(--caution-zone)", t.high_cm - t.margin_cm, t.high_cm], ["var(--stop-zone)", t.high_cm, hi],
    ].map(([color, a, b]) => `${color} ${pct(a)}% ${pct(b)}%`).join(", ");
    $("scale-bar").style.background = `linear-gradient(to right, ${stops})`;
    const marker = $("scale-marker");
    marker.style.left = `${pct(c.level_cm)}%`;
    marker.style.display = "block";
  }

  function renderFresh(d) {
    const box = $("fresh");
    if (!d || !d.current) { box.dataset.state = "old"; $("fresh-text").textContent = "Kein aktueller Messwert"; return; }
    box.dataset.state = d.current.stale ? "old" : "ok";
    $("fresh-text").textContent = `Messwert von ${time(d.current.time)} Uhr · ${ago(d.current.time)}`;
  }

  // ------------------------------------------------------------------- chart
  function renderChart() {
    const box = $("chart");
    box.replaceChildren();
    const d = latest;
    if (!d) return;
    const fc = d.forecast ? d.forecast.points : [];
    const nowMs = d.current ? Date.parse(d.current.time) : Date.parse(d.generated_at);
    const start = nowMs - hours * 3600e3;
    const hist = d.history.filter((p) => Date.parse(p.time) >= start && p.level_cm !== null);
    if (!hist.length && !fc.length) { box.append(el("p", { class: "chart-empty" }, "Noch keine Daten für diesen Zeitraum.")); return; }

    const width = Math.max(300, box.clientWidth);
    const height = window.matchMedia("(max-width: 720px)").matches ? 200 : 280;
    const m = { left: 40, right: 54, top: 14, bottom: 26 };
    const end = Math.max(nowMs + 3600e3, ...fc.map((p) => Date.parse(p.time)));
    const values = [...hist.map((p) => p.level_cm), ...fc.flatMap((p) => [p.lower_cm ?? p.level_cm, p.upper_cm ?? p.level_cm])];
    let yMin = Math.min(...values), yMax = Math.max(...values);
    const pad = Math.max(5, (yMax - yMin) * 0.15);
    yMin -= pad; yMax += pad;
    const x = (ms) => m.left + ((ms - start) / (end - start)) * (width - m.left - m.right);
    const y = (v) => m.top + (1 - (v - yMin) / (yMax - yMin)) * (height - m.top - m.bottom);

    const root = svg("svg", { viewBox: `0 0 ${width} ${height}`, role: "img",
      "aria-label": `Wasserstand der letzten ${hours} Stunden und Vorhersage` });

    // Grid and y labels
    const step = niceStep((yMax - yMin) / 4);
    for (let v = Math.ceil(yMin / step) * step; v <= yMax; v += step) {
      root.append(svg("line", { x1: m.left, x2: width - m.right, y1: y(v), y2: y(v), stroke: "#eef1f5" }));
      root.append(svg("text", { x: m.left - 6, y: y(v) + 4, "text-anchor": "end" }, num(v)));
    }
    // Thresholds, only when inside the visible range
    for (const [v, label] of [[d.thresholds.low_cm, "untere Grenze"], [d.thresholds.high_cm, "obere Grenze"]]) {
      if (v > yMin && v < yMax) {
        root.append(svg("line", { x1: m.left, x2: width - m.right, y1: y(v), y2: y(v), stroke: "#b87d00", "stroke-width": 1.5, "stroke-dasharray": "2 4" }));
        root.append(svg("text", { x: m.left + 4, y: y(v) - 4, class: "limit-label" }, `${label} ${num(v)} cm`));
      }
    }
    // X labels
    const tick = hours <= 6 ? 2 : hours <= 24 ? 6 : 12;
    const first = new Date(start); first.setUTCMinutes(0, 0, 0);
    for (let t = first.getTime() + 3600e3; t <= end; t += 3600e3) {
      const local = localHour(t);
      if (local % tick !== 0 || Math.abs(x(t) - x(nowMs)) < 34) continue;
      const label = hours > 24 && local === 0 ? fmtDay.format(t) : `${String(local).padStart(2, "0")}:00`;
      root.append(svg("text", { x: x(t), y: height - 6, "text-anchor": "middle" }, label));
    }
    // Band, forecast and measured line
    const withBand = fc.filter((p) => p.lower_cm !== null && p.upper_cm !== null);
    if (withBand.length && hist.length) {
      const last = hist[hist.length - 1];
      const upper = [[Date.parse(last.time), last.level_cm], ...withBand.map((p) => [Date.parse(p.time), p.upper_cm])];
      const lower = [...withBand.map((p) => [Date.parse(p.time), p.lower_cm])].reverse();
      const pts = [...upper, ...lower, [Date.parse(last.time), last.level_cm]];
      root.append(svg("path", { d: "M" + pts.map(([t, v]) => `${x(t).toFixed(1)},${y(v).toFixed(1)}`).join("L") + "Z", fill: "var(--band)" }));
      const lastBand = withBand[withBand.length - 1];
      root.append(svg("text", { x: width - m.right + 4, y: y(lastBand.upper_cm) + 4, class: "band-label" }, `${num(lastBand.upper_cm)} cm`));
      root.append(svg("text", { x: width - m.right + 4, y: y(lastBand.lower_cm) + 4, class: "band-label" }, `${num(lastBand.lower_cm)} cm`));
    }
    if (fc.length) {
      const pts = (hist.length ? [hist[hist.length - 1]] : []).concat(fc);
      root.append(svg("polyline", { points: pts.map((p) => `${x(Date.parse(p.time)).toFixed(1)},${y(p.level_cm).toFixed(1)}`).join(" "),
        fill: "none", stroke: "var(--blue)", "stroke-width": 2.5, "stroke-dasharray": "7 5" }));
    }
    for (const segment of segments(hist)) {
      root.append(svg("polyline", { points: segment.map((p) => `${x(Date.parse(p.time)).toFixed(1)},${y(p.level_cm).toFixed(1)}`).join(" "),
        fill: "none", stroke: "var(--ink)", "stroke-width": 2.5, "stroke-linejoin": "round" }));
    }
    // "jetzt"
    root.append(svg("line", { x1: x(nowMs), x2: x(nowMs), y1: m.top, y2: height - m.bottom, stroke: "#8795a1" }));
    root.append(svg("text", { x: x(nowMs), y: height - 6, "text-anchor": "middle", class: "now-label" }, "jetzt"));

    // Hover / touch: nearest value
    const cursor = svg("line", { y1: m.top, y2: height - m.bottom, stroke: "var(--navy)", "stroke-width": 1, visibility: "hidden" });
    root.append(cursor);
    const tip = el("div", { class: "tooltip", hidden: "" });
    const all = [...hist.map((p) => ({ ...p, kind: "gemessen" })), ...fc.map((p) => ({ ...p, kind: "Vorhersage" }))];
    root.addEventListener("pointermove", (ev) => {
      const r = root.getBoundingClientRect();
      const px = ((ev.clientX - r.left) / r.width) * width;
      let best = null;
      for (const p of all) { const dx = Math.abs(x(Date.parse(p.time)) - px); if (!best || dx < best.dx) best = { p, dx }; }
      if (!best || best.dx > 30) { cursor.setAttribute("visibility", "hidden"); tip.hidden = true; return; }
      const px2 = x(Date.parse(best.p.time));
      cursor.setAttribute("x1", px2); cursor.setAttribute("x2", px2); cursor.setAttribute("visibility", "visible");
      const range = best.p.lower_cm != null ? ` (${num(best.p.lower_cm)} bis ${num(best.p.upper_cm)})` : "";
      tip.textContent = `${fmtDate.format(new Date(best.p.time))} · ${num(best.p.level_cm)} cm ${best.p.kind}${range}`;
      tip.style.left = `${(px2 / width) * 100}%`;
      tip.style.top = `${(y(best.p.level_cm) / height) * r.height - 8}px`;
      tip.hidden = false;
    });
    root.addEventListener("pointerleave", () => { cursor.setAttribute("visibility", "hidden"); tip.hidden = true; });
    box.append(root, tip);
  }

  function niceStep(raw) {
    const p = 10 ** Math.floor(Math.log10(raw));
    return [1, 2, 5, 10].map((f) => f * p).find((s) => s >= raw) || 10 * p;
  }

  // Break the measured line where more than an hour of data is missing.
  function segments(points) {
    const out = [];
    let cur = [];
    for (const p of points) {
      if (cur.length && Date.parse(p.time) - Date.parse(cur[cur.length - 1].time) > 3600e3) { out.push(cur); cur = []; }
      cur.push(p);
    }
    if (cur.length) out.push(cur);
    return out;
  }

  // ------------------------------------------------------------------- leads
  function renderLeads(d) {
    const box = $("leads");
    box.replaceChildren();
    const leads = d.forecast ? d.forecast.leads : [];
    for (const l of leads) {
      const tile = el("div", { class: "lead", "data-status": l.status });
      tile.append(
        el("span", { class: "when" }, `${time(l.time)} Uhr · in ${l.hours} h`),
        el("span", { class: "value" }, `${num(l.level_cm)} cm`),
        el("span", { class: "range" }, l.lower_cm !== null ? `${num(l.lower_cm)} bis ${num(l.upper_cm)} cm` : ""),
      );
      box.append(tile);
    }
    if (!leads.length) box.append(el("p", { class: "muted" }, "Gerade liegt keine Vorhersage vor."));
    const maxLead = Math.max(0, ...leads.map((l) => l.hours));
    $("leads-note").textContent = maxLead < 24 && d.forecast
      ? "Vorhersagen bis 24 Stunden und weiter kommen mit dem trainierten Modell. Bis dahin wird der aktuelle Wert fortgeschrieben."
      : "";
  }

  // ----------------------------------------------------------------- weather
  function renderWeather(d) {
    const w = d.weather;
    if (!w) { $("w-source").textContent = "Noch keine Wetterdaten."; return; }
    $("w-temp").textContent = w.temperature_c === null ? "–" : `${num(w.temperature_c, 1)} °C`;
    $("w-rain").textContent = w.rain_3h_mm === null ? "–" : `${num(w.rain_3h_mm, 1)} mm`;
    $("w-prob").textContent = w.rain_probability_pct === null ? "" : `${num(w.rain_probability_pct)} % Chance`;
    $("w-wind").textContent = w.wind_kmh === null ? "–" : `${num(w.wind_kmh)} km/h`;
    $("w-gusts").textContent = [w.wind_direction_deg !== null ? `aus ${compass(w.wind_direction_deg)}` : "",
      w.gusts_kmh !== null ? `Böen ${num(w.gusts_kmh)} km/h` : ""].filter(Boolean).join(" · ");
    const arrow = $("w-arrow");
    arrow.style.visibility = w.wind_direction_deg === null ? "hidden" : "visible";
    // The arrow points where the wind blows to (opposite of where it comes from).
    if (w.wind_direction_deg !== null) arrow.style.transform = `rotate(${(w.wind_direction_deg + 180) % 360}deg)`;
    $("w-source").textContent = `Quelle: Open-Meteo, Vorhersage von ${time(w.issued_at)} Uhr`;
  }

  // ---------------------------------------------------------------- upstream
  function renderUpstream(d) {
    const list = $("flow");
    list.replaceChildren();
    const item = (cls, name, values, trend) => {
      const li = el("li", { class: `station ${cls}` });
      li.append(el("span", { class: "dot", "aria-hidden": "true" }), el("span", { class: "name" }, name),
        el("span", { class: "values" }, values), el("span", { class: "st-trend" }, trend));
      list.append(li);
    };
    for (const s of d.upstream) {
      const parts = [];
      if (s.kind !== "tributary" && s.level_cm !== null) parts.push(`${num(s.level_cm)} cm`);
      if (s.discharge_m3s !== null) parts.push(`${num(s.discharge_m3s, 1)} m³/s`);
      const name = s.kind === "tributary" ? `+ ${s.name}` : s.name;
      const trend = !s.time ? "keine Daten" : s.kind === "tributary" ? "Zufluss in Tübingen" : trendText(s.trend).split(",")[0];
      item(s.kind, name, parts.join(" · ") || "–", trend);
    }
    const c = d.current;
    item("target", "Kirchentellinsfurt",
      c ? [`${num(c.level_cm)} cm`, c.discharge_m3s !== null ? `${num(c.discharge_m3s, 1)} m³/s` : ""].filter(Boolean).join(" · ") : "–",
      "Vorhersagepegel");
  }

  // ------------------------------------------------------------------- load
  async function load() {
    try {
      const res = await fetch("/api/dashboard", { cache: "no-store" });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(body.error || "Daten können gerade nicht geladen werden.");
      latest = body;
      renderAll(null);
    } catch (err) {
      renderAlerts(latest, `${err.message || "Daten können gerade nicht geladen werden."} Wir versuchen es gleich noch einmal.`);
    } finally {
      clearTimeout(timer);
      timer = setTimeout(load, ((latest && latest.refresh_seconds) || 60) * 1000);
    }
  }

  function renderAll(error) {
    const d = latest;
    renderAlerts(d, error);
    renderFresh(d);
    renderStatus(d);
    renderChart();
    renderLeads(d);
    renderWeather(d);
    renderUpstream(d);
    $("model-note").textContent = d.forecast && d.forecast.note ? d.forecast.note : "";
  }

  // ------------------------------------------------------------ interaction
  function selectHours(h) {
    hours = h;
    document.querySelectorAll(".segmented button").forEach((b) => b.setAttribute("aria-pressed", String(Number(b.dataset.hours) === h)));
    try { localStorage.setItem("neckar.hours", String(h)); } catch (e) { /* ignore */ }
    renderChart();
  }

  function setupFeedback() {
    const form = $("fb-form"), open = $("fb-open"), result = $("fb-result"), submit = $("fb-submit");
    open.addEventListener("click", () => {
      form.hidden = !form.hidden;
      open.setAttribute("aria-expanded", String(!form.hidden));
      if (!form.hidden) $("fb-category").focus();
    });
    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      submit.disabled = true;
      result.className = "fb-result";
      const payload = {
        category: $("fb-category").value || null,
        comment: $("fb-comment").value,
        email: $("fb-email").value,
        website: $("fb-website").value,
        shown_level_cm: latest && latest.current ? latest.current.level_cm : null,
        shown_observed_at: latest && latest.current ? latest.current.time : null,
        shown_issued_at: latest && latest.forecast ? latest.forecast.issued_at : null,
      };
      try {
        const res = await fetch("/api/feedback", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
        const body = await res.json().catch(() => ({}));
        result.textContent = body.message || "Die Meldung konnte gerade nicht gesendet werden.";
        if (res.ok && body.ok) { $("fb-comment").value = ""; $("fb-email").value = ""; $("fb-category").value = ""; }
        else result.classList.add("error");
      } catch (e) {
        result.textContent = "Die Meldung konnte gerade nicht gesendet werden. Bitte später erneut versuchen.";
        result.classList.add("error");
      } finally {
        submit.disabled = false;
      }
    });
  }

  document.addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll(".segmented button").forEach((b) => b.addEventListener("click", () => selectHours(Number(b.dataset.hours))));
    selectHours(hours);
    setupFeedback();
    let resizeTimer = null;
    window.addEventListener("resize", () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(renderChart, 150); });
    document.addEventListener("visibilitychange", () => { if (!document.hidden) load(); });
    setInterval(() => { if (latest) { renderFresh(latest); renderAlerts(latest, null); } }, 60000);
    load();
  });
})();
