/* Remnant-roll inventory review table. Fetches the native occupancy review
 * and renders committable intervals plus rejected segments with reasons. */
(function () {
  "use strict";

  function fmtInt(x) {
    return Number(x).toLocaleString("zh-CN", { maximumFractionDigits: 0 });
  }
  function fmt1(x) {
    return Number(x).toLocaleString("zh-CN", {
      minimumFractionDigits: 1,
      maximumFractionDigits: 1,
    });
  }

  function spanText(span) {
    return "[" + fmt1(span[0]) + ", " + fmt1(span[1]) + "]";
  }

  function appendSpans(parent, spans, cls) {
    if (!spans.length) {
      const em = document.createElement("span");
      em.className = "muted";
      em.textContent = "—";
      parent.appendChild(em);
      return;
    }
    spans.forEach(function (s, i) {
      const chip = document.createElement("span");
      chip.className = "span-chip " + cls;
      chip.textContent = spanText(s);
      parent.appendChild(chip);
    });
  }

  function render(table) {
    const readout = document.getElementById("build-readout");
    readout.textContent =
      "首表汇总 " + fmtInt(table.records_total) + " 条记录 · " +
      table.workers + " 核 · " + fmt1(table.build_ms) + " ms";

    const summary = document.getElementById("review-summary");
    const totalCommittable = table.rolls.reduce(function (acc, r) {
      return acc + r.committable_total_mm;
    }, 0);
    const totalRejected = table.rolls.reduce(function (acc, r) {
      return acc + r.rejected.length;
    }, 0);
    const chips = [
      ["余卷", table.roll_count + " 卷", ""],
      ["可承诺合计", fmtInt(totalCommittable) + " mm", "clean"],
      ["拒收段", totalRejected + " 段", totalRejected ? "blocked" : "clean"],
      ["最小可承诺", fmt1(table.min_committable_mm) + " mm", ""],
    ];
    chips.forEach(function (c) {
      const el = document.createElement("span");
      el.className = "chip " + c[2];
      el.textContent = c[0] + " " + c[1];
      summary.appendChild(el);
    });

    const tbody = document.getElementById("review-tbody");
    table.rolls.forEach(function (r) {
      const tr = document.createElement("tr");

      const id = document.createElement("td");
      id.className = "mono";
      id.textContent = r.roll_id;
      tr.appendChild(id);

      const len = document.createElement("td");
      len.className = "mono";
      len.textContent = fmtInt(r.book_length_mm) + " / " + fmt1(r.measured_length_mm);
      tr.appendChild(len);

      const counts = document.createElement("td");
      counts.className = "mono";
      counts.textContent = r.seams + " / " + r.gaps + " / " + fmtInt(r.records);
      tr.appendChild(counts);

      const area = document.createElement("td");
      area.className = "mono";
      area.textContent = fmtInt(r.occupied_area_mm2);
      area.title = "理想矩形开单: " + fmtInt(r.ideal_rect_area_mm2) + " mm²";
      tr.appendChild(area);

      const spans = document.createElement("td");
      appendSpans(spans, r.committable, "committable");
      tr.appendChild(spans);

      const total = document.createElement("td");
      total.className = "mono";
      total.textContent = fmtInt(r.committable_total_mm) + " mm";
      tr.appendChild(total);

      const util = document.createElement("td");
      util.className = "mono";
      util.textContent = (r.utilisation * 100).toFixed(1) + "%";
      tr.appendChild(util);

      const rej = document.createElement("td");
      rej.className = "rej-cell";
      if (r.note) {
        const note = document.createElement("div");
        note.className = "rej-note";
        note.textContent = r.note;
        rej.appendChild(note);
      }
      r.rejected.forEach(function (s) {
        const item = document.createElement("div");
        item.className = "rej-item";
        item.textContent =
          "[" + fmt1(s.x0) + ", " + fmt1(s.x1) + "] " + s.reason;
        rej.appendChild(item);
      });
      if (!r.rejected.length && !r.note) {
        const ok = document.createElement("span");
        ok.className = "muted";
        ok.textContent = "—";
        rej.appendChild(ok);
      }
      tr.appendChild(rej);

      tbody.appendChild(tr);
    });
  }

  fetch("/api/remnant/review")
    .then(function (resp) { return resp.json(); })
    .then(render)
    .catch(function (err) {
      document.getElementById("build-readout").textContent =
        "加载失败: " + err;
    });
})();
