/* Trial-cutting console front end.
 *
 * Coordinate discipline: the roll model lives in millimetres and the SVG
 * viewBox is the single source of truth for the mm -> pixel mapping. Scrolling
 * only translates the viewport; nothing rewrites piece coordinates, so the
 * "home" action returns to the exact x=0 origin of the original roll.
 */
"use strict";

const SVG_NS = "http://www.w3.org/2000/svg";
const PX_PER_MM = 0.55;
const RULER_STEP_MM = 1000;

const state = {
  scenario: null,
  pieces: [],
  release: [],
  selected: null,
};

const svg = document.getElementById("roll-svg");
const viewport = document.getElementById("roll-viewport");
const ruler = document.getElementById("ruler");
const tableEl = document.getElementById("release-table");
const summaryEl = document.getElementById("summary");
const inspectorEl = document.getElementById("inspector");
const readout = document.getElementById("scroll-readout");
const commitBtn = document.getElementById("commit-btn");
const homeBtn = document.getElementById("home-btn");
const selectEl = document.getElementById("scenario-select");

function el(name, attrs = {}, text) {
  const node = document.createElementNS(SVG_NS, name);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  if (text !== undefined) node.textContent = text;
  return node;
}

function pointsAttr(poly) {
  return poly.map((p) => `${p[0].toFixed(3)},${p[1].toFixed(3)}`).join(" ");
}

function statusOf(pieceId) {
  const row = state.release.find((r) => r.piece_id === pieceId);
  return row ? row.status : "releasable";
}

async function fetchJson(url, options) {
  const resp = await fetch(url, options);
  if (!resp.ok) throw new Error(`${url} -> ${resp.status}`);
  return resp.json();
}

async function loadScenario() {
  state.scenario = await fetchJson("/api/scenario");
  const data = await fetchJson("/api/pieces");
  state.pieces = data.pieces;
  state.release = data.release_table;
  selectEl.innerHTML = "";
  for (const name of state.scenario.available) {
    const opt = document.createElement("option");
    opt.value = name;
    opt.textContent = name;
    if (name === state.scenario.active) opt.selected = true;
    selectEl.appendChild(opt);
  }
  renderRoll();
  renderTable();
  renderInspector();
  updateCommitState(data.pending_moves);
}

function renderRoll() {
  const sc = state.scenario;
  const widthMm = sc.roll_length_mm;
  const heightMm = sc.roll_width_mm;
  svg.innerHTML = "";
  // Geometry stays in millimetres; the viewBox is the mm model and CSS sizes
  // the rendered SVG while preserving aspect ratio, so the ruler and the
  // scroll readout can map pixels back to exact mm positions.
  svg.setAttribute("width", widthMm * PX_PER_MM);
  svg.setAttribute("height", heightMm * PX_PER_MM);
  svg.setAttribute(
    "viewBox",
    `0 0 ${widthMm.toFixed(1)} ${heightMm.toFixed(1)}`
  );

  // Background roll surface.
  svg.appendChild(
    el("rect", {
      x: 0, y: 0, width: widthMm, height: heightMm,
      fill: "#111823",
    })
  );

  // Origin marker, anchoring the "return to origin" action.
  const origin = el("g", { class: "origin" });
  origin.appendChild(
    el("line", {
      x1: 0, y1: 0, x2: 0, y2: heightMm,
      stroke: "#4f9cf9", "stroke-width": 3,
    })
  );
  origin.appendChild(
    el("text", { x: 8, y: 24, class: "piece-label", fill: "#4f9cf9" }, "x=0")
  );
  svg.appendChild(origin);

  // Forbidden splice zones plus their seam centre lines.
  for (const zone of sc.zones) {
    svg.appendChild(
      el("polygon", { points: pointsAttr(zone), class: "zone" })
    );
    const midA = [
      (zone[0][0] + zone[3][0]) / 2,
      (zone[0][1] + zone[3][1]) / 2,
    ];
    const midB = [
      (zone[1][0] + zone[2][0]) / 2,
      (zone[1][1] + zone[2][1]) / 2,
    ];
    svg.appendChild(
      el("line", {
        x1: midA[0], y1: midA[1], x2: midB[0], y2: midB[1],
        class: "seam-line",
      })
    );
  }

  // Pieces: cut outline, dashed safety margin, first-hit marker.
  for (const piece of state.pieces) {
    const status = statusOf(piece.piece_id);
    const g = el("g", {
      class:
        `piece ${status === "blocked" ? "blocked" : ""} ` +
        `${piece.staged ? "pending" : ""}`,
      "data-id": piece.piece_id,
    });
    if (state.selected === piece.piece_id) g.classList.add("selected");

    g.appendChild(
      el("polygon", {
        points: pointsAttr(marginOutlineOf(piece)),
        class: "safety",
      })
    );
    g.appendChild(
      el("polygon", { points: pointsAttr(piece.polygon), class: "fill" })
    );
    if (piece.staged_polygon) {
      g.appendChild(
        el("polygon", {
          points: pointsAttr(piece.staged_polygon),
          class: "staged-ghost",
        })
      );
    }
    if (status === "blocked" && piece.point) {
      g.appendChild(
        el("circle", {
          cx: piece.point[0], cy: piece.point[1], r: 9,
          class: "first-hit",
        })
      );
      g.appendChild(
        el("text", {
          x: piece.point[0] + 12, y: piece.point[1] - 10,
          class: "piece-label",
        }, `#${piece.piece_id} 首个越界点`)
      );
    }
    const anchor = piece.polygon[0];
    g.appendChild(
      el("text", {
        x: anchor[0] + 4, y: anchor[1] + 16, class: "piece-label",
      }, `#${piece.piece_id}`)
    );
    g.addEventListener("click", () => selectPiece(piece.piece_id));
    svg.appendChild(g);
  }
}

function marginOutlineOf(piece) {
  const xs = piece.polygon.map((p) => p[0]);
  const ys = piece.polygon.map((p) => p[1]);
  const x0 = Math.min(...xs) - piece.margin;
  const x1 = Math.max(...xs) + piece.margin;
  const y0 = Math.min(...ys) - piece.margin;
  const y1 = Math.max(...ys) + piece.margin;
  return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]];
}

function renderRuler() {
  const sc = state.scenario;
  if (!sc) return;
  const leftMm = viewport.scrollLeft / PX_PER_MM;
  const widthPx = viewport.clientWidth;
  const visibleMm = widthPx / PX_PER_MM;
  ruler.innerHTML = "";
  const start = Math.floor(leftMm / RULER_STEP_MM) * RULER_STEP_MM;
  for (let x = start; x <= leftMm + visibleMm + RULER_STEP_MM;
       x += RULER_STEP_MM) {
    const tick = document.createElement("div");
    tick.className = "tick major";
    tick.style.left = `${(x - leftMm) * PX_PER_MM}px`;
    tick.textContent = `${(x / 1000).toFixed(0)} m`;
    ruler.appendChild(tick);
  }
}

function renderTable() {
  tableEl.innerHTML = "";
  const counts = { releasable: 0, blocked: 0, pending: 0 };
  for (const row of state.release) {
    counts[row.status] += 1;
    const div = document.createElement("div");
    div.className = `row ${row.status}`;
    if (state.selected === row.piece_id) div.style.outline = "1px solid #4f9cf9";
    const point = row.point
      ? `首个越界点 (${row.point[0].toFixed(2)}, ${row.point[1].toFixed(2)}) mm`
      : "无越界点";
    div.innerHTML =
      `<div><span class="pid">#${row.piece_id}</span> ` +
      `<span class="badge ${row.status}">${statusText(row.status)}</span></div>` +
      `<div class="meta">zone=${row.zone_id} 间距=${row.distance.toFixed(2)} mm · ${point}</div>` +
      `<div class="reason">${row.reason}</div>`;
    div.addEventListener("click", () => {
      selectPiece(row.piece_id);
      centerOnPiece(row.piece_id);
    });
    tableEl.appendChild(div);
  }
  summaryEl.innerHTML =
    `<span class="chip clean">可裁 ${counts.releasable}</span>` +
    `<span class="chip blocked">碰缝 ${counts.blocked}</span>` +
    `<span class="chip pending">待提交 ${counts.pending}</span>`;
}

function statusText(status) {
  return { releasable: "可裁放行", blocked: "碰缝阻断", pending: "待提交" }[
    status
  ] || status;
}

function selectPiece(pieceId) {
  state.selected = pieceId;
  renderRoll();
  renderTable();
  renderInspector();
}

function centerOnPiece(pieceId) {
  const piece = state.pieces.find((p) => p.piece_id === pieceId);
  if (!piece) return;
  const cx = (Math.min(...piece.polygon.map((q) => q[0])) +
              Math.max(...piece.polygon.map((q) => q[0]))) / 2;
  viewport.scrollTo({
    left: cx * PX_PER_MM - viewport.clientWidth / 2,
    behavior: "smooth",
  });
}

function renderInspector() {
  const piece = state.pieces.find((p) => p.piece_id === state.selected);
  if (!piece) {
    inspectorEl.innerHTML = '<p class="muted">点击画布中的裁片进行选择。</p>';
    return;
  }
  const row = state.release.find((r) => r.piece_id === piece.piece_id);
  inspectorEl.innerHTML =
    `<div class="kv"><span>片号</span><span>#${piece.piece_id}</span></div>` +
    `<div class="kv"><span>状态</span><span class="badge ${row.status}">${statusText(row.status)}</span></div>` +
    `<div class="kv"><span>安全边距</span><span>${piece.margin.toFixed(1)} mm</span></div>` +
    `<div class="kv"><span>最近禁区</span><span>zone ${piece.zone_id}</span></div>` +
    `<div class="kv"><span>实测间距</span><span>${piece.distance.toFixed(3)} mm</span></div>` +
    (piece.point
      ? `<div class="kv"><span>首个越界点</span><span>${piece.point[0].toFixed(2)}, ${piece.point[1].toFixed(2)}</span></div>`
      : "") +
    `<div class="move-btns">
       <input id="dx" type="number" step="1" value="0" title="dx mm" />
       <input id="dy" type="number" step="1" value="0" title="dy mm" />
       <button id="stage-btn" type="button">暂存移动</button>
       <button id="discard-btn" type="button">撤销暂存</button>
     </div>`;
  document.getElementById("stage-btn").addEventListener("click",
    () => stageTranslation(piece.piece_id));
  document.getElementById("discard-btn").addEventListener("click",
    () => discardMove(piece.piece_id));
}

async function stageTranslation(pieceId) {
  const dx = parseFloat(document.getElementById("dx").value) || 0;
  const dy = parseFloat(document.getElementById("dy").value) || 0;
  const data = await postJson("/api/move/translate",
    { piece_id: pieceId, dx, dy });
  absorbPieces(data);
}

async function discardMove(pieceId) {
  const data = await postJson("/api/move/discard", { piece_id: pieceId });
  absorbPieces(data);
}

async function postJson(url, body) {
  return fetchJson(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

function absorbPieces(data) {
  state.pieces = data.pieces;
  state.release = data.release_table;
  renderRoll();
  renderTable();
  renderInspector();
  updateCommitState(data.pending_moves);
}

function updateCommitState(hasPending) {
  commitBtn.disabled = !hasPending;
}

commitBtn.addEventListener("click", async () => {
  const data = await postJson("/api/move/commit", {});
  absorbPieces(data);
});

homeBtn.addEventListener("click", () => {
  // Exact return to the original roll origin; scroll math is in mm.
  viewport.scrollTo({ left: 0, behavior: "smooth" });
});

selectEl.addEventListener("change", async () => {
  await postJson("/api/scenario/switch", { name: selectEl.value });
  state.selected = null;
  await loadScenario();
  viewport.scrollTo({ left: 0 });
});

viewport.addEventListener("scroll", () => {
  const xMm = viewport.scrollLeft / PX_PER_MM;
  readout.textContent = `x = ${xMm.toFixed(1)} mm`;
  renderRuler();
});

window.addEventListener("resize", renderRuler);

loadScenario().then(() => {
  renderRuler();
}).catch((err) => {
  console.error(err);
  document.body.insertAdjacentHTML(
    "beforeend", `<pre style="color:#ff5a6a">加载失败: ${err}</pre>`
  );
});
