// Neckar Pegel: loads /api/dashboard and fills the page. No framework, no build step.
// All times from the API are UTC; they are shown in German local time.
"use strict";

(() => {
  const TZ = "Europe/Berlin";
  const NS = "http://www.w3.org/2000/svg";
  const fmtTime = new Intl.DateTimeFormat("de-DE", { timeZone: TZ, hour: "2-digit", minute: "2-digit" });
  const fmtDay = new Intl.DateTimeFormat("de-DE", { timeZone: TZ, weekday: "short" });
  const fmtHour = new Intl.DateTimeFormat("de-DE", { timeZone: TZ, hour: "numeric", hourCycle: "h23" });
  const fmtDate = new Intl.DateTimeFormat("de-DE", { timeZone: TZ, weekday: "short", hour: "2-digit", minute: "2-digit" });
  const fmtClock = new Intl.DateTimeFormat("de-DE", { timeZone: TZ, hour: "2-digit", minute: "2-digit", second: "2-digit" });
  const localHour = (ms) => Number(fmtHour.formatToParts(ms).find((p) => p.type === "hour").value);
  const $ = (id) => document.getElementById(id);
  const MOBILE = window.matchMedia("(max-width: 720px)");
  const NEAR_CM = 20; // a distance below this counts as "close to the limit"

  const state = { data: null, hours: 6, view: "limits", timer: null, error: null };

  try {
    const saved = Number(localStorage.getItem("neckar.hours"));
    if ([6, 24, 72].includes(saved)) state.hours = saved;
    const view = localStorage.getItem("neckar.view");
    if (view === "limits" || view === "detail") state.view = view;
  } catch (e) { /* storage may be blocked */ }

  // ---------------------------------------------------------------- helpers
  const isNum = (x) => typeof x === "number" && Number.isFinite(x);
  const num = (x, digits = 0) =>
    !isNum(x) ? "–" : x.toLocaleString("de-DE", { minimumFractionDigits: digits, maximumFractionDigits: digits });
  const NB = "\u00a0"; // keep number and unit on one line
  const cm = (x) => `${num(x)}${NB}cm`;
  const time = (iso) => fmtTime.format(new Date(iso));
  const minutesAgo = (iso) => Math.max(0, Math.round((Date.now() - Date.parse(iso)) / 60000));
  const signed = (x) => (Math.round(x) === 0 ? "±0" : `${x > 0 ? "+" : "−"}${num(Math.abs(x))}`);

  function ago(iso) {
    const m = minutesAgo(iso);
    if (m < 1) return "gerade eben";
    if (m < 60) return `vor ${m} Min.`;
    const h = Math.floor(m / 60);
    if (h < 48) return `vor ${h} Std.`;
    return `vor ${Math.floor(h / 24)} Tagen`;
  }

  function compass(deg) {
    const names = ["Nord", "Nordost", "Ost", "Südost", "Süd", "Südwest", "West", "Nordwest"];
    return names[Math.round((((deg % 360) + 360) % 360) / 45) % 8];
  }

  function trendText(t) {
    if (!t) return "keine Daten";
    return `${t.arrow} ${t.text}, ${signed(t.change)} cm`;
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

  const ICONS = {
    warn: "M12 4 2.5 20h19L12 4zM12 10v4.5M12 17.5v.5",
    info: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM12 11v5.5M12 7.5v.5",
  };
  function icon(kind) {
    const s = svg("svg", { viewBox: "0 0 24 24", "aria-hidden": "true" });
    s.append(svg("path", { d: ICONS[kind] }));
    return s;
  }

  const BADGES = {
    ok: "M6.5 12.5l3.8 3.8 7.2-8.3",
    caution: "M12 6.5v7M12 17.3v.2",
    stop: "M7.5 7.5l9 9M16.5 7.5l-9 9",
    loading: "M12 6v6l4 2",
  };

  // Distance of a level to both limits; negative means outside.
  function distances(level, t) {
    return { low: level - t.low_cm, high: t.high_cm - level };
  }
  const distState = (d) => (d < 0 ? "over" : d < NEAR_CM ? "near" : "ok");

  // First moment the forecast leaves the allowed range (line), or the band touches a limit.
  function forecastRisk(d) {
    if (!d.forecast || !d.current) return null;
    const t = d.thresholds;
    const cur = d.current.level_cm;
    if (cur < t.low_cm || cur > t.high_cm) return null; // already outside, the status says so
    for (const p of d.forecast.points) {
      if (p.level_cm > t.high_cm) return { kind: "warn", side: "high", time: p.time };
      if (p.level_cm < t.low_cm) return { kind: "warn", side: "low", time: p.time };
    }
    for (const p of d.forecast.points) {
      if (isNum(p.upper_cm) && p.upper_cm > t.high_cm) return { kind: "info", side: "high", time: p.time };
      if (isNum(p.lower_cm) && p.lower_cm < t.low_cm) return { kind: "info", side: "low", time: p.time };
    }
    return null;
  }

  // ------------------------------------------------------------------ alerts
  function renderAlerts() {
    const d = state.data;
    const box = $("alerts");
    box.replaceChildren();
    const add = (kind, strong, text) => {
      const p = el("p", { class: `alert ${kind}` });
      const body = el("span");
      if (strong) body.append(el("strong", {}, strong + " "));
      body.append(document.createTextNode(text));
      p.append(icon(kind === "info" ? "info" : "warn"), body);
      box.append(p);
    };
    if (state.error) add("error", "Verbindung gestört.", `${state.error} Wir versuchen es gleich noch einmal.`);
    if (!d) return;
    if (d.is_placeholder) add("info", "Testbetrieb.", "Die Seite zeigt künstliche Beispieldaten, keine echten Messwerte.");
    if (!d.current) add("error", "Keine Messwerte.", "Für den Pegel Kirchentellinsfurt liegen gerade keine Messwerte vor.");
    else if (d.current.stale) add("warn", "Veralteter Messwert.", `Der letzte Wert ist ${ago(d.current.time)} eingegangen. Die Ampel kann falsch sein.`);
    if (!d.forecast) add("warn", "", "Gerade liegt keine Vorhersage vor.");
    else if (d.forecast.stale) add("warn", "Veraltete Vorhersage.", `Sie wurde zuletzt ${ago(d.forecast.issued_at)} berechnet.`);
    const risk = forecastRisk(d);
    if (risk) {
      const limit = risk.side === "high" ? `die Obergrenze (${cm(d.thresholds.high_cm)})` : `die Untergrenze (${cm(d.thresholds.low_cm)})`;
      if (risk.kind === "warn") add("warn", "Achtung.", `Laut Vorhersage ist gegen ${time(risk.time)} Uhr ${limit} erreicht.`);
      else add("info", "Im Blick behalten.", `Im Rahmen der üblichen Schwankung könnte bis ${time(risk.time)} Uhr ${limit} erreicht werden.`);
    }
  }

  // ------------------------------------------------------------------ status
  function renderStatus() {
    const d = state.data;
    const card = $("status-card");
    const c = d.current;
    const t = d.thresholds;
    renderGauge(t, c);
    if (!c) {
      card.dataset.status = "loading";
      $("status-label").textContent = "Keine Messwerte";
      $("status-detail").textContent = "";
      renderDistances(null, t);
      return;
    }
    card.dataset.status = c.status.key;
    $("badge-path").setAttribute("d", BADGES[c.status.key] || BADGES.loading);
    $("status-label").textContent = c.status.label;
    $("status-detail").textContent = c.status.detail;
    $("trend").textContent = trendText(c.trend);
    $("discharge").textContent = isNum(c.discharge_m3s) ? `${num(c.discharge_m3s, 1)}${NB}m³/s` : "–";
    renderDistances(c.level_cm, t);
  }

  function renderDistances(level, t) {
    const fill = (id, value, side) => {
      const box = $(id);
      const [label, value_, sub] = box.children;
      const limit = side === "low" ? t.low_cm : t.high_cm;
      const name = side === "low" ? "Untergrenze" : "Obergrenze";
      if (!isNum(value)) {
        box.removeAttribute("data-state");
        label.textContent = `Bis zur ${name}`; value_.textContent = "–"; sub.textContent = `${name} ${cm(limit)}`;
        return;
      }
      box.dataset.state = distState(value);
      if (value < 0) {
        label.textContent = side === "low" ? "Unter der Untergrenze" : "Über der Obergrenze";
        value_.textContent = cm(-value);
      } else {
        label.textContent = `Bis zur ${name}`;
        value_.textContent = cm(value);
      }
      sub.textContent = `${name} ${cm(limit)}`;
    };
    const dist = isNum(level) ? distances(level, t) : { low: null, high: null };
    fill("dist-low", dist.low, "low");
    fill("dist-high", dist.high, "high");
  }

  // Scale shown in gauge and mini bars: 60 cm below the lower to 60 cm above the upper limit.
  function scaleOf(t) {
    const lo = t.low_cm - 60, hi = t.high_cm + 60;
    const zones = [
      ["--stop-zone", lo, t.low_cm], ["--caution-zone", t.low_cm, t.low_cm + t.margin_cm],
      ["--ok-zone", t.low_cm + t.margin_cm, t.high_cm - t.margin_cm],
      ["--caution-zone", t.high_cm - t.margin_cm, t.high_cm], ["--stop-zone", t.high_cm, hi],
    ];
    const frac = (v) => (Math.min(hi, Math.max(lo, v)) - lo) / (hi - lo);
    const gradient = () => `linear-gradient(to right, ${zones.map(([c, a, b]) => `var(${c}) ${frac(a) * 100}% ${frac(b) * 100}%`).join(", ")})`;
    return { lo, hi, zones, frac, gradient };
  }

  function renderGauge(t, c) {
    const box = $("gauge");
    const sc = scaleOf(t);
    const W = 300, H = 184, cx = 150, cy = 156, r = 114;
    const point = (f, rad = r) => [cx - rad * Math.cos(Math.PI * f), cy - rad * Math.sin(Math.PI * f)];
    const arc = (f1, f2, rad = r) => {
      const [x1, y1] = point(f1, rad), [x2, y2] = point(f2, rad);
      return `M${x1.toFixed(1)},${y1.toFixed(1)} A${rad},${rad} 0 0 1 ${x2.toFixed(1)},${y2.toFixed(1)}`;
    };
    const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, "aria-hidden": "true" });
    root.append(svg("path", { d: arc(0, 1), class: "g-track", fill: "none", "stroke-width": 26, "stroke-linecap": "round" }));
    for (const [color, a, b] of sc.zones) {
      root.append(svg("path", { d: arc(sc.frac(a), sc.frac(b)), fill: "none", style: `stroke: var(${color})`, "stroke-width": 18 }));
    }
    for (const v of [t.low_cm, t.high_cm]) {
      const f = sc.frac(v);
      const [x1, y1] = point(f, r - 13), [x2, y2] = point(f, r + 13), [tx, ty] = point(f, r + 26);
      root.append(svg("line", { x1, y1, x2, y2, class: "g-tick", "stroke-width": 2 }));
      root.append(svg("text", { x: tx, y: ty + 4, "text-anchor": "middle", class: "g-tick-label" }, num(v)));
    }
    root.append(svg("text", { x: cx - r, y: cy + 24, "text-anchor": "middle", class: "g-end" }, "zu niedrig"));
    root.append(svg("text", { x: cx + r, y: cy + 24, "text-anchor": "middle", class: "g-end" }, "zu hoch"));
    if (c) {
      const value = svg("text", { x: cx, y: cy - 30, "text-anchor": "middle", class: "g-value" });
      value.append(svg("tspan", {}, num(c.level_cm)), svg("tspan", { class: "g-unit", dx: 4 }, "cm"));
      root.append(value);
      root.append(svg("text", { x: cx, y: cy - 4, "text-anchor": "middle", class: "g-trend" },
        c.trend ? `${c.trend.arrow} ${c.trend.text} in 3 h` : "Tendenz unbekannt"));
      // Marker: drawn at the left end and rotated along the arc, so it can sweep in.
      const g = svg("g", { class: "g-marker" });
      g.append(svg("circle", { cx: cx - r, cy, r: 13, class: "g-marker-ring" }), svg("circle", { cx: cx - r, cy, r: 6, class: "g-marker-dot" }));
      root.append(g);
      const deg = sc.frac(c.level_cm) * 180;
      const first = !box.dataset.drawn;
      g.style.transform = `rotate(${first ? 0 : deg}deg)`;
      g.style.transformOrigin = `${cx}px ${cy}px`;
      if (first) requestAnimationFrame(() => requestAnimationFrame(() => { g.style.transform = `rotate(${deg}deg)`; }));
      box.dataset.drawn = "1";
      const { low, high } = distances(c.level_cm, t);
      box.setAttribute("aria-label", `Wasserstand ${cm(c.level_cm)}, ${low >= 0 ? `${cm(low)} über der Untergrenze` : `${cm(-low)} unter der Untergrenze`}, ${high >= 0 ? `${cm(high)} unter der Obergrenze` : `${cm(-high)} über der Obergrenze`}.`);
    } else {
      root.append(svg("text", { x: cx, y: cy - 30, "text-anchor": "middle", class: "g-value" }, "–"));
    }
    box.replaceChildren(root);
  }

  function renderFresh() {
    const d = state.data;
    const box = $("fresh");
    if (!d || !d.current) {
      box.dataset.state = "old";
      $("fresh-text").textContent = state.error ? "Keine Verbindung" : "Kein aktueller Messwert";
      return;
    }
    box.dataset.state = d.current.stale || state.error ? "old" : "ok";
    $("fresh-text").textContent = `Messwert von ${time(d.current.time)} Uhr · ${ago(d.current.time)}`;
  }

  function renderSummary() {
    const d = state.data;
    const box = $("chart-summary");
    if (!d.current) { box.textContent = ""; return; }
    const { low, high } = distances(d.current.level_cm, d.thresholds);
    const parts = [`Jetzt ${cm(d.current.level_cm)}.`];
    if (low >= 0 && high >= 0) parts.push(`${cm(low)} über der Untergrenze, ${cm(high)} unter der Obergrenze.`);
    else if (low < 0) parts.push(`${cm(-low)} unter der Untergrenze.`);
    else parts.push(`${cm(-high)} über der Obergrenze.`);
    box.textContent = parts.join(" ");
  }

  // ------------------------------------------------------------------- chart
  function renderChart() {
    const box = $("chart");
    box.replaceChildren();
    const d = state.data;
    if (!d) { box.append(el("div", { class: "chart-skeleton" })); return; }
    const t = d.thresholds;
    const fc = d.forecast ? d.forecast.points.filter((p) => isNum(p.level_cm)) : [];
    const nowMs = d.current ? Date.parse(d.current.time) : Date.parse(d.generated_at);
    const start = nowMs - state.hours * 3600e3;
    const hist = d.history.filter((p) => Date.parse(p.time) >= start && isNum(p.level_cm));
    if (!hist.length && !fc.length) { box.append(el("p", { class: "chart-empty" }, "Für diesen Zeitraum liegen keine Daten vor.")); return; }

    const mobile = MOBILE.matches;
    const width = Math.max(300, box.clientWidth);
    const height = mobile ? 240 : 300;
    const m = { left: 36, right: mobile ? 44 : 56, top: 16, bottom: 26 };
    const end = Math.max(nowMs + 3600e3, ...fc.map((p) => Date.parse(p.time)));
    const values = [...hist.map((p) => p.level_cm), ...fc.flatMap((p) => [p.lower_cm ?? p.level_cm, p.upper_cm ?? p.level_cm])];
    let yMin = Math.min(...values), yMax = Math.max(...values);
    if (state.view === "limits") {
      yMin = Math.min(yMin, t.low_cm - 15);
      yMax = Math.max(yMax, t.high_cm + 15);
    } else {
      const pad = Math.max(4, (yMax - yMin) * 0.2);
      yMin -= pad; yMax += pad;
    }
    const plotR = width - m.right, plotB = height - m.bottom;
    const x = (ms) => m.left + ((ms - start) / (end - start)) * (plotR - m.left);
    const y = (v) => m.top + (1 - (v - yMin) / (yMax - yMin)) * (plotB - m.top);
    const clampY = (v) => Math.min(plotB, Math.max(m.top, y(v)));

    const root = svg("svg", { class: "plot", viewBox: `0 0 ${width} ${height}`, role: "img",
      "aria-label": `Wasserstand der letzten ${state.hours} Stunden und Vorhersage. ${$("chart-summary").textContent}` });
    const defs = svg("defs");
    const clip = svg("clipPath", { id: "plot-area" });
    clip.append(svg("rect", { x: m.left, y: m.top, width: plotR - m.left, height: plotB - m.top, rx: 8 }));
    const grad = svg("linearGradient", { id: "measured-fill", x1: 0, x2: 0, y1: 0, y2: 1 });
    grad.append(svg("stop", { offset: "0%", "stop-color": "#15283a", "stop-opacity": 0.08 }), svg("stop", { offset: "100%", "stop-color": "#15283a", "stop-opacity": 0 }));
    defs.append(clip, grad);
    root.append(defs);
    const zoneLayer = svg("g", { "clip-path": "url(#plot-area)" });
    root.append(zoneLayer);

    // Zones: red outside the limits, amber within the margin, green in between.
    const zones = [
      ["--stop-zone", -1e6, t.low_cm], ["--caution-zone", t.low_cm, t.low_cm + t.margin_cm],
      ["--ok-zone", t.low_cm + t.margin_cm, t.high_cm - t.margin_cm],
      ["--caution-zone", t.high_cm - t.margin_cm, t.high_cm], ["--stop-zone", t.high_cm, 1e6],
    ];
    for (const [color, a, b] of zones) {
      const top = clampY(b), bottom = clampY(a);
      if (bottom - top > 0.5) zoneLayer.append(svg("rect", { x: m.left, y: top, width: plotR - m.left, height: bottom - top, style: `fill: var(${color}); opacity: 0.5` }));
    }

    // Grid and y labels
    const step = niceStep((yMax - yMin) / (mobile ? 4 : 5));
    for (let v = Math.ceil(yMin / step) * step; v <= yMax; v += step) {
      zoneLayer.append(svg("line", { x1: m.left, x2: plotR, y1: y(v), y2: y(v), stroke: "#ffffff", "stroke-opacity": 0.9 }));
      root.append(svg("text", { x: m.left - 6, y: y(v) + 4, "text-anchor": "end" }, num(v)));
    }

    // Limit lines with labels, or arrows at the edge if a limit is off the chart
    const limits = [[t.high_cm, "Obergrenze", "high"], [t.low_cm, "Untergrenze", "low"]];
    for (const [v, label, side] of limits) {
      if (v >= yMin && v <= yMax) {
        root.append(svg("line", { x1: m.left, x2: plotR, y1: y(v), y2: y(v), style: "stroke: var(--stop-light)", "stroke-width": 1.5 }));
        const ty = side === "high" ? y(v) - 6 : y(v) + 14;
        root.append(svg("text", { x: m.left + 6, y: ty, class: "limit-label halo", style: "fill: var(--stop)" }, `${label} ${cm(v)}`));
      } else if (d.current) {
        const dist = Math.abs(v - d.current.level_cm);
        const ty = side === "high" ? m.top + 12 : plotB - 6;
        root.append(svg("text", { x: m.left + 6, y: ty, class: "edge-label halo" },
          `${side === "high" ? "↑" : "↓"} ${label} ${cm(v)}, ${cm(dist)} entfernt`));
      }
    }

    // X labels
    const tick = state.hours <= 6 ? (mobile ? 3 : 2) : state.hours <= 24 ? 6 : 12;
    const first = new Date(start); first.setUTCMinutes(0, 0, 0);
    for (let ms = first.getTime() + 3600e3; ms <= end; ms += 3600e3) {
      const h = localHour(ms);
      if (h % tick !== 0 || Math.abs(x(ms) - x(nowMs)) < 34) continue;
      const label = state.hours > 24 && h === 0 ? fmtDay.format(ms) : `${String(h).padStart(2, "0")}:00`;
      root.append(svg("text", { x: x(ms), y: height - 6, "text-anchor": "middle" }, label));
    }

    const g = svg("g", { "clip-path": "url(#plot-area)" });
    root.append(g);
    // Band, forecast and measured line
    const last = hist.length ? hist[hist.length - 1] : null;
    const withBand = fc.filter((p) => isNum(p.lower_cm) && isNum(p.upper_cm));
    if (withBand.length) {
      const anchor = last ? [[Date.parse(last.time), last.level_cm]] : [];
      const pts = [...anchor, ...withBand.map((p) => [Date.parse(p.time), p.upper_cm]),
        ...withBand.map((p) => [Date.parse(p.time), p.lower_cm]).reverse(), ...anchor];
      g.append(svg("path", { d: "M" + pts.map(([tm, v]) => `${x(tm).toFixed(1)},${y(v).toFixed(1)}`).join("L") + "Z", style: "fill: var(--band); opacity: 0.85" }));
      const lb = withBand[withBand.length - 1];
      if (y(lb.lower_cm) - y(lb.upper_cm) > 14) {
        root.append(svg("text", { x: plotR + 4, y: y(lb.upper_cm) + 4, class: "band-label" }, cm(lb.upper_cm)));
        root.append(svg("text", { x: plotR + 4, y: y(lb.lower_cm) + 4, class: "band-label" }, cm(lb.lower_cm)));
      } else {
        root.append(svg("text", { x: plotR + 4, y: y(lb.level_cm) + 4, class: "band-label" }, cm(lb.level_cm)));
      }
    }
    if (fc.length) {
      const pts = (last ? [last] : []).concat(fc);
      g.append(svg("polyline", { points: pts.map((p) => `${x(Date.parse(p.time)).toFixed(1)},${y(p.level_cm).toFixed(1)}`).join(" "),
        fill: "none", style: "stroke: var(--blue)", "stroke-width": 2.5, "stroke-dasharray": "7 5" }));
    }
    for (const segment of segments(hist)) {
      if (segment.length > 1) {
        const pts = segment.map((p) => `${x(Date.parse(p.time)).toFixed(1)},${y(p.level_cm).toFixed(1)}`);
        const x0 = x(Date.parse(segment[0].time)).toFixed(1), x1 = x(Date.parse(segment[segment.length - 1].time)).toFixed(1);
        g.append(svg("path", { d: `M${x0},${plotB} L${pts.join(" L")} L${x1},${plotB} Z`, fill: "url(#measured-fill)" }));
      }
      g.append(svg("polyline", { points: segment.map((p) => `${x(Date.parse(p.time)).toFixed(1)},${y(p.level_cm).toFixed(1)}`).join(" "),
        fill: "none", style: "stroke: var(--ink)", "stroke-width": 2.5, "stroke-linejoin": "round", "stroke-linecap": "round" }));
    }

    // "jetzt" line and current value
    const nx = x(nowMs);
    root.append(svg("line", { x1: nx, x2: nx, y1: m.top, y2: plotB, stroke: "#5f6f7d", "stroke-dasharray": "2 3" }));
    root.append(svg("rect", { x: nx - 20, y: plotB + 5, width: 40, height: 18, rx: 9, class: "now-pill" }));
    root.append(svg("text", { x: nx, y: plotB + 18, "text-anchor": "middle", class: "now-pill-text" }, "jetzt"));
    if (d.current) {
      const lv = d.current.level_cm;
      // Distance arrows from the current level to both limits (only for limits on the chart)
      for (const [v, , side] of limits) {
        if (v < yMin || v > yMax) continue;
        const ax = nx - 16;
        const y1 = y(lv), y2 = y(v);
        const dir = y2 < y1 ? -1 : 1;
        const gap = Math.abs(y2 - y1);
        if (gap >= 18) {
          root.append(svg("line", { x1: ax, x2: ax, y1: y1 + dir * 6, y2: y2 - dir * 4, style: "stroke: var(--navy)", "stroke-width": 1.5 }));
          root.append(svg("path", { d: `M${ax - 4},${y2 - dir * 8} L${ax},${y2 - dir * 1} L${ax + 4},${y2 - dir * 8}`, fill: "none", style: "stroke: var(--navy)", "stroke-width": 1.5, "stroke-linejoin": "round" }));
        }
        const dist = side === "high" ? v - lv : lv - v;
        const word = dist >= 0 ? (side === "high" ? "bis Obergrenze" : "bis Untergrenze") : (side === "high" ? "über Obergrenze" : "unter Untergrenze");
        // Close to the limit the label goes beyond the limit line, so it does not cover the measured line.
        const ly = gap >= 44 ? (y1 + y2) / 2 + 4 : side === "high" ? Math.min(y1, y2) - 8 : Math.max(y1, y2) + 16;
        const label = svg("text", { x: ax - 8, y: ly, "text-anchor": "end", class: "dist-label halo" });
        label.append(svg("tspan", {}, cm(Math.abs(dist))));
        if (gap >= 44) label.append(svg("tspan", { "font-weight": 400, dx: 4 }, word));
        else label.setAttribute("x", ax + 8), label.setAttribute("text-anchor", "start");
        root.append(label);
      }
      root.append(svg("circle", { cx: nx, cy: y(lv), r: 9, style: "fill: var(--ink)", opacity: 0.12 }));
      root.append(svg("circle", { cx: nx, cy: y(lv), r: 5, style: "fill: var(--ink)", stroke: "#fff", "stroke-width": 2 }));
    }

    // Hover / touch: nearest value with its distance to the limits
    const cursor = svg("line", { y1: m.top, y2: plotB, style: "stroke: var(--navy)", "stroke-width": 1, visibility: "hidden" });
    const dot = svg("circle", { r: 4.5, style: "fill: #fff; stroke: var(--navy)", "stroke-width": 2, visibility: "hidden" });
    root.append(cursor, dot);
    const tip = el("div", { class: "tooltip", hidden: "" });
    const all = [...hist.map((p) => ({ ...p, kind: "gemessen" })), ...fc.map((p) => ({ ...p, kind: "Vorhersage" }))];
    const hide = () => { cursor.setAttribute("visibility", "hidden"); dot.setAttribute("visibility", "hidden"); tip.hidden = true; };
    root.addEventListener("pointermove", (ev) => {
      const r = root.getBoundingClientRect();
      const px = ((ev.clientX - r.left) / r.width) * width;
      let best = null;
      for (const p of all) { const dx = Math.abs(x(Date.parse(p.time)) - px); if (!best || dx < best.dx) best = { p, dx }; }
      if (!best || best.dx > 30) { hide(); return; }
      const p = best.p, px2 = x(Date.parse(p.time)), py = y(p.level_cm);
      cursor.setAttribute("x1", px2); cursor.setAttribute("x2", px2); cursor.setAttribute("visibility", "visible");
      dot.setAttribute("cx", px2); dot.setAttribute("cy", py); dot.setAttribute("visibility", "visible");
      const dist = distances(p.level_cm, t);
      const nearest = dist.high < dist.low
        ? (dist.high >= 0 ? `${cm(dist.high)} bis Obergrenze` : `${cm(-dist.high)} über Obergrenze`)
        : (dist.low >= 0 ? `${cm(dist.low)} bis Untergrenze` : `${cm(-dist.low)} unter Untergrenze`);
      tip.replaceChildren();
      tip.append(el("b", {}, cm(p.level_cm)), document.createTextNode(` ${p.kind}`), el("br"),
        document.createTextNode(`${fmtDate.format(new Date(p.time))} Uhr`), el("br"),
        document.createTextNode(isNum(p.lower_cm) ? `Spanne ${num(p.lower_cm)} bis ${cm(p.upper_cm)} · ${nearest}` : nearest));
      const xPct = Math.min(82, Math.max(18, (px2 / width) * 100));
      tip.style.left = `${xPct}%`;
      tip.style.top = `${(py / height) * r.height}px`;
      tip.hidden = false;
    });
    root.addEventListener("pointerleave", hide);
    box.append(root, tip);
  }

  function niceStep(raw) {
    const p = 10 ** Math.floor(Math.log10(raw));
    return [1, 2, 2.5, 5, 10].map((f) => f * p).find((s) => s >= raw) || 10 * p;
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
  function renderLeads() {
    const d = state.data;
    const box = $("leads");
    box.replaceChildren();
    const leads = d.forecast ? d.forecast.leads : [];
    const now = d.current ? d.current.level_cm : null;
    for (const l of leads) {
      const tile = el("div", { class: "lead", "data-status": l.status });
      tile.append(
        el("span", { class: "when" }, `in ${l.hours} ${l.hours === 1 ? "Stunde" : "Stunden"} · ${time(l.time)} Uhr`),
        el("span", { class: "value" }, cm(l.level_cm)),
        el("span", { class: "delta" }, isNum(now) ? `${signed(l.level_cm - now)} cm gegenüber jetzt` : ""),
        el("span", { class: "range" }, isNum(l.lower_cm) ? `wahrscheinlich ${num(l.lower_cm)} bis ${cm(l.upper_cm)}` : ""),
      );
      const sc = scaleOf(d.thresholds);
      const mini = el("div", { class: "mini", "aria-hidden": "true" });
      mini.style.background = sc.gradient();
      if (isNum(l.lower_cm)) {
        const band = el("i", { class: "mini-band" });
        band.style.left = `${sc.frac(l.lower_cm) * 100}%`;
        band.style.width = `${(sc.frac(l.upper_cm) - sc.frac(l.lower_cm)) * 100}%`;
        mini.append(band);
      }
      const mark = el("i", { class: "mini-mark" });
      mark.style.left = `${sc.frac(l.level_cm) * 100}%`;
      mini.append(mark);
      tile.append(mini);
      box.append(tile);
    }
    if (!leads.length) box.append(el("p", { class: "muted" }, "Gerade liegt keine Vorhersage vor."));
    const maxLead = Math.max(0, ...leads.map((l) => l.hours));
    $("leads-note").textContent = d.forecast && maxLead < 24
      ? "Vorhersagen bis 24 Stunden und weiter kommen mit dem trainierten Modell. Bis dahin wird der aktuelle Wert fortgeschrieben."
      : "";
    const tag = $("model-tag");
    tag.hidden = !d.forecast;
    if (d.forecast) tag.textContent = d.forecast.model === "persistence" ? "Übergangsmodell" : `Modell ${d.forecast.model}`;
    $("faq-model").textContent = `${d.forecast && d.forecast.note ? d.forecast.note + " " : ""}Die Vorhersage wird alle 15 Minuten neu berechnet. Das Band um die Linie zeigt, in welchem Bereich der Wasserstand in 9 von 10 Fällen liegt.`;
  }

  // ----------------------------------------------------------------- weather
  function renderWeather() {
    const w = state.data.weather;
    if (!w) { $("w-source").textContent = "Noch keine Wetterdaten."; return; }
    $("w-temp").textContent = isNum(w.temperature_c) ? `${num(w.temperature_c, 1)} °C` : "–";
    $("w-temp-sub").textContent = "Lufttemperatur";
    $("w-rain").textContent = isNum(w.rain_3h_mm) ? `${num(w.rain_3h_mm, 1)} mm` : "–";
    $("w-prob").textContent = isNum(w.rain_probability_pct) ? `${num(w.rain_probability_pct)} % Chance` : "";
    $("w-wind").textContent = isNum(w.wind_kmh) ? `${num(w.wind_kmh)}${NB}km/h` : "–";
    $("w-gusts").textContent = [isNum(w.wind_direction_deg) ? `aus ${compass(w.wind_direction_deg)}` : "",
      isNum(w.gusts_kmh) ? `Böen${NB}${num(w.gusts_kmh)}${NB}km/h` : ""].filter(Boolean).join(" · ");
    const arrow = $("w-arrow");
    arrow.style.visibility = isNum(w.wind_direction_deg) ? "visible" : "hidden";
    // The arrow points where the wind blows to (opposite of where it comes from).
    if (isNum(w.wind_direction_deg)) arrow.style.transform = `rotate(${(w.wind_direction_deg + 180) % 360}deg)`;
    $("w-source").textContent = `Quelle: Open-Meteo, Vorhersage von ${time(w.issued_at)} Uhr`;
  }

  // ---------------------------------------------------------------- upstream
  function renderUpstream() {
    const d = state.data;
    const list = $("flow");
    list.replaceChildren();
    const item = (cls, name, values, trend, trendClass = "") => {
      const li = el("li", { class: `station ${cls}` });
      li.append(el("span", { class: "dot", "aria-hidden": "true" }), el("span", { class: "name" }, name),
        el("span", { class: "values" }, values), el("span", { class: `st-trend ${trendClass}`.trim() }, trend));
      list.append(li);
    };
    for (const s of d.upstream) {
      const parts = [];
      if (s.kind !== "tributary" && isNum(s.level_cm)) parts.push(cm(s.level_cm));
      if (isNum(s.discharge_m3s)) parts.push(`${num(s.discharge_m3s, 1)}${NB}m³/s`);
      const name = s.kind === "tributary" ? `+ ${s.name}` : s.name;
      let trend = "keine aktuellen Daten";
      if (s.time && minutesAgo(s.time) > 180) trend = `Stand ${time(s.time)} Uhr`;
      else if (s.time) trend = s.kind === "tributary" ? "Zufluss in Tübingen" : s.trend ? `${s.trend.arrow} ${s.trend.text}` : "Tendenz unbekannt";
      item(s.kind, name, parts.join(" · ") || "–", trend, s.trend && s.trend.text === "steigend" ? "up" : "");
    }
    const c = d.current;
    renderFlowMap(d);
    item("target", "Kirchentellinsfurt",
      c ? [cm(c.level_cm), isNum(c.discharge_m3s) ? `${num(c.discharge_m3s, 1)}${NB}m³/s` : ""].filter(Boolean).join(" · ") : "–",
      "Pegel für diese Seite");
  }


  // Desktop: the gauges as a schematic river from Rottweil to Kirchentellinsfurt.
  function renderFlowMap(d) {
    const box = $("flow-map");
    const W = box.parentElement.clientWidth - 56;
    box.replaceChildren();
    box.classList.toggle("on", !MOBILE.matches && W >= 760);
    if (!box.classList.contains("on")) return;
    const H = 230, y0 = 112;
    const root = svg("svg", { viewBox: `0 0 ${W} ${H}` });
    const byId = Object.fromEntries(d.upstream.map((s) => [s.station_id, s]));
    const c = d.current;
    const main = [
      { s: byId["lubw:rottweil"], f: 0.07 }, { s: byId["lubw:oberndorf"], f: 0.27 }, { s: byId["lubw:horb"], f: 0.47 },
      { s: { name: "Kirchentellinsfurt", level_cm: c && c.level_cm, discharge_m3s: c && c.discharge_m3s, time: c && c.time, trend: c && c.trend }, f: 0.92, target: true },
    ];
    const tribs = [{ s: byId["lubw:tuebingen-steinlach"], f: 0.64 }, { s: byId["lubw:pfaeffingen"], f: 0.78 }];

    // River: a gentle wave from the first to the last gauge, then an arrow.
    const xs = 0.04 * W, xe = 0.97 * W, n = 8;
    let dPath = `M${xs},${y0}`;
    for (let i = 0; i < n; i++) {
      const a = xs + ((xe - xs) * i) / n, b = xs + ((xe - xs) * (i + 1)) / n;
      dPath += ` C${a + (b - a) / 3},${y0 + (i % 2 ? 5 : -5)} ${a + (2 * (b - a)) / 3},${y0 + (i % 2 ? 5 : -5)} ${b},${y0}`;
    }
    for (const t of tribs) {
      const xj = t.f * W;
      root.append(svg("path", { d: `M${xj - 46},${y0 + 70} C${xj - 40},${y0 + 30} ${xj - 12},${y0 + 10} ${xj},${y0}`, fill: "none", style: "stroke: var(--river)", "stroke-width": 4, "stroke-linecap": "round" }));
    }
    root.append(svg("path", { d: dPath, fill: "none", style: "stroke: var(--river)", "stroke-width": 7, "stroke-linecap": "round" }));
    root.append(svg("path", { d: `M${xe - 2},${y0 - 9} L${xe + 12},${y0} L${xe - 2},${y0 + 9} Z`, style: "fill: var(--blue)" }));

    const label = (x, yTop, lines, cls) => {
      const anchor = x < 90 ? "start" : x > W - 90 ? "end" : "middle";
      const tx = anchor === "start" ? x - 8 : anchor === "end" ? x + 8 : x;
      const g = svg("g", { class: cls || "" });
      lines.forEach(([text, klass], i) => { if (text) g.append(svg("text", { x: tx, y: yTop + i * 18, "text-anchor": anchor, class: klass }, text)); });
      root.append(g);
    };
    const values = (s, tributary) => {
      const parts = [];
      if (!tributary && isNum(s.level_cm)) parts.push(cm(s.level_cm));
      if (isNum(s.discharge_m3s)) parts.push(`${num(s.discharge_m3s, 1)}${NB}m³/s`);
      return parts.join(" · ") || "–";
    };
    const trendLine = (s) => !s.time ? ["keine aktuellen Daten", "st-trend"]
      : minutesAgo(s.time) > 180 ? [`Stand ${time(s.time)} Uhr`, "st-trend"]
      : s.trend ? [`${s.trend.arrow} ${s.trend.text}`, `st-trend ${s.trend.text === "steigend" ? "up" : ""}`] : ["Tendenz unbekannt", "st-trend"];

    for (const m of main) {
      if (!m.s) continue;
      const x = m.f * W;
      root.append(svg("circle", { cx: x, cy: y0, r: m.target ? 10 : 7, style: m.target ? "fill: var(--blue)" : "fill: #fff; stroke: var(--blue-dark)", "stroke-width": m.target ? 0 : 3 }));
      if (m.target) root.append(svg("circle", { cx: x, cy: y0, r: 16, style: "fill: var(--blue)", opacity: 0.15 }));
      label(x, y0 - 64, [[m.s.name, "st-name"], [values(m.s, false), "st-val"], m.target ? ["Pegel für diese Seite", "st-trend up"] : trendLine(m.s)], m.target ? "target" : "");
    }
    for (const t of tribs) {
      if (!t.s) continue;
      const x = t.f * W - 46;
      root.append(svg("circle", { cx: x, cy: y0 + 70, r: 5, style: "fill: #fff; stroke: var(--river)", "stroke-width": 3 }));
      label(x, y0 + 94, [[`${t.s.name} (Zufluss)`, "st-name"], [values(t.s, true), "st-val"]]);
    }
    box.append(root);
  }

  // ------------------------------------------------------------------- load
  async function load() {
    try {
      const res = await fetch("/api/dashboard", { cache: "no-store" });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(body.error || "Daten können gerade nicht geladen werden.");
      state.data = body;
      state.error = null;
      renderAll();
      $("updated").textContent = `Seite aktualisiert um ${fmtClock.format(new Date())} Uhr. Neue Werte werden automatisch geladen.`;
    } catch (err) {
      state.error = err instanceof TypeError ? "Der Server ist nicht erreichbar." : err.message;
      renderAlerts();
      renderFresh();
      if (!state.data) { renderChartEmpty(); $("status-label").textContent = "Keine Daten"; }
    } finally {
      $("main").classList.remove("is-loading");
      clearTimeout(state.timer);
      state.timer = setTimeout(load, ((state.data && state.data.refresh_seconds) || 60) * 1000);
    }
  }

  function renderChartEmpty() {
    $("chart").replaceChildren(el("p", { class: "chart-empty" }, "Daten können gerade nicht geladen werden."));
  }

  function renderAll() {
    renderAlerts();
    renderFresh();
    renderStatus();
    renderSummary();
    renderChart();
    renderLeads();
    renderWeather();
    renderUpstream();
  }

  // ------------------------------------------------------------ interaction
  function bindSegmented(id, attr, apply) {
    const buttons = document.querySelectorAll(`#${id} button`);
    const sync = (value) => buttons.forEach((b) => b.setAttribute("aria-pressed", String(b.dataset[attr] === String(value))));
    buttons.forEach((b) => b.addEventListener("click", () => { apply(b.dataset[attr]); sync(b.dataset[attr]); renderChart(); }));
    return sync;
  }

  function setupFeedback() {
    const form = $("fb-form"), open = $("fb-open"), result = $("fb-result"), submit = $("fb-submit");
    const comment = $("fb-comment"), category = $("fb-category");
    const toggle = (show) => {
      form.hidden = !show;
      open.setAttribute("aria-expanded", String(show));
      open.hidden = show;
      if (show) category.focus(); else open.focus();
    };
    open.addEventListener("click", () => toggle(true));
    $("fb-cancel").addEventListener("click", () => toggle(false));
    comment.addEventListener("input", () => { $("fb-count").textContent = `${comment.value.length} / 2000`; comment.removeAttribute("aria-invalid"); });
    category.addEventListener("change", () => category.removeAttribute("aria-invalid"));
    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      result.className = "fb-result";
      if (!category.value) { category.setAttribute("aria-invalid", "true"); result.textContent = "Bitte eine Kategorie wählen."; result.classList.add("error"); category.focus(); return; }
      if (comment.value.trim().length < 3) { comment.setAttribute("aria-invalid", "true"); result.textContent = "Bitte beschreibt kurz, was nicht stimmt."; result.classList.add("error"); comment.focus(); return; }
      submit.disabled = true;
      submit.textContent = "Wird gesendet …";
      const d = state.data;
      const payload = {
        category: category.value,
        comment: comment.value,
        email: $("fb-email").value,
        website: $("fb-website").value,
        shown_level_cm: d && d.current ? d.current.level_cm : null,
        shown_observed_at: d && d.current ? d.current.time : null,
        shown_issued_at: d && d.forecast ? d.forecast.issued_at : null,
      };
      try {
        const res = await fetch("/api/feedback", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
        const body = await res.json().catch(() => ({}));
        result.textContent = body.message || "Die Meldung konnte gerade nicht gesendet werden.";
        if (res.ok && body.ok) { form.reset(); $("fb-count").textContent = "0 / 2000"; }
        else result.classList.add("error");
      } catch (e) {
        result.textContent = "Die Meldung konnte gerade nicht gesendet werden. Bitte später erneut versuchen.";
        result.classList.add("error");
      } finally {
        submit.disabled = false;
        submit.textContent = "Absenden";
      }
    });
  }

  document.addEventListener("DOMContentLoaded", () => {
    const syncHours = bindSegmented("range-control", "hours", (v) => {
      state.hours = Number(v);
      try { localStorage.setItem("neckar.hours", v); } catch (e) { /* ignore */ }
    });
    const syncView = bindSegmented("view-control", "view", (v) => {
      state.view = v;
      try { localStorage.setItem("neckar.view", v); } catch (e) { /* ignore */ }
    });
    syncHours(state.hours);
    syncView(state.view);
    setupFeedback();
    let resizeTimer = null;
    window.addEventListener("resize", () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(() => { if (state.data) { renderChart(); renderFlowMap(state.data); } }, 150); });
    document.addEventListener("visibilitychange", () => { if (!document.hidden) load(); });
    setInterval(() => { if (state.data) { renderFresh(); renderAlerts(); } }, 60000);
    load();
  });
})();
