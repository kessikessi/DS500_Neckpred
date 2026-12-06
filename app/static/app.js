// Neckar Pegel: loads /api/dashboard and fills the page. No framework, no build step.
// All times from the API are UTC; they are shown in German local time.
// Texts come from i18n.js (German or English), see T() below.
"use strict";

(() => {
  const TZ = "Europe/Berlin";
  const NS = "http://www.w3.org/2000/svg";
  const T = (key, vars) => window.I18N.t(key, vars);
  const API = (text) => window.I18N.api(text);
  let fmtTime, fmtDay, fmtDate, fmtClock;
  const fmtHour = new Intl.DateTimeFormat("de-DE", { timeZone: TZ, hour: "numeric", hourCycle: "h23" });
  function makeFormatters() {
    const loc = window.I18N.locale;
    fmtTime = new Intl.DateTimeFormat(loc, { timeZone: TZ, hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
    fmtDay = new Intl.DateTimeFormat(loc, { timeZone: TZ, weekday: "short" });
    fmtDate = new Intl.DateTimeFormat(loc, { timeZone: TZ, weekday: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
    fmtClock = new Intl.DateTimeFormat(loc, { timeZone: TZ, hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" });
  }
  makeFormatters();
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
    !isNum(x) ? "–" : x.toLocaleString(window.I18N.locale, { minimumFractionDigits: digits, maximumFractionDigits: digits });
  const NB = "\u00a0"; // keep number and unit on one line
  const cm = (x) => `${num(x)}${NB}cm`;
  const time = (iso) => fmtTime.format(new Date(iso));
  const minutesAgo = (iso) => Math.max(0, Math.round((Date.now() - Date.parse(iso)) / 60000));
  const signed = (x) => (Math.round(x) === 0 ? "±0" : `${x > 0 ? "+" : "−"}${num(Math.abs(x))}`);

  function ago(iso) {
    const m = minutesAgo(iso);
    if (m < 1) return T("ago.now");
    if (m < 60) return T("ago.min", { n: m });
    const h = Math.floor(m / 60);
    if (h < 48) return T("ago.h", { n: h });
    return T("ago.d", { n: Math.floor(h / 24) });
  }

  function compass(deg) {
    const names = T("compass");
    return names[Math.round((((deg % 360) + 360) % 360) / 45) % 8];
  }

  const clock = (iso) => T("clock", { time: time(iso) });
  const trendWord = (t) => (t ? `${t.arrow} ${API(t.text)}` : "");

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
    if (state.error) add("error", T("alert.offline.title"), T("alert.offline.text", { error: T(state.error) }));
    if (!d) return;
    if (d.is_placeholder) add("info", T("alert.test.title"), T("alert.test.text"));
    if (!d.current) add("error", T("alert.nodata.title"), T("alert.nodata.text"));
    else if (d.current.stale) add("warn", T("alert.stale.title"), T("alert.stale.text", { ago: ago(d.current.time) }));
    if (!d.forecast) add("warn", "", T("alert.noforecast"));
    else if (d.forecast.stale) add("warn", T("alert.oldforecast.title"), T("alert.oldforecast.text", { ago: ago(d.forecast.issued_at) }));
    const risk = forecastRisk(d);
    if (risk) {
      const limit = risk.side === "high" ? T("alert.limit.high", { value: cm(d.thresholds.high_cm) }) : T("alert.limit.low", { value: cm(d.thresholds.low_cm) });
      if (risk.kind === "warn") add("warn", T("alert.risk.warn.title"), T("alert.risk.warn.text", { time: clock(risk.time), limit }));
      else add("info", T("alert.risk.info.title"), T("alert.risk.info.text", { time: clock(risk.time), limit }));
    }
  }

  // ------------------------------------------------------------------ status
  function renderStatus() {
    const d = state.data;
    const card = $("status-card");
    const c = d.current;
    const t = d.thresholds;
    renderScale(t, c ? c.level_cm : null);
    if (!c) {
      card.dataset.status = "loading";
      $("status-label").textContent = T("status.nodata");
      $("level").textContent = "–";
      $("status-detail").textContent = "";
      renderDistances(null, t);
      return;
    }
    card.dataset.status = c.status.key;
    $("badge-path").setAttribute("d", BADGES[c.status.key] || BADGES.loading);
    $("status-label").textContent = API(c.status.label);
    $("status-detail").textContent = API(c.status.detail);
    $("level").textContent = num(c.level_cm);
    $("hero-trend").textContent = trendWord(c.trend);
    $("trend").textContent = c.trend ? `${signed(c.trend.change)}${NB}cm` : "–";
    $("discharge").textContent = isNum(c.discharge_m3s) ? `${num(c.discharge_m3s, 1)}${NB}m³/s` : "–";
    renderDistances(c.level_cm, t);
  }

  function renderDistances(level, t) {
    const fill = (id, value, side) => {
      const box = $(id);
      const [label, value_, sub] = box.children;
      const limit = side === "low" ? t.low_cm : t.high_cm;
      const name = side === "low" ? T("limit.low") : T("limit.high");
      if (!isNum(value)) {
        box.removeAttribute("data-state");
        label.textContent = side === "low" ? T("dist.down") : T("dist.up"); value_.textContent = "–"; sub.textContent = `${name} ${cm(limit)}`;
        return;
      }
      box.dataset.state = distState(value);
      if (value < 0) {
        label.textContent = side === "low" ? T("dist.under") : T("dist.over");
        value_.textContent = cm(-value);
      } else {
        label.textContent = side === "low" ? T("dist.down") : T("dist.up");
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
    const gradient = () => `linear-gradient(to right, ${zones.map(([c, a, b]) => `var(${c.replace("-zone", "-light")}) ${frac(a) * 100}% ${frac(b) * 100}%`).join(", ")})`;
    return { lo, hi, zones, frac, gradient };
  }

  function renderScale(t, level) {
    // Scale from 60 cm below the lower to 60 cm above the upper limit.
    const lo = t.low_cm - 60, hi = t.high_cm + 60, span = hi - lo;
    const pct = (v) => ((Math.min(hi, Math.max(lo, v)) - lo) / span) * 100;
    const zones = [
      ["var(--stop-light)", lo, t.low_cm], ["var(--caution-light)", t.low_cm, t.low_cm + t.margin_cm],
      ["var(--ok-light)", t.low_cm + t.margin_cm, t.high_cm - t.margin_cm],
      ["var(--caution-light)", t.high_cm - t.margin_cm, t.high_cm], ["var(--stop-light)", t.high_cm, hi],
    ];
    $("scale-bar").style.background = `linear-gradient(to right, ${zones.map(([c, a, b]) => `${c} ${pct(a)}% ${pct(b)}%`).join(", ")})`;
    const ticks = $("scale-ticks");
    ticks.replaceChildren(
      el("span", { class: "num", style: `left:${pct(t.low_cm)}%` }, num(t.low_cm)),
      el("span", { class: "num", style: `left:${pct(t.high_cm)}%` }, num(t.high_cm)),
      el("span", { class: "zone", style: `left:${pct((lo + t.low_cm) / 2)}%` }, T("zone.low")),
      el("span", { class: "zone", style: `left:${pct((t.low_cm + t.high_cm) / 2)}%` }, T("zone.ok")),
      el("span", { class: "zone", style: `left:${pct((t.high_cm + hi) / 2)}%` }, T("zone.high")),
    );
    const marker = $("scale-marker");
    marker.style.display = isNum(level) ? "block" : "none";
    if (isNum(level)) { marker.style.left = `${pct(level)}%`; $("scale-bubble").textContent = cm(level); }
  }

  function renderFresh() {
    const d = state.data;
    const box = $("fresh");
    if (!d || !d.current) {
      box.dataset.state = "old";
      $("fresh-text").textContent = state.error ? T("fresh.offline") : T("fresh.none");
      return;
    }
    box.dataset.state = d.current.stale || state.error ? "old" : "ok";
    $("fresh-text").textContent = T(MOBILE.matches ? "fresh.short" : "fresh.long", { time: time(d.current.time), ago: ago(d.current.time) });
  }

  function renderSummary() {
    const d = state.data;
    const box = $("chart-summary");
    if (!d.current) { box.textContent = ""; return; }
    const { low, high } = distances(d.current.level_cm, d.thresholds);
    const span = state.hours === 72 ? T("summary.span.3d") : T("summary.span.h", { n: state.hours });
    const ahead = d.forecast && d.forecast.leads.length ? Math.max(...d.forecast.leads.map((l) => l.hours)) : 0;
    box.textContent = ahead ? T("summary.with", { span, ahead }) : T("summary.without", { span });
    const parts = [T("summary.now", { value: cm(d.current.level_cm) })];
    if (low >= 0 && high >= 0) parts.push(T("summary.between", { low: cm(low), high: cm(high) }));
    else if (low < 0) parts.push(T("summary.below", { value: cm(-low) }));
    else parts.push(T("summary.above", { value: cm(-high) }));
    state.summary = parts.join(" ");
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
    if (!hist.length && !fc.length) { box.append(el("p", { class: "chart-empty" }, T("chart.empty"))); return; }

    const mobile = MOBILE.matches;
    const width = Math.max(300, box.clientWidth);
    const height = mobile ? 240 : 340;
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
      "aria-label": T("chart.aria", { n: state.hours, summary: state.summary || "" }) });
    const defs = svg("defs");
    const clip = svg("clipPath", { id: "plot-area" });
    clip.append(svg("rect", { x: m.left, y: m.top, width: plotR - m.left, height: plotB - m.top, rx: 8 }));
    const grad = svg("linearGradient", { id: "measured-fill", x1: 0, x2: 0, y1: 0, y2: 1 });
    grad.append(svg("stop", { offset: "0%", "stop-color": "#1d1d1f", "stop-opacity": 0.05 }), svg("stop", { offset: "100%", "stop-color": "#15283a", "stop-opacity": 0 }));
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
      if (bottom - top > 0.5) zoneLayer.append(svg("rect", { x: m.left, y: top, width: plotR - m.left, height: bottom - top, style: `fill: var(${color}); opacity: 0.7` }));
    }

    // Grid and y labels
    const step = niceStep((yMax - yMin) / (mobile ? 4 : 5));
    for (let v = Math.ceil(yMin / step) * step; v <= yMax; v += step) {
      zoneLayer.append(svg("line", { x1: m.left, x2: plotR, y1: y(v), y2: y(v), style: "stroke: var(--card)", "stroke-opacity": 0.9 }));
      root.append(svg("text", { x: m.left - 6, y: y(v) + 4, "text-anchor": "end" }, num(v)));
    }

    // Limit lines with labels, or arrows at the edge if a limit is off the chart
    const limits = [[t.high_cm, T("limit.high"), "high"], [t.low_cm, T("limit.low"), "low"]];
    for (const [v, label, side] of limits) {
      if (v >= yMin && v <= yMax) {
        root.append(svg("line", { x1: m.left, x2: plotR, y1: y(v), y2: y(v), style: "stroke: var(--stop-light)", "stroke-width": 1, "stroke-opacity": 0.8 }));
        const ty = side === "high" ? y(v) - 6 : y(v) + 14;
        root.append(svg("text", { x: m.left + 6, y: ty, class: "limit-label halo", style: "fill: var(--stop)" }, `${label} ${cm(v)}`));
      } else if (d.current) {
        const dist = Math.abs(v - d.current.level_cm);
        const ty = side === "high" ? m.top + 12 : plotB - 6;
        root.append(svg("text", { x: m.left + 6, y: ty, class: "edge-label halo" },
          T("chart.edge", { arrow: side === "high" ? "↑" : "↓", label, value: cm(v), dist: cm(dist) })));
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
    root.append(svg("line", { x1: nx, x2: nx, y1: m.top, y2: plotB, style: "stroke: var(--faint)", "stroke-dasharray": "2 3" }));
    root.append(svg("rect", { x: nx - 20, y: plotB + 5, width: 40, height: 18, rx: 9, class: "now-pill" }));
    root.append(svg("text", { x: nx, y: plotB + 18, "text-anchor": "middle", class: "now-pill-text" }, T("chart.now")));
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
        const word = dist >= 0 ? (side === "high" ? T("chart.to.high") : T("chart.to.low")) : (side === "high" ? T("chart.over.high") : T("chart.under.low"));
        // Close to the limit the label goes beyond the limit line, so it does not cover the measured line.
        const ly = gap >= 44 ? (y1 + y2) / 2 + 4 : side === "high" ? Math.min(y1, y2) - 8 : Math.max(y1, y2) + 16;
        const label = svg("text", { x: ax - 8, y: ly, "text-anchor": "end", class: "dist-label halo" });
        label.append(svg("tspan", {}, cm(Math.abs(dist))));
        if (gap >= 44) label.append(svg("tspan", { "font-weight": 400, dx: 4 }, word));
        else label.setAttribute("x", ax + 8), label.setAttribute("text-anchor", "start");
        root.append(label);
      }
      root.append(svg("circle", { cx: nx, cy: y(lv), r: 9, style: "fill: var(--ink)", opacity: 0.12 }));
      root.append(svg("circle", { cx: nx, cy: y(lv), r: 5, style: "fill: var(--ink); stroke: var(--card)", "stroke-width": 2 }));
    }

    // Hover / touch: nearest value with its distance to the limits
    const cursor = svg("line", { y1: m.top, y2: plotB, style: "stroke: var(--navy)", "stroke-width": 1, visibility: "hidden" });
    const dot = svg("circle", { r: 4.5, style: "fill: var(--card); stroke: var(--ink)", "stroke-width": 2, visibility: "hidden" });
    root.append(cursor, dot);
    const tip = el("div", { class: "tooltip", hidden: "" });
    const all = [...hist.map((p) => ({ ...p, kind: T("tip.measured") })), ...fc.map((p) => ({ ...p, kind: T("tip.forecast") }))];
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
        ? (dist.high >= 0 ? `${cm(dist.high)} ${T("chart.to.high")}` : `${cm(-dist.high)} ${T("chart.over.high")}`)
        : (dist.low >= 0 ? `${cm(dist.low)} ${T("chart.to.low")}` : `${cm(-dist.low)} ${T("chart.under.low")}`);
      tip.replaceChildren();
      tip.append(el("b", {}, cm(p.level_cm)), document.createTextNode(` ${p.kind}`), el("br"),
        document.createTextNode(T("clock", { time: fmtDate.format(new Date(p.time)) })), el("br"),
        document.createTextNode(isNum(p.lower_cm) ? `${T("tip.range", { low: num(p.lower_cm), high: cm(p.upper_cm) })} · ${nearest}` : nearest));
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
        el("span", { class: "when" }, T(l.hours === 1 ? "leads.when.1" : "leads.when.n", { n: l.hours, time: clock(l.time) })),
        el("span", { class: "value" }, cm(l.level_cm)),
        el("span", { class: "delta" }, isNum(now) ? T("leads.delta", { delta: signed(l.level_cm - now) }) : ""),
        el("span", { class: "range" }, isNum(l.lower_cm) ? T("leads.range", { low: num(l.lower_cm), high: cm(l.upper_cm) }) : ""),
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
    if (!leads.length) box.append(el("p", { class: "muted" }, T("leads.none")));
    const maxLead = Math.max(0, ...leads.map((l) => l.hours));
    $("leads-note").textContent = d.forecast && maxLead < 24
      ? T("leads.note")
      : "";
    const tag = $("model-tag");
    tag.hidden = !d.forecast;
    if (d.forecast) tag.textContent = d.forecast.model === "persistence" ? T("model.persistence.tag") : T("model.tag", { name: d.forecast.model });
    const note = d.forecast && d.forecast.note ? (d.forecast.model === "persistence" ? T("model.persistence") : API(d.forecast.note)) : "";
    $("faq-model").textContent = `${note ? note + " " : ""}${T("faq.model.a")}`;
  }

  // ----------------------------------------------------------------- weather
  function renderWeather() {
    const w = state.data.weather;
    if (!w) { $("w-source").textContent = T("weather.none"); return; }
    $("w-temp").textContent = isNum(w.temperature_c) ? `${num(w.temperature_c, 1)} °C` : "–";
    $("w-temp-sub").textContent = isNum(w.visibility_m)
      ? T("weather.visibility", { value: w.visibility_m >= 1000 ? `${num(w.visibility_m / 1000, w.visibility_m < 10000 ? 1 : 0)}${NB}km` : `${num(w.visibility_m)}${NB}m` })
      : T("weather.temp.sub");
    $("w-rain").textContent = isNum(w.rain_3h_mm) ? `${num(w.rain_3h_mm, 1)} mm` : "–";
    $("w-prob").textContent = isNum(w.rain_probability_pct) ? T("weather.chance", { n: num(w.rain_probability_pct) }) : "";
    $("w-wind").textContent = isNum(w.wind_kmh) ? `${num(w.wind_kmh)}${NB}km/h` : "–";
    $("w-gusts").textContent = [isNum(w.wind_direction_deg) ? T("weather.from", { dir: compass(w.wind_direction_deg) }) : "",
      isNum(w.gusts_kmh) ? T("weather.gusts", { value: `${num(w.gusts_kmh)}${NB}km/h` }) : ""].filter(Boolean).join(" · ");
    const arrow = $("w-arrow");
    arrow.style.visibility = isNum(w.wind_direction_deg) ? "visible" : "hidden";
    // The arrow points where the wind blows to (opposite of where it comes from).
    if (isNum(w.wind_direction_deg)) arrow.style.transform = `rotate(${(w.wind_direction_deg + 180) % 360}deg)`;
    $("w-source").textContent = T("weather.issued", { time: clock(w.issued_at) });
  }

  const MOUTHS = { "lubw:tuebingen-steinlach": "up.mouth.steinlach", "lubw:pfaeffingen": "up.mouth.ammer" };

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
      let trend = T("up.nodata");
      if (s.time && minutesAgo(s.time) > 180) trend = `Stand ${time(s.time)} Uhr`;
      else if (s.time) trend = s.kind === "tributary" ? T(MOUTHS[s.station_id] || "up.tributary") : s.trend ? trendWord(s.trend) : T("trend.unknown");
      item(s.kind, name, parts.join(" · ") || "–", trend, s.trend && s.trend.text === "steigend" ? "up" : "");
    }
    const c = d.current;
    item("target", "Kirchentellinsfurt",
      c ? [cm(c.level_cm), isNum(c.discharge_m3s) ? `${num(c.discharge_m3s, 1)}${NB}m³/s` : ""].filter(Boolean).join(" · ") : "–",
      T("up.target"));
  }


  // Map of the rivers with the real courses (OpenStreetMap) and gauge positions (LUBW).
  let geoData = null;
  async function loadGeo() {
    try {
      const res = await fetch("/static/rivers.json");
      if (res.ok) geoData = await res.json();
    } catch (e) { geoData = null; }
    if (state.data) renderGeoMap(state.data);
  }

  const GEO_LABELS = {
    // dx, dy relative to the marker, text anchor
    "lubw:rottweil": [16, 0, "start"],
    "lubw:oberndorf": [16, 0, "start"],
    "lubw:horb": [0, 26, "middle"],
    "lubw:pfaeffingen": [0, -30, "middle"],
    "lubw:tuebingen-steinlach": [-16, 2, "end"],
    "lubw:kirchentellinsfurt": [10, -34, "end"],
  };
  const GEO_LABELS_MOBILE = { "lubw:kirchentellinsfurt": [10, -34, "end"], "lubw:tuebingen-steinlach": [-14, 12, "end"], "lubw:pfaeffingen": [-14, 0, "end"] };
  const TOWNS = [["Rottenburg", 48.4769, 8.935]];

  function renderGeoMap(d) {
    const box = $("geo");
    if (!geoData) { box.hidden = true; return; }
    box.hidden = false;
    const W = Math.max(280, box.clientWidth);
    const mobile = MOBILE.matches;
    const lat0 = 48.14, lat1 = 48.6, lon0 = 8.53, lon1 = 9.18;
    const cos = Math.cos(((lat0 + lat1) / 2) * Math.PI / 180);
    const pad = 16;
    const k = (W - 2 * pad) / ((lon1 - lon0) * cos);
    const H = Math.round((lat1 - lat0) * k + 2 * pad);
    const X = (lon) => pad + (lon - lon0) * cos * k;
    const Y = (lat) => pad + (lat1 - lat) * k;
    const pathOf = (pts) => "M" + pts.map(([la, lo]) => `${X(lo).toFixed(1)},${Y(la).toFixed(1)}`).join("L");

    const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": box.getAttribute("aria-label") });
    const defs = svg("defs");
    const clip = svg("clipPath", { id: "geo-clip" });
    clip.append(svg("rect", { x: 0, y: 0, width: W, height: H, rx: 12 }));
    defs.append(clip);
    root.append(defs);
    const g = svg("g", { "clip-path": "url(#geo-clip)" });
    root.append(g);
    box.replaceChildren(root); // attached early so labels can be measured
    // Put a rounded chip behind a text element (measured after it is drawn).
    const chip = (text, cls) => {
      const b = text.getBBox();
      const r = svg("rect", { x: b.x - 7, y: b.y - 4, width: b.width + 14, height: b.height + 8, rx: 8, class: cls });
      text.parentNode.insertBefore(r, text);
      return r;
    };
    g.append(svg("rect", { x: 0, y: 0, width: W, height: H, class: "geo-bg" }));

    if (!mobile) for (const [name, la, lo] of TOWNS) {
      g.append(svg("circle", { cx: X(lo), cy: Y(la), r: 2.5, class: "geo-town-dot" }));
    }
    for (const name of ["Steinlach", "Ammer"]) {
      for (const chain of geoData.rivers[name] || []) g.append(svg("path", { d: pathOf(chain), class: "geo-casing", "stroke-width": 5 }));
    }
    for (const chain of geoData.rivers.Neckar || []) g.append(svg("path", { d: pathOf(chain), class: "geo-casing", "stroke-width": 7 }));
    for (const name of ["Steinlach", "Ammer"]) {
      for (const chain of geoData.rivers[name] || []) g.append(svg("path", { d: pathOf(chain), class: "geo-trib" }));
    }
    for (const chain of geoData.rivers.Neckar || []) g.append(svg("path", { d: pathOf(chain), class: "geo-neckar" }));

    // Flow arrows on the longest Neckar chain
    const main = (geoData.rivers.Neckar || []).reduce((a, b) => (b.length > a.length ? b : a), []);
    for (const f of [0.18, 0.42, 0.66, 0.9]) {
      const i = Math.floor(f * (main.length - 2));
      const [a, b] = [main[i], main[i + 2]];
      if (!a || !b) continue;
      const ang = Math.atan2(Y(b[0]) - Y(a[0]), X(b[1]) - X(a[1])) * 180 / Math.PI;
      const cx = X(a[1]), cy = Y(a[0]);
      g.append(svg("path", { d: "M-4,-4 L1,0 L-4,4", class: "geo-arrow", transform: `translate(${cx.toFixed(1)},${cy.toFixed(1)}) rotate(${ang.toFixed(0)})` }));
    }

    // River names
    const rlabel = (text, la, lo, cls = "geo-river") => g.append(svg("text", { x: X(lo), y: Y(la), class: `${cls} halo-geo` }, text));
    rlabel("Neckar", 48.335, 8.6);
    if (!mobile) g.append(svg("text", { x: X(9.045), y: Y(48.536), "text-anchor": "middle", class: "geo-town halo-geo" }, "Tübingen"));
    if (!mobile) for (const [name, la, lo] of TOWNS) g.append(svg("text", { x: X(lo) + 5, y: Y(la) + (name === "Tübingen" ? -6 : 14), class: "geo-town halo-geo" }, name));

    // Jetty
    const [jla, jlo] = geoData.jetty;
    const jx = X(jlo), jy = Y(jla);
    g.append(svg("rect", { x: jx - 5.5, y: jy - 5.5, width: 11, height: 11, rx: 2, transform: `rotate(45 ${jx} ${jy})`, class: "geo-pin geo-jetty" }));
    const jt = svg("text", { x: mobile ? jx + 6 : jx + 2, y: jy + (mobile ? 20 : 22), "text-anchor": mobile ? "start" : "middle", class: "geo-jetty-label" }, mobile ? T("map.jetty.short") : T("map.jetty"));
    g.append(jt);
    chip(jt, "geo-jetty-chip");

    // Gauges
    const byId = Object.fromEntries(d.upstream.map((s) => [s.station_id, s]));
    const c = d.current;
    byId["lubw:kirchentellinsfurt"] = { name: "Kirchentellinsfurt", kind: "target", level_cm: c && c.level_cm, discharge_m3s: c && c.discharge_m3s, time: c && c.time, trend: c && c.trend };
    for (const [id, [la, lo]] of Object.entries(geoData.gauges)) {
      const s = byId[id];
      if (!s) continue;
      const x = X(lo), y = Y(la);
      const kind = s.kind || "neckar";
      if (kind === "target") g.append(svg("circle", { cx: x, cy: y, r: 14, class: "geo-target-halo" }));
      g.append(svg("circle", { cx: x, cy: y, r: kind === "target" ? 8 : kind === "tributary" ? 5.5 : 6.5, class: `geo-pin ${kind}` }));
      const [dx, dy, anchor] = (mobile && GEO_LABELS_MOBILE[id]) || GEO_LABELS[id] || [10, 4, "start"];
      const value = kind === "tributary"
        ? (isNum(s.discharge_m3s) ? `${num(s.discharge_m3s, 1)}${NB}m³/s` : "–")
        : (isNum(s.level_cm) ? cm(s.level_cm) : "–") + (s.trend ? ` ${s.trend.arrow}` : "");
      const label = svg("text", { x: x + dx, y: y + dy, "text-anchor": anchor, class: "geo-label" });
      label.append(svg("tspan", { class: "geo-name" }, s.name), svg("tspan", { x: x + dx, dy: 14, class: "geo-value" }, value));
      g.append(label);
      chip(label, `geo-chip ${kind === "target" ? "target" : ""}`);
    }

    // North arrow, scale bar, attribution
    const nx = 24, ny = 26;
    g.append(svg("path", { d: `M${nx},${ny - 12} L${nx + 6},${ny + 4} L${nx},${ny} L${nx - 6},${ny + 4} Z`, class: "geo-north" }));
    g.append(svg("text", { x: nx, y: ny + 18, "text-anchor": "middle", class: "geo-small" }, "N"));
    const km10 = (10 / 111.32) * k; // 10 km in pixels (latitude degrees)
    const sx = W - 16 - km10, sy = H - 24;
    g.append(svg("path", { d: `M${sx},${sy - 4} V${sy} H${sx + km10} V${sy - 4}`, class: "geo-scale" }));
    g.append(svg("text", { x: sx + km10 / 2, y: sy - 7, "text-anchor": "middle", class: "geo-small" }, "10 km"));
    g.append(svg("text", { x: W - 8, y: H - 8, "text-anchor": "end", class: "geo-attr" }, T("map.attr")));

  }

  // ------------------------------------------------------------------- load
  async function load() {
    try {
      const res = await fetch("/api/dashboard", { cache: "no-store" });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error("alert.loadfail");
      state.data = body;
      state.error = null;
      renderAll();
      state.updated = new Date();
      renderUpdated();
    } catch (err) {
      state.error = err instanceof TypeError ? "alert.unreachable" : "alert.loadfail";
      renderAlerts();
      renderFresh();
      if (!state.data) { renderChartEmpty(); $("status-label").textContent = T("status.nodata2"); }
    } finally {
      $("main").classList.remove("is-loading");
      clearTimeout(state.timer);
      state.timer = setTimeout(load, ((state.data && state.data.refresh_seconds) || 60) * 1000);
    }
  }

  function renderChartEmpty() {
    $("chart").replaceChildren(el("p", { class: "chart-empty" }, T("alert.loadfail")));
  }

  // --------------------------------------------------------------- warnings
  const WARN_ICONS = {
    fog: "M4 9h16M3 13h18M5 17h14M8 5h8",
    thunderstorm: "M7 15a4 4 0 0 1 .6-7.9A5.5 5.5 0 0 1 18 8.5a3.5 3.5 0 0 1-.5 6.5M12.5 12l-2.5 4h3.5l-2 4",
    gusts: "M3 8h11a3 3 0 1 0-3-3M3 12h15a3 3 0 1 1-3 3M3 16h7",
    official: "M12 4 2.5 20h19L12 4zM12 10v4.5M12 17.5v.5",
  };
  function warnIcon(w) {
    let kind = w.kind;
    if (kind === "official") {
      const c = w.event_code;
      if (c === 59) kind = "fog";
      else if ((c >= 31 && c <= 49) || (c >= 90 && c <= 96)) kind = "thunderstorm";
      else if ((c >= 51 && c <= 58) || (c >= 74 && c <= 77)) kind = "gusts";
    }
    const s = svg("svg", { viewBox: "0 0 24 24", "aria-hidden": "true" });
    s.append(svg("path", { d: WARN_ICONS[kind] || WARN_ICONS.official }));
    return s;
  }
  const pick = (texts) => (texts ? texts[window.I18N.lang] || texts.de || "" : "");
  const when = (iso) => T("clock", { time: fmtDate.format(new Date(iso)) });

  function renderWarnings() {
    const box = $("warnings");
    const list = (state.data && state.data.warnings) || [];
    box.replaceChildren();
    box.hidden = !list.length;
    for (const w of list) {
      const card = el("article", { class: "warning", "data-level": w.level || "minor" });
      const body = el("div", { class: "warning-body" });
      const level = el("p", { class: "warning-level" }, T(`warn.level.${w.level}`) === `warn.level.${w.level}` ? T("warn.level.minor") : T(`warn.level.${w.level}`));
      let title, meta, text, extra = "";
      if (w.kind === "official") {
        title = pick(w.headline) || pick(w.event);
        meta = w.onset && w.expires ? T("warn.window", { from: when(w.onset), to: when(w.expires) })
          : w.expires ? T("warn.until", { to: when(w.expires) }) : w.onset ? T("warn.from", { from: when(w.onset) }) : "";
        text = pick(w.description);
        extra = pick(w.instruction);
      } else {
        title = T(`warn.${w.kind}.${w.level}`);
        meta = "";
        const value = w.kind === "fog" ? `${num(w.visibility_m)}${NB}m` : w.kind === "gusts" ? `${num(w.gusts_kmh)}${NB}km/h` : "";
        text = T(`warn.${w.kind}.text`, { time: clock(w.time), value });
      }
      body.append(level, el("h3", { class: "warning-title" }, title));
      if (meta) body.append(el("p", { class: "warning-meta" }, meta));
      if (text) body.append(el("p", { class: "warning-text" }, text));
      if (extra) {
        const det = el("details", { class: "warning-more" });
        det.append(el("summary", {}, T("warn.more")), el("p", {}, extra));
        body.append(det);
      }
      body.append(el("p", { class: "warning-source" }, w.kind === "official" ? T("warn.official") : T("warn.forecastHint")));
      const ic = el("div", { class: "warning-icon" });
      ic.append(warnIcon(w));
      card.append(ic, body);
      box.append(card);
    }
  }

  function renderUpdated() {
    if (state.updated) $("updated").textContent = T("footer.updated", { time: fmtClock.format(state.updated) });
  }

  function renderAll() {
    renderWarnings();
    renderAlerts();
    renderFresh();
    renderStatus();
    renderSummary();
    renderChart();
    renderLeads();
    renderWeather();
    renderUpstream();
    renderGeoMap(state.data);
  }

  // ------------------------------------------------------------ interaction
  function bindSegmented(id, attr, apply) {
    const buttons = document.querySelectorAll(`#${id} button`);
    const sync = (value) => buttons.forEach((b) => b.setAttribute("aria-pressed", String(b.dataset[attr] === String(value))));
    buttons.forEach((b) => b.addEventListener("click", () => { apply(b.dataset[attr]); sync(b.dataset[attr]); if (state.data) renderSummary(); renderChart(); }));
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
      if (!category.value) { category.setAttribute("aria-invalid", "true"); result.textContent = T("fb.err.category"); result.classList.add("error"); category.focus(); return; }
      if (comment.value.trim().length < 3) { comment.setAttribute("aria-invalid", "true"); result.textContent = T("fb.err.comment"); result.classList.add("error"); comment.focus(); return; }
      submit.disabled = true;
      submit.textContent = T("fb.sending");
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
        result.textContent = body.message ? API(body.message) : T("fb.err.send");
        if (res.ok && body.ok) { form.reset(); $("fb-count").textContent = "0 / 2000"; }
        else result.classList.add("error");
      } catch (e) {
        result.textContent = T("fb.err.send");
        result.classList.add("error");
      } finally {
        submit.disabled = false;
        submit.textContent = T("fb.submit");
      }
    });
  }

  function setupLanguage() {
    const btn = $("lang-toggle");
    const refresh = () => {
      window.I18N.apply();
      btn.setAttribute("lang", window.I18N.lang === "de" ? "en" : "de");
      btn.textContent = T(MOBILE.matches ? "lang.switch.short" : "lang.switch");
      makeFormatters();
      document.documentElement.classList.remove("i18n-pending");
      if (state.data) { renderAll(); renderUpdated(); } else { renderAlerts(); renderFresh(); }
      const theme = $("theme-toggle");
      const dark = document.documentElement.getAttribute("data-theme") === "dark";
      theme.setAttribute("aria-label", dark ? T("theme.light") : T("theme.dark"));
      theme.title = dark ? T("theme.light.short") : T("theme.dark.short");
    };
    btn.addEventListener("click", () => { window.I18N.set(window.I18N.lang === "de" ? "en" : "de"); refresh(); });
    refresh();
  }

  function setupTheme() {
    const btn = $("theme-toggle");
    const root = document.documentElement;
    const sync = () => {
      const dark = root.getAttribute("data-theme") === "dark";
      btn.setAttribute("aria-pressed", String(dark));
      btn.setAttribute("aria-label", dark ? T("theme.light") : T("theme.dark"));
      btn.title = dark ? T("theme.light.short") : T("theme.dark.short");
    };
    btn.addEventListener("click", () => {
      const next = root.getAttribute("data-theme") === "dark" ? "light" : "dark";
      root.setAttribute("data-theme", next);
      try { localStorage.setItem("neckar.theme", next); } catch (e) { /* ignore */ }
      sync();
    });
    // Without a saved choice, follow changes of the device setting.
    const media = window.matchMedia("(prefers-color-scheme: dark)");
    media.addEventListener("change", (ev) => {
      let saved = null;
      try { saved = localStorage.getItem("neckar.theme"); } catch (e) { /* ignore */ }
      if (!saved) { root.setAttribute("data-theme", ev.matches ? "dark" : "light"); sync(); }
    });
    sync();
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
    setupTheme();
    setupLanguage();
    loadGeo();
    let resizeTimer = null;
    window.addEventListener("resize", () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(() => { if (state.data) { renderChart(); renderGeoMap(state.data); } }, 150); });
    document.addEventListener("visibilitychange", () => { if (!document.hidden) load(); });
    setInterval(() => { if (state.data) { renderFresh(); renderAlerts(); } }, 60000);
    load();
  });
})();
