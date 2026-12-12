"use strict";
/* Rosetta Gateway web demo.
   In-browser simulation mirroring the adapter rules in CONTRACT.md.
   Field-carriage rules are implemented exactly as contracted:
     text   carries id, path, headers, payload, seq;
            event/offer kind coerced to request form;
            drops priority, deadline_ms, freshness pair, budget pair.
     binary carries everything losslessly.
     intent carries id, path (topic), priority, freshness pair;
            kind forced to event; drops payload, headers, seq,
            deadline_ms, budget pair; defaults freshness when unset.
     offer  carries id, path, priority, deadline_ms, budget pair;
            kind forced to offer; drops payload, headers, seq,
            freshness pair; defaults budget when unset.
*/

var ADAPTERS = ["text", "binary", "intent", "offer"];

/* Fidelity weights (contract): payload .30, path .15, kind .10,
   headers .15, priority .05, seq .05, deadline .05,
   freshness .075, budget .075. id excluded. */
var FIDELITY_WEIGHTS = {
  payload: 0.30,
  path: 0.15,
  kind: 0.10,
  headers: 0.15,
  priority: 0.05,
  seq: 0.05,
  deadline_ms: 0.05,
  freshness: 0.075,
  budget: 0.075
};

/* Simulation defaults, used only where the contract says an adapter
   "defaults freshness/budget when unset" without naming values.
   They are labelled as simulation defaults wherever they surface. */
var SIM_DEFAULTS = {
  max_staleness_s: 60,
  min_change_pct: 1.0,
  max_bytes: 65536,
  quality_floor: 0.5
};

var FIELDS = [
  "id", "kind", "path", "headers", "payload", "priority", "seq",
  "deadline_ms", "max_staleness_s", "min_change_pct",
  "max_bytes", "quality_floor"
];

var PRESETS = {
  request: {
    label: "Fully-populated request",
    hint: "Every canonical field is set, so any form that cannot carry a field has something to lose.",
    message: {
      id: "msg-001", kind: "request", path: "/sensors/kitchen/temperature",
      headers: [["content-type", "application/json"], ["x-trace", "abc123"]],
      payload: "{\"celsius\": 21.4}",
      priority: 8, seq: 42, deadline_ms: 250,
      max_staleness_s: 30, min_change_pct: 2.5,
      max_bytes: 4096, quality_floor: 0.9
    }
  },
  event: {
    label: "Event with freshness budget",
    hint: "An event carrying a freshness budget (max staleness + min change) and a small payload.",
    message: {
      id: "msg-002", kind: "event", path: "topics/home/temperature",
      headers: [["source", "sensor-7"]],
      payload: "{\"celsius\": 22.1}",
      priority: 6, seq: 7, deadline_ms: null,
      max_staleness_s: 15, min_change_pct: 0.5,
      max_bytes: null, quality_floor: null
    }
  },
  offer: {
    label: "Offer with negotiation budget",
    hint: "An offer carrying a negotiation budget (max bytes + quality floor) and a deadline.",
    message: {
      id: "msg-003", kind: "offer", path: "/media/photo-42",
      headers: [["accept", "image/webp"]],
      payload: "",
      priority: 4, seq: 3, deadline_ms: 5000,
      max_staleness_s: null, min_change_pct: null,
      max_bytes: 262144, quality_floor: 0.85
    }
  }
};

function clone(msg) {
  var out = {};
  FIELDS.forEach(function (f) {
    out[f] = f === "headers"
      ? msg.headers.map(function (h) { return [h[0], h[1]]; })
      : msg[f];
  });
  return out;
}

function blank(msg) {
  return {
    id: msg.id, kind: msg.kind, path: msg.path, headers: [], payload: "",
    priority: 5, seq: 0, deadline_ms: null,
    max_staleness_s: null, min_change_pct: null,
    max_bytes: null, quality_floor: null
  };
}

/* One adapter round trip: encode msg, decode it back.
   Returns { recovered, losses: [{field, kind, detail}], wire }. */
function roundTrip(msg, adapter) {
  var losses = [];
  var r = blank(msg);
  function dropped(field, detail) {
    losses.push({ field: field, kind: "dropped", detail: detail, adapter: adapter });
  }
  function coerced(field, detail) {
    losses.push({ field: field, kind: "coerced", detail: detail, adapter: adapter });
  }
  function defaulted(field, detail) {
    losses.push({ field: field, kind: "defaulted", detail: detail, adapter: adapter });
  }

  if (adapter === "binary") {
    r = clone(msg);
    return { recovered: r, losses: losses, wire: wireBinary(msg) };
  }

  if (adapter === "text") {
    r.path = msg.path;
    r.headers = clone(msg).headers;
    r.payload = msg.payload;
    r.seq = msg.seq;
    if (msg.kind === "request" || msg.kind === "response") {
      r.kind = msg.kind;
    } else {
      r.kind = "request";
      coerced("kind", "kind \"" + msg.kind + "\" coerced to request form (text has only method/status lines)");
    }
    if (msg.priority !== 5) dropped("priority", "priority " + msg.priority + " dropped (text cannot carry it; decodes back as default 5)");
    if (msg.deadline_ms !== null) dropped("deadline_ms", "deadline_ms " + msg.deadline_ms + " dropped (text cannot carry it)");
    if (msg.max_staleness_s !== null) dropped("max_staleness_s", "max_staleness_s " + msg.max_staleness_s + " dropped (freshness is not a text field)");
    if (msg.min_change_pct !== null) dropped("min_change_pct", "min_change_pct " + msg.min_change_pct + " dropped (freshness is not a text field)");
    if (msg.max_bytes !== null) dropped("max_bytes", "max_bytes " + msg.max_bytes + " dropped (budget is not a text field)");
    if (msg.quality_floor !== null) dropped("quality_floor", "quality_floor " + msg.quality_floor + " dropped (budget is not a text field)");
    return { recovered: r, losses: losses, wire: wireText(msg) };
  }

  if (adapter === "intent") {
    r.path = msg.path;
    r.priority = msg.priority;
    if (msg.kind !== "event") {
      coerced("kind", "kind \"" + msg.kind + "\" coerced to \"event\" (intent decode forces event)");
    }
    r.kind = "event";
    if (msg.max_staleness_s === null) {
      r.max_staleness_s = SIM_DEFAULTS.max_staleness_s;
      defaulted("max_staleness_s", "max_staleness_s was unset; defaulted to " + SIM_DEFAULTS.max_staleness_s + " (simulation default)");
    } else { r.max_staleness_s = msg.max_staleness_s; }
    if (msg.min_change_pct === null) {
      r.min_change_pct = SIM_DEFAULTS.min_change_pct;
      defaulted("min_change_pct", "min_change_pct was unset; defaulted to " + SIM_DEFAULTS.min_change_pct + " (simulation default)");
    } else { r.min_change_pct = msg.min_change_pct; }
    if (msg.payload !== "") dropped("payload", "payload dropped (intent carries no payload)");
    if (msg.headers.length) dropped("headers", "headers dropped (intent carries no headers)");
    if (msg.seq !== 0) dropped("seq", "seq " + msg.seq + " dropped (decodes back as default 0)");
    if (msg.deadline_ms !== null) dropped("deadline_ms", "deadline_ms " + msg.deadline_ms + " dropped (intent cannot carry it)");
    if (msg.max_bytes !== null) dropped("max_bytes", "max_bytes " + msg.max_bytes + " dropped (budget is not an intent field)");
    if (msg.quality_floor !== null) dropped("quality_floor", "quality_floor " + msg.quality_floor + " dropped (budget is not an intent field)");
    return { recovered: r, losses: losses, wire: wireIntent(r, msg) };
  }

  if (adapter === "offer") {
    r.path = msg.path;
    r.priority = msg.priority;
    r.deadline_ms = msg.deadline_ms;
    if (msg.kind !== "offer") {
      coerced("kind", "kind \"" + msg.kind + "\" coerced to \"offer\" (offer decode forces offer)");
    }
    r.kind = "offer";
    if (msg.max_bytes === null) {
      r.max_bytes = SIM_DEFAULTS.max_bytes;
      defaulted("max_bytes", "max_bytes was unset; defaulted to " + SIM_DEFAULTS.max_bytes + " (simulation default)");
    } else { r.max_bytes = msg.max_bytes; }
    if (msg.quality_floor === null) {
      r.quality_floor = SIM_DEFAULTS.quality_floor;
      defaulted("quality_floor", "quality_floor was unset; defaulted to " + SIM_DEFAULTS.quality_floor + " (simulation default)");
    } else { r.quality_floor = msg.quality_floor; }
    if (msg.payload !== "") dropped("payload", "payload dropped (offer carries no payload)");
    if (msg.headers.length) dropped("headers", "headers dropped (offer carries no headers)");
    if (msg.seq !== 0) dropped("seq", "seq " + msg.seq + " dropped (decodes back as default 0)");
    if (msg.max_staleness_s !== null) dropped("max_staleness_s", "max_staleness_s " + msg.max_staleness_s + " dropped (freshness is not an offer field)");
    if (msg.min_change_pct !== null) dropped("min_change_pct", "min_change_pct " + msg.min_change_pct + " dropped (freshness is not an offer field)");
    return { recovered: r, losses: losses, wire: wireOffer(r, msg) };
  }

  throw new Error("unknown adapter: " + adapter);
}

function wireText(msg) {
  var lines = [];
  if (msg.kind === "response") {
    lines.push("HTTP/1.1 200 OK");
  } else {
    lines.push("GET " + msg.path + " HTTP/1.1");
  }
  lines.push("X-Message-Id: " + msg.id);
  lines.push("X-Seq: " + msg.seq);
  msg.headers.forEach(function (h) { lines.push(h[0] + ": " + h[1]); });
  lines.push("");
  lines.push(msg.payload);
  return lines.join("\n");
}

function wireIntent(recovered, original) {
  return JSON.stringify({
    id: original.id,
    topic: original.path,
    priority: original.priority,
    max_staleness_s: recovered.max_staleness_s,
    min_change_pct: recovered.min_change_pct
  }, null, 2);
}

function wireOffer(recovered, original) {
  return JSON.stringify({
    id: original.id,
    path: original.path,
    priority: original.priority,
    deadline_ms: original.deadline_ms,
    max_bytes: recovered.max_bytes,
    quality_floor: recovered.quality_floor
  }, null, 2);
}

function wireBinary(msg) {
  /* Schematic hex rendering of a TLV frame: magic "RS", version 1,
     then one length-prefixed entry per field. Labelled schematic in
     the page copy; not captured bytes from the Python adapter. */
  var parts = ["52 53 01  (magic \"RS\", version 1)"];
  FIELDS.forEach(function (f) {
    var v = f === "headers"
      ? msg.headers.map(function (h) { return h[0] + "=" + h[1]; }).join(";")
      : String(msg[f]);
    var hex = "";
    for (var i = 0; i < Math.min(v.length, 18); i++) {
      hex += ("0" + v.charCodeAt(i).toString(16)).slice(-2) + " ";
    }
    parts.push("TLV " + f + " len=" + v.length + "  " + hex.trim() + (v.length > 18 ? " …" : ""));
  });
  return parts.join("\n");
}

/* Fidelity: field-weighted exact match, headers partial credit
   proportional, freshness/budget pairs split half/half. */
function fidelity(original, recovered) {
  var parts = [];
  function add(name, weight, fraction) {
    parts.push({ name: name, weight: weight, fraction: fraction, earned: weight * fraction });
  }
  add("payload", FIDELITY_WEIGHTS.payload, original.payload === recovered.payload ? 1 : 0);
  add("path", FIDELITY_WEIGHTS.path, original.path === recovered.path ? 1 : 0);
  add("kind", FIDELITY_WEIGHTS.kind, original.kind === recovered.kind ? 1 : 0);
  var headerFraction;
  if (!original.headers.length && !recovered.headers.length) {
    headerFraction = 1;
  } else {
    var rec = {};
    recovered.headers.forEach(function (h) { rec[h[0]] = h[1]; });
    var matched = original.headers.filter(function (h) { return rec[h[0]] === h[1]; }).length;
    headerFraction = matched / Math.max(original.headers.length, recovered.headers.length);
  }
  add("headers", FIDELITY_WEIGHTS.headers, headerFraction);
  add("priority", FIDELITY_WEIGHTS.priority, original.priority === recovered.priority ? 1 : 0);
  add("seq", FIDELITY_WEIGHTS.seq, original.seq === recovered.seq ? 1 : 0);
  add("deadline_ms", FIDELITY_WEIGHTS.deadline_ms, original.deadline_ms === recovered.deadline_ms ? 1 : 0);
  var fresh = ((original.max_staleness_s === recovered.max_staleness_s ? 0.5 : 0) +
               (original.min_change_pct === recovered.min_change_pct ? 0.5 : 0));
  add("freshness", FIDELITY_WEIGHTS.freshness, fresh);
  var budget = ((original.max_bytes === recovered.max_bytes ? 0.5 : 0) +
                (original.quality_floor === recovered.quality_floor ? 0.5 : 0));
  add("budget", FIDELITY_WEIGHTS.budget, budget);
  var total = parts.reduce(function (s, p) { return s + p.earned; }, 0);
  return { total: total, parts: parts };
}

function fmt(value) {
  if (value === null || value === undefined) return "— (unset)";
  if (Array.isArray(value)) {
    return value.length
      ? value.map(function (h) { return h[0] + ": " + h[1]; }).join("; ")
      : "— (none)";
  }
  if (value === "") return "— (empty)";
  return String(value);
}

function sameValue(a, b) {
  return JSON.stringify(a) === JSON.stringify(b);
}

/* ---- DOM ---- */
var $ = function (id) { return document.getElementById(id); };
var reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");

function fieldStatus(field, original, afterSource, afterTarget, losses) {
  var entries = losses.filter(function (l) { return l.field === field; });
  if (sameValue(original[field], afterTarget[field]) && !entries.length) {
    return { word: "Carried", mark: "✓", cls: "carried" };
  }
  if (entries.some(function (l) { return l.kind === "coerced"; })) {
    return { word: "Coerced", mark: "⇄", cls: "coerced" };
  }
  if (entries.some(function (l) { return l.kind === "dropped"; })) {
    return { word: "Dropped", mark: "✕", cls: "dropped" };
  }
  if (entries.some(function (l) { return l.kind === "defaulted"; })) {
    return { word: "Defaulted", mark: "◐", cls: "defaulted" };
  }
  if (sameValue(original[field], afterTarget[field])) {
    return { word: "Carried", mark: "✓", cls: "carried" };
  }
  return { word: "Changed", mark: "!", cls: "coerced" };
}

function translate(animate) {
  var preset = PRESETS[$("preset").value];
  var original = clone(preset.message);
  var src = $("source").value;
  var dst = $("target").value;

  var step1 = roundTrip(original, src);
  var step2 = roundTrip(step1.recovered, dst);
  var losses = step1.losses.concat(step2.losses);
  var score = fidelity(original, step2.recovered);

  $("preset-hint").textContent = preset.hint;
  $("source-form-name").textContent = "— " + src;
  $("target-form-name").textContent = "— " + dst;
  $("source-wire").textContent = step1.wire;
  $("target-wire").textContent = step2.wire;

  var rows = FIELDS.map(function (f) {
    var st = fieldStatus(f, original, step1.recovered, step2.recovered, losses);
    return "<tr class=\"row-" + st.cls + "\">" +
      "<th scope=\"row\"><code>" + f + "</code></th>" +
      "<td>" + escapeHtml(fmt(original[f])) + "</td>" +
      "<td>" + escapeHtml(fmt(step1.recovered[f])) + "</td>" +
      "<td>" + escapeHtml(fmt(step2.recovered[f])) + "</td>" +
      "<td><span class=\"chip chip-" + st.cls + "\"><span aria-hidden=\"true\">" + st.mark + "</span> " + st.word + "</span></td></tr>";
  }).join("");
  $("field-rows").innerHTML = rows;

  $("loss-list").innerHTML = losses.map(function (l) {
    return "<li><span class=\"chip chip-" + l.kind + "\">" + capitalise(l.kind) + "</span> " +
      "<code>" + l.field + "</code> via <code>" + l.adapter + "</code> — " + escapeHtml(l.detail) + "</li>";
  }).join("");
  $("lossless-note").hidden = losses.length > 0;

  $("fidelity-value").textContent = score.total.toFixed(3);
  $("fidelity-words").textContent =
    score.total >= 0.999 ? "Lossless on this route — every weighted field survived."
    : score.total >= 0.75 ? "Mostly intact — the losses above are real but bounded."
    : score.total >= 0.45 ? "Heavily lossy — check the dropped fields before trusting this route."
    : "Severely lossy — little of the original message survives this route.";

  $("fidelity-breakdown").innerHTML = score.parts.map(function (p) {
    var pct = Math.round(p.fraction * 100);
    return "<div class=\"fb-row\">" +
      "<span class=\"fb-name\"><code>" + p.name + "</code> <span class=\"fb-weight\">w " + p.weight.toFixed(3) + "</span></span>" +
      "<span class=\"fb-bar\" role=\"img\" aria-label=\"" + p.name + ": " + pct + " percent of its weight earned\">" +
      "<span class=\"fb-fill\" style=\"width:" + pct + "%\"></span></span>" +
      "<span class=\"fb-pct\">" + pct + "%</span></div>";
  }).join("");

  var carried = FIELDS.filter(function (f) {
    return fieldStatus(f, original, step1.recovered, step2.recovered, losses).word === "Carried";
  }).length;
  $("status").textContent =
    "Translated " + preset.label.toLowerCase() + " from " + src + " to " + dst + ": " +
    carried + " of " + FIELDS.length + " fields carried, " + losses.length +
    " loss entr" + (losses.length === 1 ? "y" : "ies") +
    ", fidelity " + score.total.toFixed(3) + ".";

  revealSteps(animate);
}

function revealSteps(animate) {
  var steps = Array.prototype.slice.call(document.querySelectorAll(".step"));
  if (!animate || reducedMotion.matches) {
    steps.forEach(function (s) { s.classList.add("shown"); });
    return;
  }
  steps.forEach(function (s) { s.classList.remove("shown"); });
  steps.forEach(function (s, i) {
    window.setTimeout(function () { s.classList.add("shown"); }, 120 + i * 260);
  });
}

function escapeHtml(s) {
  return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}
function capitalise(s) { return s.charAt(0).toUpperCase() + s.slice(1); }

/* ---- Benchmark table ---- */
/* Embedded fallback placeholder: deliberately number-free. It is shown
   only when ../bench/results.json cannot be loaded, and is labelled as
   fallback in the status line and in every row. Integration aligns the
   live table to the real results file. */
var BENCH_FALLBACK = ADAPTERS.map(function (src) {
  return ADAPTERS.map(function (dst) {
    return { route: src + " → " + dst, mean: null, min: null, bytes: null, us: null, fallback: true };
  });
}).reduce(function (a, b) { return a.concat(b); }, []);

function normaliseBench(data) {
  var rows = null;
  if (Array.isArray(data)) rows = data;
  else if (data && Array.isArray(data.results)) rows = data.results;
  else if (data && Array.isArray(data.pairs)) rows = data.pairs;
  else if (data && data.pairs && typeof data.pairs === "object") {
    rows = Object.keys(data.pairs).map(function (k) {
      var v = data.pairs[k]; v = (v && typeof v === "object") ? v : {};
      if (!v.route) v.route = k;
      return v;
    });
  }
  if (!rows || !rows.length) return null;
  return rows.map(function (r) {
    var src = r.src || r.from || r.source || r.source_adapter;
    var dst = r.dst || r.to || r.target || r.target_adapter;
    return {
      route: r.route || (src && dst ? src + " → " + dst : "—"),
      mean: pick(r, ["fidelity_mean", "mean_fidelity", "fidelity", "mean"]),
      min: pick(r, ["fidelity_min", "min_fidelity", "min"]),
      bytes: pick(r, ["wire_bytes", "bytes", "mean_wire_bytes", "wire_size"]),
      us: pick(r, ["encode_decode_us_median", "median_us", "us_median", "encode_decode_us", "micros_median"]),
      fallback: false
    };
  });
}
function pick(obj, keys) {
  for (var i = 0; i < keys.length; i++) {
    if (typeof obj[keys[i]] === "number") return obj[keys[i]];
  }
  return null;
}
function fmtNum(v, digits) {
  return v === null || v === undefined ? "—" : Number(v).toFixed(digits);
}
function renderBench(rows, isFallback) {
  $("bench-rows").innerHTML = rows.map(function (r) {
    return "<tr" + (isFallback ? " class=\"bench-fallback-row\"" : "") + ">" +
      "<th scope=\"row\"><code>" + escapeHtml(r.route) + "</code>" +
      (isFallback ? " <span class=\"chip chip-defaulted\">Fallback</span>" : "") + "</th>" +
      "<td>" + fmtNum(r.mean, 3) + "</td><td>" + fmtNum(r.min, 3) + "</td>" +
      "<td>" + fmtNum(r.bytes, 0) + "</td><td>" + fmtNum(r.us, 1) + "</td></tr>";
  }).join("");
  $("bench-status").textContent = isFallback
    ? "Fallback placeholder shown: bench/results.json could not be loaded, so no benchmark numbers are displayed rather than invented ones."
    : "Loaded " + rows.length + " routes from bench/results.json.";
}

function loadBench() {
  if (!window.fetch) { renderBench(BENCH_FALLBACK, true); return; }
  fetch("../bench/results.json")
    .then(function (res) { if (!res.ok) throw new Error("HTTP " + res.status); return res.json(); })
    .then(function (data) {
      var rows = normaliseBench(data);
      if (!rows) throw new Error("unrecognised results shape");
      renderBench(rows, false);
    })
    .catch(function () { renderBench(BENCH_FALLBACK, true); });
}

/* ---- Wiring ---- */
document.addEventListener("DOMContentLoaded", function () {
  $("controls").addEventListener("submit", function (ev) {
    ev.preventDefault();
    translate(true);
  });
  ["preset", "source", "target"].forEach(function (id) {
    $(id).addEventListener("change", function () { translate(false); });
  });
  $("swap").addEventListener("click", function () {
    var s = $("source").value;
    $("source").value = $("target").value;
    $("target").value = s;
    translate(true);
    $("status").textContent += " Source and target swapped.";
  });
  translate(false);
  loadBench();
  var loading = $("loading");
  loading.classList.add("done");
  window.setTimeout(function () { loading.remove(); }, reducedMotion.matches ? 0 : 350);
});
