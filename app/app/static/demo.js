(function () {
  // Queries the example buttons fill in. Edit this list before the demo.
  var EXAMPLES = [
    "black nitrile gloves 5 mil",
    "gloves without latex or nitrile",
    "nitrle gloves size large",
    "non insulated gloves",
    "SKF 6205-2RS deep groove ball bearing",
    "bearing 25 mm bore 52 mm od",
    "shielded ball bearing",
    "skf 6204-2rs ball bearing 20 mm bore 47 mm od",
    "nsk 6205zz c3 bearing",
    "timken angular contact bearing 40 mm bore",
    "fag angular contact ball bearing 7208 b",
    "open ball bearing with snap ring 25 mm bore",
    "double row angular contact bearing 35 mm bore",
    "double shielded ball bearing 1 in bore",
    "bearing 1-5/8 in od 3/4 in bore shielded",
    "flanged ball bearing 8 mm bore",
    "steel 12 in"
  ];  var OPS = { eq: "", ne: "not", between: "between", gt: "more than", lt: "less than", ge: "at least", le: "at most" };
  var STATUS = { accepted: "Accepted", needs_review: "Needs review", rejected: "Low confidence" };
  var COLORS = ["#F2C230", "#3E7CB1", "#2F9E8F", "#C4622D", "#7A5BA6", "#6A8D2F", "#C04A7A", "#4F5D75"];

  var $ = function (id) { return document.getElementById(id); };
  var colorFor = {};
  var lastResponse = null;
  var view = "summary";

  function prettyAttr(name) {
    if (!name) return "";
    if (/^ATTR_/.test(name)) {
      var words = name.replace(/^ATTR_/, "").toLowerCase().split("_");
      words[0] = words[0].charAt(0).toUpperCase() + words[0].slice(1);
      return words.join(" ");
    }
    return name;
  }
  function prettyRole(role) {
    return String(role || "").toLowerCase().replace(/_/g, " ");
  }
  function color(attr) {
    if (!colorFor[attr]) colorFor[attr] = COLORS[Object.keys(colorFor).length % COLORS.length];
    return colorFor[attr];
  }
  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }
  function formatValue(c) {
    var v = c.value;
    if (typeof v === "number" && Number.isInteger(v)) v = String(v);
    return v == null ? "Awaiting review" : String(v) + (c.unit ? " " + c.unit : "") + (c.suggestion ? " (suggested)" : "");
  }

  // ---- examples ----
  EXAMPLES.forEach(function (q) {
    var b = el("button", "", q);
    b.type = "button";
    b.addEventListener("click", function () { $("q").value = q; run(q); });
    $("examples").appendChild(b);
  });

  // ---- engine status (also warms the extractor up, so the first search is fast) ----
  function checkEngine() {
    return fetch("/api/extract/health").then(function (r) { return r.json(); }).then(function (h) {
    if (h.status !== "ok") throw new Error(h.error || "unavailable");
    $("engine").innerHTML = "";
    $("engine").append("Engine: ", el("b", "", h.backend === "hybrid" ? "Hybrid extractor" : "Category-first model"), " · " + h.categories.length + " categories");
    if (h.model_service) $("engine").append(h.model_service.status === "ok" ? " · cloud model" : " · cloud model not reachable, using the catalog only");
    }).catch(function () {
      $("engine").textContent = "Extractor not reachable";
    });
  }
  checkEngine();
  document.addEventListener("tabshown", function (event) {
    if (event.detail.tab === "demo") checkEngine();
  });

  // ---- search ----
  $("search").addEventListener("submit", function (e) {
    e.preventDefault();
    var q = $("q").value.trim();
    if (q) run(q);
  });

  function run(q) {
    $("go").disabled = true;
    showMessage("Extracting…");
    fetch("/api/extract", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query: q })
    }).then(function (r) {
      return r.json().then(function (body) { return { ok: r.ok, body: body }; });
    }).then(function (res) {
      if (!res.ok) throw new Error(res.body.detail || res.body.error || "The extractor returned an error.");
      showMessage("");
      render(res.body);
    }).catch(function (err) {
      $("results").hidden = true;
      var msg = err instanceof TypeError
        ? "Can't reach the extractor. Check that the Flask server is still running in the terminal."
        : "Extraction failed: " + err.message;
      showMessage(msg, true);
    }).finally(function () {
      $("go").disabled = false;
    });
  }

  function showMessage(text, isError) {
    var m = $("message");
    m.textContent = text;
    m.className = "message" + (isError ? " error" : "");
  }

  // ---- rendering ----
  function render(data) {
    colorFor = {};
    lastResponse = data;
    // View rows are a presentation of ONE canonical predictor response.
    // The server supplies hybrid decisions and their catalog/review evidence.
    function assertion(entry, accepted) {
      var op = { Wanted: "eq", Excluded: "ne", "More than": "gt", "Less than": "lt",
                 "At least": "ge", "At most": "le", Between: "between" }[entry.request_type] || "eq";
      return { text: entry.text, span: [entry.start, entry.end], family: entry.category || data.category,
        op: op, status: accepted ? "accepted" : "needs_review",
        candidates: [{ attribute: entry.attribute || prettyRole(entry.role),
          value: accepted ? entry.normalized_value : entry.suggested_value, suggestion: !accepted,
          confidence: entry.confidence, converted: entry.converted, range: entry.range,
          evidence: (entry.evidence || []).concat([entry.normalization, entry.reason, entry.request_type]).filter(function (value, index, all) { return value && all.indexOf(value) === index; }) }]
          .concat((entry.alternatives || []).map(function (option) {
            return {attribute: option.attribute, value: option.suggested_value,
              confidence: option.confidence, evidence: option.evidence};
          })) };
    }
    var assertions = (data.extractions || []).map(function (e) { return assertion(e, true); })
      .concat((data.review_candidates || []).filter(function (e) { return e.start != null; })
        .map(function (e) { return assertion(e, false); }));
    var roles = [];

    var fam = { name: data.category };
    var line = $("family");
    line.innerHTML = "";
    line.append("Category: ", el("b", data.category ? "" : "undefined", data.category || "Uncertain"));
    var scores = data.category_scores || {};
    if (data.category && scores[data.category] != null) line.append(" (evidence share " + scores[data.category].toFixed(3) + ")");
    line.append(" · " + data.category_reason);
    if (!data.category) {
      line.append(el("br"), Object.keys(scores).sort(function (a, b) { return scores[b] - scores[a]; })
        .map(function (name) { return name + " " + scores[name].toFixed(3); }).join(" · "));
    }
    line.append(el("br"), data.score_note || "Scores are not calibrated probabilities. Unresolved values need review.");
    (data.review_candidates || []).filter(function (e) { return e.start == null; }).forEach(function (e) {
      line.append(el("br"), e.reason);
    });

    // Parsed query: split the query at every span boundary.
    var marks = assertions.map(function (a) { return { start: a.span[0], end: a.span[1], a: a }; })
      .concat(roles.map(function (r) { return { start: r.span[0], end: r.span[1], role: r }; }))
      .sort(function (x, y) { return x.start - y.start; });

    var parsed = $("parsed");
    parsed.innerHTML = "";
    var q = Array.from(data.query), pos = 0, i = 0;
    function addPlain(text) {
      text.split(/\s+/).filter(Boolean).forEach(function (w) {
        var seg = el("span", "seg miss");
        seg.style.setProperty("--i", i++);
        seg.appendChild(el("span", "word", w));
        parsed.appendChild(seg);
      });
    }
    marks.forEach(function (m) {
      if (m.start < pos) return;
      addPlain(q.slice(pos, m.start).join(""));
      var seg = el("span", "seg");
      seg.style.setProperty("--i", i++);
      seg.appendChild(el("span", "word", q.slice(m.start, m.end).join("")));
      if (m.a) {
        var top = m.a.candidates[0];
        seg.classList.add("hit", m.a.status);
        if (m.a.op === "ne") seg.classList.add("ne");
        seg.style.setProperty("--c", color(top.attribute));
        seg.appendChild(el("span", "tag", (m.a.op === "ne" ? "Not " : "") + prettyAttr(top.attribute)));
      } else {
        seg.classList.add("role");
        seg.appendChild(el("span", "tag", prettyRole(m.role.role)));
      }
      parsed.appendChild(seg);
      pos = m.end;
    });
    addPlain(q.slice(pos).join(""));

    // Table.
    var rows = $("rows");
    rows.innerHTML = "";
    if (!assertions.length) {
      var tr = el("tr");
      var td = el("td", "", "No attributes found in this query.");
      td.colSpan = 6;
      tr.appendChild(td);
      rows.appendChild(tr);
    }
    assertions.forEach(function (a) {
      var top = a.candidates[0];
      var tr = el("tr", a.status);

      tr.appendChild(el("td", "", "\u201C" + a.text + "\u201D"));
      tr.appendChild(el("td")).appendChild(
        el("span", "product" + (a.family === fam.name ? " main" : ""), a.family || ""));

      var attrTd = el("td");
      var sw = el("span", "swatch");
      sw.style.setProperty("--c", color(top.attribute));
      attrTd.append(sw, prettyAttr(top.attribute));
      tr.appendChild(attrTd);

      var valTd = el("td");
      var opLabel = a.op === "between" && top.range ? "from" : OPS[a.op];
      if (opLabel) valTd.append(el("span", "op " + a.op, opLabel + " "));
      valTd.append(el("span", "value", formatValue(top)));
      if (top.converted) valTd.append(el("span", "converted", " = " + formatValue(top.converted)));
      var details = el("details");
      details.appendChild(el("summary", "", "Why"));
      var ul = el("ul");
      (top.evidence || []).forEach(function (ev) { ul.appendChild(el("li", "", ev)); });
      a.candidates.slice(1).forEach(function (c) {
        var li = el("li");
        li.append("Also possible: ", el("span", "alt", prettyAttr(c.attribute) + " = " + formatValue(c)),
          " (score " + Number(c.confidence || 0).toFixed(3) + ")");
        ul.appendChild(li);
      });
      details.appendChild(ul);
      valTd.appendChild(details);
      tr.appendChild(valTd);

      var confTd = el("td");
      var bar = el("div", "bar");
      var track = el("span"), fill = el("i");
      fill.style.width = Math.round(top.confidence * 100) + "%";
      track.appendChild(fill);
      bar.append(track, Number(top.confidence || 0).toFixed(3));
      confTd.appendChild(bar);
      tr.appendChild(confTd);

      tr.appendChild(el("td")).appendChild(el("span", "status " + a.status, STATUS[a.status] || a.status));
      rows.appendChild(tr);
    });

    var un = data.unmatched_tokens || [];
    $("unmatched").hidden = !un.length;
    if (un.length) {
      $("unmatched").innerHTML = "";
      $("unmatched").append("Not recognized: ", el("b", "", un.join(", ")));
    }

    renderJson();
    $("results").hidden = false;
  }

  function summary(data) {
    return {
      query: data.query,
      category: data.category,
      category_reason: data.category_reason,
      category_scores: data.category_scores,
      attributes: (data.extractions || []).map(function (entry) {
        return { text: entry.text, attribute: entry.attribute || prettyRole(entry.role),
          value: entry.normalized_value, request_type: entry.request_type,
          confidence: entry.confidence, status: "accepted" };
      }),
      review_candidates: data.review_candidates
    };
  }

  function highlight(json) {
    var esc = json.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
    return esc.replace(/("(?:\\.|[^"\\])*")(\s*:)?|\b(-?\d+(?:\.\d+)?)\b/g, function (m, str, colon, num) {
      if (str) return colon ? '<span class="k">' + str + "</span>" + colon : '<span class="s">' + str + "</span>";
      return '<span class="n">' + num + "</span>";
    });
  }

  function currentJson() {
    return JSON.stringify(view === "summary" ? summary(lastResponse) : lastResponse, null, 2);
  }
  function renderJson() {
    if (lastResponse) $("json").innerHTML = highlight(currentJson());
  }

  document.querySelectorAll(".tabs button").forEach(function (b) {
    b.addEventListener("click", function () {
      view = b.dataset.view;
      document.querySelectorAll(".tabs button").forEach(function (o) {
        o.setAttribute("aria-selected", String(o === b));
      });
      renderJson();
    });
  });

  $("copy").addEventListener("click", function () {
    if (!lastResponse) return;
    navigator.clipboard.writeText(currentJson()).then(function () {
      $("copy").textContent = "Copied";
      setTimeout(function () { $("copy").textContent = "Copy JSON"; }, 1500);
    });
  });

  var remembered = $("q").value.trim();
  if (remembered) run(remembered);
})();
