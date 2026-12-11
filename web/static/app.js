/* OW Search 联调台 frontend — vanilla JS, no external dependencies. */
"use strict";

const $ = (id) => document.getElementById(id);

const STATUS_TEXT = {
  complete: ["搜索完成：全部在线探头已报告", "st-complete"],
  empty: ["空总线：未检测到存在脉冲", "st-empty"],
  fault: ["故障停搜：某一位正反两次均读到 1", "st-fault"],
  timeout: ["仿真超时", "st-timeout"],
  error: ["仿真/编译错误", "st-error"],
  compile_error: ["RTL 编译失败", "st-error"],
};

/* ---------- Dallas CRC-8 (poly 0x31 reflected = 0x8C) ---------- */
function crc8Maxim(bytes) {
  let crc = 0;
  for (const b of bytes) {
    let inb = b;
    for (let j = 0; j < 8; j++) {
      const mix = (crc ^ inb) & 1;
      crc >>= 1;
      if (mix) crc ^= 0x8c;
      inb >>= 1;
    }
  }
  return crc & 0xff;
}
function romBytes(hex) {
  return (hex.match(/../g) || []).map((h) => parseInt(h, 16));
}
function crcHint(hex) {
  if (!/^[0-9A-Fa-f]{16}$/.test(hex)) return { cls: "na", text: "需 16 位 HEX" };
  const b = romBytes(hex);
  const calc = crc8Maxim(b.slice(0, 7));
  const ok = calc === b[7];
  return {
    cls: ok ? "ok" : "bad",
    text: ok ? `CRC ${calc.toString(16).padStart(2, "0").toUpperCase()} ✓`
             : `CRC 应为 ${calc.toString(16).padStart(2, "0").toUpperCase()}（末字节 ${b[7].toString(16).padStart(2, "0").toUpperCase()}）`,
    calc, ok,
  };
}

/* ---------- state ---------- */
let PRESETS = {};

function currentIds() {
  return [...document.querySelectorAll(".id-input")].map((el) => el.value.trim().toUpperCase());
}

function renderProbeRows(ids) {
  const wrap = $("probeRows");
  wrap.innerHTML = "";
  const n = parseInt($("numDev").value, 10);
  for (let i = 0; i < n; i++) {
    const row = document.createElement("div");
    row.className = "probe-row";
    const val = (ids && ids[i]) ? ids[i] : "";
    row.innerHTML = `
      <span class="probe-tag">探头 ${i}</span>
      <input class="id-input" maxlength="16" spellcheck="false" autocomplete="off"
             placeholder="例如 280102030405069E" value="${val}">
      <span class="crc-hint na">—</span>
      <button type="button" class="btn mini crc-fix" title="按前 7 字节重算 CRC8 并替换末字节">修正CRC</button>`;
    wrap.appendChild(row);
  }
  wrap.querySelectorAll(".id-input").forEach((inp) => {
    inp.addEventListener("input", () => {
      inp.value = inp.value.replace(/[^0-9a-fA-F]/g, "").slice(0, 16).toUpperCase();
      updateCrcHint(inp);
      rebuildFaultTargets();
    });
    updateCrcHint(inp);
  });
  wrap.querySelectorAll(".crc-fix").forEach((btn, i) => {
    btn.addEventListener("click", () => {
      const inp = wrap.querySelectorAll(".id-input")[i];
      const h = inp.value.trim();
      let prefixHex = "";
      if (/^[0-9A-Fa-f]{16}$/.test(h)) prefixHex = h.slice(0, 14);
      else if (/^[0-9A-Fa-f]{14}$/.test(h)) prefixHex = h;
      else {
        alert("请填写至少前 7 字节（14 位 HEX）ROM，末字节将由 CRC 自动计算。");
        return;
      }
      const prefix = romBytes(prefixHex);
      const crc = crc8Maxim(prefix);
      inp.value = prefixHex.toUpperCase() + crc.toString(16).padStart(2, "0").toUpperCase();
      updateCrcHint(inp);
      rebuildFaultTargets();
    });
  });
  rebuildFaultTargets();
  // Fault injection needs at least one configured probe.
  $("faultEnable").disabled = (n === 0);
  if (n === 0) {
    $("faultEnable").checked = false;
    $("faultBox").classList.add("hidden");
  }
}

function updateCrcHint(inp) {
  const hint = inp.closest(".probe-row").querySelector(".crc-hint");
  const r = crcHint(inp.value.trim());
  hint.className = `crc-hint ${r.cls}`;
  hint.textContent = r.text;
}

function rebuildFaultTargets() {
  const sel = $("faultDev");
  const prev = sel.value;
  const ids = currentIds();
  sel.innerHTML = "";
  ids.forEach((id, i) => {
    const opt = document.createElement("option");
    opt.value = String(i);
    opt.textContent = `探头 ${i}${id ? " — " + id.slice(-8) : "（未填ID）"}`;
    sel.appendChild(opt);
  });
  if (prev && [...sel.options].some((o) => o.value === prev)) sel.value = prev;
}

function fillForm(cfg) {
  $("numDev").value = String((cfg.ids || []).length);
  renderProbeRows(cfg.ids || []);
  $("fetchDelay").value = String(cfg.fetch_delay || 0);
  const f = cfg.fault;
  $("faultEnable").checked = !!f;
  $("faultBox").classList.toggle("hidden", !f);
  if (f) {
    $("faultDev").value = String(f.dev ?? 0);
    $("faultRound").value = String(f.round ?? 1);
    $("faultBit").value = String(f.bit ?? 1);
  }
}

/* ---------- API ---------- */
async function fetchJSON(url, opts) {
  const resp = await fetch(url, opts);
  const data = await resp.json();
  if (!resp.ok && !(data && data.ok === false)) {
    throw new Error(data.error || `HTTP ${resp.status}`);
  }
  return data;
}

async function loadHealth() {
  try {
    const h = await fetchJSON("/api/health");
    const parts = [];
    for (const [name, t] of Object.entries(h.tools)) {
      const ok = t.path && !/NOT FOUND|unavailable/.test(t.version || "");
      parts.push(`<span class="${ok ? "ok" : "bad"}">${name}: ${ok ? t.version.split("\n")[0] : "缺失"}</span>`);
    }
    $("health").innerHTML = parts.join("<br>");
  } catch (e) {
    $("health").textContent = "健康检查失败: " + e.message;
  }
}

async function loadPresets() {
  try {
    const data = await fetchJSON("/api/presets");
    PRESETS = data.presets;
    const sel = $("presetSelect");
    sel.innerHTML = "";
    for (const [key, sc] of Object.entries(PRESETS)) {
      const opt = document.createElement("option");
      opt.value = key;
      opt.textContent = sc.name || key;
      sel.appendChild(opt);
    }
    // default to the three-probe performance preset
    sel.value = "three_perf";
    fillForm(PRESETS.three_perf);
  } catch (e) {
    $("runError").classList.remove("hidden");
    $("runError").textContent = "载入预设失败: " + e.message;
  }
}

async function loadSynth(force) {
  $("synthLoading").classList.remove("hidden");
  $("synthBody").classList.add("hidden");
  try {
    const d = await fetchJSON(`/api/synth${force ? "?refresh=1" : ""}`);
    $("synthLoading").classList.add("hidden");
    $("synthBody").classList.remove("hidden");
    $("synthFF").textContent = `${d.ff_count} / ${d.ff_limit}`;
    $("synthLatch").textContent = String(d.latch_count);
    $("synthCells").textContent = String(d.total_cells);
    const ffBadge = $("synthFFBadge");
    ffBadge.className = "badge " + (d.ff_within_limit ? "ff-ok" : "ff-bad");
    const latchBadge = $("synthLatchBadge");
    latchBadge.className = "badge " + (d.no_latches ? "latch-ok" : "latch-bad");
    const okBadge = $("synthOkBadge");
    const allOk = d.ok && d.ff_within_limit && d.no_latches;
    okBadge.className = "badge " + (allOk ? "synth-ok" : "synth-bad");
    $("synthOk").textContent = allOk ? "FF≤200 且无锁存" : "不满足";
    const pct = Math.min(100, (d.ff_count / d.ff_limit) * 100);
    $("ffBarFill").style.width = pct + "%";
    const tb = $("cellTableBody");
    tb.innerHTML = "";
    const entries = Object.entries(d.cell_counts).sort((a, b) => b[1] - a[1]);
    for (const [t, n] of entries.slice(0, 18)) {
      const tr = document.createElement("tr");
      tr.innerHTML = `<td class="mono">${t}</td><td>${n}</td>`;
      tb.appendChild(tr);
    }
    $("synthStat").textContent = d.stat_text || "(no stat output)";
  } catch (e) {
    $("synthLoading").textContent = "综合结果加载失败: " + e.message;
  }
}

function esc(s) {
  return String(s).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function renderResult(d, cfg) {
  $("resultCard").classList.remove("hidden");
  const [txt, cls] = STATUS_TEXT[d.status] || [d.status, "st-error"];
  const st = $("rStatus");
  st.textContent = txt;
  st.className = "b-value " + cls;
  st.parentElement.className = "badge badge-status " + cls;

  $("rFound").textContent = String(d.found);
  $("rFault").textContent = d.fault_bit ? `第 ${d.fault_bit} 位` : "—";
  $("rTicks").textContent = String(d.ticks);

  // budget badge: only meaningful for 3 probes with no host stall
  const budget = $("rBudgetBadge");
  if (cfg.ids.length === 3 && cfg.fetch_delay === 0) {
    const ok = d.ticks <= 47000;
    budget.className = "badge " + (ok ? "budget-ok" : "budget-bad");
    $("rBudget").textContent = `${d.ticks} ≤ 47000 ${ok ? "✓" : "✗"}`;
  } else {
    budget.className = "badge";
    $("rBudget").textContent = "仅3只无延迟时考核";
  }

  // fault echo
  const echo = $("faultEcho");
  if (d.status === "fault" && d.injected_fault) {
    const f = d.injected_fault;
    echo.classList.remove("hidden");
    echo.innerHTML =
      `注入掉线：探头 <b>#${f.dev}</b> 自第 <b>${f.round}</b> 轮第 <b>${f.bit}</b> 位起不驱动总线；` +
      `RTL 实际在搜索位 <b>第 ${d.fault_bit}</b> 读到正反双 1 并停搜。` +
      `已交出的 ${d.found} 个 ID 保持有效，读到一半的 ID 未上报。`;
  } else if (d.status === "fault") {
    echo.classList.remove("hidden");
    echo.textContent = `RTL 在第 ${d.fault_bit} 位读到正反双 1，已停搜。`;
  } else {
    echo.classList.add("hidden");
  }

  // ID table
  const tb = $("idTableBody");
  tb.innerHTML = "";
  if (d.ids.length === 0) {
    const tr = document.createElement("tr");
    tr.innerHTML = `<td colspan="5" class="muted" style="text-align:center;padding:18px">本次没有报告任何 ID${d.status === "empty" ? "（空总线）" : d.status === "fault" ? "（故障发生在首个完整 ID 组装之前）" : ""}</td>`;
    tb.appendChild(tr);
  }
  for (const r of d.ids) {
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td><span class="tag seq">${r.seq}</span></td>
      <td><span class="id-cell">${esc(r.id)}</span>
        <button class="copy-btn" data-id="${r.id}" title="复制 ROM 号">复制</button></td>
      <td class="mono">${esc(r.crc_calc)}</td>
      <td>${r.crc_bad
          ? '<span class="tag bad">坏号 · CRC 不符</span>'
          : '<span class="tag ok">CRC8 正确</span>'}</td>
      <td><a class="btn small" href="https://www.maximintegrated.com/en/design/technical-documents/app-notes/1/187.html" target="_blank" rel="noopener">AN187</a></td>`;
    tb.appendChild(tr);
  }
  tb.querySelectorAll(".copy-btn").forEach((b) => {
    b.addEventListener("click", () => {
      navigator.clipboard?.writeText(b.dataset.id);
      b.textContent = "已复制";
      setTimeout(() => (b.textContent = "复制"), 1200);
    });
  });

  $("orderHint").textContent =
    "报告次序即 valid/ready 交出次序：搜索从 ROM 最低位（字节0 bit0）开始逐位比较，分歧处先走 0 分支；上位机延迟取号时 DUT 在握手前保持 ID。";

  // log
  let log = d.stdout || "";
  if (d.stderr && d.stderr.trim()) log += "\n---- stderr ----\n" + d.stderr;
  $("simLog").textContent = log || "(no output)";

  // VCD link
  const vcd = $("vcdLink");
  if (d.vcd && d.run_id) {
    vcd.classList.remove("hidden");
    vcd.href = `/api/artifact/${d.run_id}/ow_sim.vcd`;
  } else {
    vcd.classList.add("hidden");
    vcd.href = "#";
  }

  $("resultCard").scrollIntoView({ behavior: "smooth", block: "start" });
}

async function runSimulation() {
  const errBox = $("runError");
  errBox.classList.add("hidden");
  const ids = currentIds();
  const n = parseInt($("numDev").value, 10);
  if (ids.length !== n) {
    errBox.textContent = `探头数量为 ${n}，但只渲染了 ${ids.length} 行。`;
    errBox.classList.remove("hidden");
    return;
  }
  for (let i = 0; i < ids.length; i++) {
    if (!/^[0-9A-Fa-f]{16}$/.test(ids[i])) {
      errBox.textContent = `探头 ${i} 的 ROM 号不是 16 位十六进制（当前：${ids[i] || "空"}）。`;
      errBox.classList.remove("hidden");
      return;
    }
  }
  const cfg = {
    ids,
    fetch_delay: Math.max(0, parseInt($("fetchDelay").value || "0", 10)),
    vcd: $("wantVcd").checked,
    fault: $("faultEnable").checked ? {
      enabled: true,
      dev: parseInt($("faultDev").value || "0", 10),
      round: parseInt($("faultRound").value || "1", 10),
      bit: parseInt($("faultBit").value || "1", 10),
    } : null,
  };

  const btn = $("runBtn");
  btn.disabled = true;
  btn.textContent = "⏳ 正在编译并运行 RTL 仿真…";
  $("runState").textContent = "调用 Icarus Verilog（iverilog + vvp）…";
  const t0 = performance.now();
  try {
    const d = await fetchJSON("/api/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(cfg),
    });
    if (!d.ok) {
      errBox.textContent = d.error || "仿真未成功完成";
      errBox.classList.remove("hidden");
      $("runState").textContent = "失败";
    } else {
      renderResult(d, cfg);
      $("runState").textContent =
        `完成：${d.status}，${d.ticks} 拍，用时 ${((performance.now() - t0) / 1000).toFixed(1)}s（含编译）`;
    }
  } catch (e) {
    errBox.textContent = "请求失败: " + e.message;
    errBox.classList.remove("hidden");
    $("runState").textContent = "请求失败";
  } finally {
    btn.disabled = false;
    btn.textContent = "▶ 运行实际 RTL 仿真";
  }
}

/* ---------- wiring ---------- */
document.addEventListener("DOMContentLoaded", () => {
  $("numDev").addEventListener("change", () => {
    renderProbeRows(currentIds().slice(0, parseInt($("numDev").value, 10)));
  });
  $("faultEnable").addEventListener("change", (e) => {
    $("faultBox").classList.toggle("hidden", !e.target.checked);
  });
  $("loadPresetBtn").addEventListener("click", () => {
    const key = $("presetSelect").value;
    if (PRESETS[key]) fillForm(PRESETS[key]);
  });
  $("presetSelect").addEventListener("change", () => {
    const key = $("presetSelect").value;
    if (PRESETS[key]) fillForm(PRESETS[key]);
  });
  $("runBtn").addEventListener("click", runSimulation);
  $("synthRefresh").addEventListener("click", () => loadSynth(true));

  loadHealth();
  loadPresets();
  loadSynth(false);
});
