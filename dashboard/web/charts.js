/* 轻量纯 SVG 图表引擎（零外部依赖，离线秒开，支持 hover 提示） */
window.WBCharts = (function () {
  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function renderLineChart(container, opts) {
    const data = opts.data || [];
    if (!data.length) {
      container.innerHTML = '<div class="empty-state">暂无趋势数据</div>';
      return;
    }
    const W = opts.width || 620;
    const H = opts.height || 220;
    const pad = { top: 18, right: 18, bottom: 28, left: 46 };
    const cw = W - pad.left - pad.right;
    const ch = H - pad.top - pad.bottom;

    const vals = data.map((d) => (typeof d.value === "number" ? d.value : null));
    const valid = vals.filter((v) => v !== null);
    if (!valid.length) {
      container.innerHTML = '<div class="empty-state">该指标暂无有效采样点</div>';
      return;
    }

    let minV = Math.min(...valid);
    let maxV = Math.max(...valid);
    if (opts.zeroBase) minV = Math.min(0, minV);
    if (opts.target != null) {
      minV = Math.min(minV, opts.target);
      maxV = Math.max(maxV, opts.target);
    }
    const span = maxV - minV || 1;
    minV = minV - span * 0.08;
    maxV = maxV + span * 0.12;
    if (opts.zeroBase && minV < 0 && Math.min(...valid) >= 0) minV = 0;

    const xOf = (i) =>
      pad.left + (data.length === 1 ? cw / 2 : (i / (data.length - 1)) * cw);
    const yOf = (v) => pad.top + ch - ((v - minV) / (maxV - minV || 1)) * ch;

    const color = opts.color || "#e11d48";
    const gradId = "g_" + Math.random().toString(36).slice(2, 8);

    // 4 根水平参考线
    let gridHtml = "";
    for (let i = 0; i <= 3; i++) {
      const ratio = i / 3;
      const v = minV + (maxV - minV) * (1 - ratio);
      const y = pad.top + ch * ratio;
      const label = Math.abs(v) >= 1000 ? (v / 1000).toFixed(1) + "k" : Math.round(v);
      gridHtml += `<line x1="${pad.left}" y1="${y.toFixed(1)}" x2="${W - pad.right}" y2="${y.toFixed(1)}" stroke="#e5e7ef" stroke-dasharray="3,3" />`;
      gridHtml += `<text x="${pad.left - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" font-size="11" fill="#64748b" font-family="ui-monospace,monospace">${label}</text>`;
    }

    // 目标参考线
    let targetHtml = "";
    if (opts.target != null && opts.target >= minV && opts.target <= maxV) {
      const ty = yOf(opts.target);
      targetHtml = `
        <line x1="${pad.left}" y1="${ty.toFixed(1)}" x2="${W - pad.right}" y2="${ty.toFixed(1)}" stroke="#059669" stroke-width="1.3" stroke-dasharray="5,4" />
        <text x="${W - pad.right}" y="${(ty - 5).toFixed(1)}" text-anchor="end" font-size="10.5" font-weight="600" fill="#059669">${esc(opts.targetLabel || ("目标 " + opts.target))}</text>
      `;
    }

    // 路径与面积
    const pts = [];
    data.forEach((d, i) => {
      if (typeof d.value === "number") {
        pts.push({ i, x: xOf(i), y: yOf(d.value), d });
      }
    });

    const lineD = pts.map((p, idx) => `${idx === 0 ? "M" : "L"}${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ");
    const areaD = pts.length > 1
      ? `${lineD} L${pts[pts.length - 1].x.toFixed(1)},${(pad.top + ch).toFixed(1)} L${pts[0].x.toFixed(1)},${(pad.top + ch).toFixed(1)} Z`
      : "";

    // X 轴标签（稀疏展示，不挤占）
    const step = Math.max(1, Math.ceil(data.length / 7));
    let xLabels = "";
    data.forEach((d, i) => {
      if (i === 0 || i === data.length - 1 || i % step === 0) {
        xLabels += `<text x="${xOf(i).toFixed(1)}" y="${H - 8}" text-anchor="middle" font-size="10.5" fill="#64748b" font-family="ui-monospace,monospace">${esc(d.label)}</text>`;
      }
    });

    // 数据点与交互热区
    let dotsHtml = "";
    pts.forEach((p, idx) => {
      const isLast = idx === pts.length - 1;
      dotsHtml += `<circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="${isLast ? 4.5 : 3}" fill="${isLast ? color : "#fff"}" stroke="${color}" stroke-width="2" />`;
      dotsHtml += `<circle class="wb-hit" data-idx="${p.i}" cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="14" fill="transparent" style="cursor:pointer" />`;
    });

    container.innerHTML = `
      <div class="chart-box">
        <svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block">
          <defs>
            <linearGradient id="${gradId}" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stop-color="${color}" stop-opacity="0.22" />
              <stop offset="100%" stop-color="${color}" stop-opacity="0.01" />
            </linearGradient>
          </defs>
          ${gridHtml}
          ${targetHtml}
          ${areaD ? `<path d="${areaD}" fill="url(#${gradId})" />` : ""}
          <path d="${lineD}" fill="none" stroke="${color}" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" />
          ${xLabels}
          ${dotsHtml}
        </svg>
        <div class="chart-tooltip"></div>
      </div>
    `;

    const tip = container.querySelector(".chart-tooltip");
    const box = container.querySelector(".chart-box");
    container.querySelectorAll(".wb-hit").forEach((el) => {
      el.addEventListener("mouseenter", (ev) => {
        const d = data[Number(el.getAttribute("data-idx"))];
        tip.innerHTML = opts.formatTip ? opts.formatTip(d) : `<strong>${esc(d.label)}</strong><br/>${esc(d.value)}`;
        tip.style.display = "block";
        const br = box.getBoundingClientRect();
        const left = Math.min(br.width - tip.offsetWidth - 8, Math.max(8, ev.clientX - br.left + 10));
        const top = Math.max(6, ev.clientY - br.top - tip.offsetHeight - 10);
        tip.style.left = left + "px";
        tip.style.top = top + "px";
      });
      el.addEventListener("mouseleave", () => {
        tip.style.display = "none";
      });
    });
  }

  function renderStackedBarChart(container, opts) {
    const data = opts.data || [];
    if (!data.length) {
      container.innerHTML = '<div class="empty-state">暂无柱图数据</div>';
      return;
    }
    const W = opts.width || 540;
    const H = opts.height || 210;
    const pad = { top: 20, right: 16, bottom: 30, left: 38 };
    const cw = W - pad.left - pad.right;
    const ch = H - pad.top - pad.bottom;

    const maxV = Math.max(opts.minMax || 15, ...data.map((d) => (d.a || 0) + (d.b || 0)));
    const yOf = (v) => pad.top + ch - (v / maxV) * ch;
    const colW = cw / data.length;
    const barW = Math.min(36, colW * 0.56);

    let grid = "";
    for (let i = 0; i <= 3; i++) {
      const v = Math.round((maxV * (3 - i)) / 3);
      const y = pad.top + (ch * i) / 3;
      grid += `<line x1="${pad.left}" y1="${y.toFixed(1)}" x2="${W - pad.right}" y2="${y.toFixed(1)}" stroke="#e5e7ef" stroke-dasharray="3,3" />`;
      grid += `<text x="${pad.left - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" font-size="11" fill="#64748b" font-family="ui-monospace,monospace">${v}</text>`;
    }

    let bars = "";
    data.forEach((d, i) => {
      const cx = pad.left + colW * i + colW / 2;
      const x = cx - barW / 2;
      const a = d.a || 0;
      const b = d.b || 0;
      const tot = a + b;
      const ha = (a / maxV) * ch;
      const hb = (b / maxV) * ch;
      const ya = pad.top + ch - ha;
      const yb = ya - hb;

      if (a > 0) {
        bars += `<rect x="${x.toFixed(1)}" y="${ya.toFixed(1)}" width="${barW.toFixed(1)}" height="${ha.toFixed(1)}" rx="3" fill="${opts.colorA || "#2563eb"}" />`;
      }
      if (b > 0) {
        bars += `<rect x="${x.toFixed(1)}" y="${yb.toFixed(1)}" width="${barW.toFixed(1)}" height="${hb.toFixed(1)}" rx="3" fill="${opts.colorB || "#e11d48"}" />`;
      }
      if (tot > 0) {
        bars += `<text x="${cx.toFixed(1)}" y="${(yb - 5).toFixed(1)}" text-anchor="middle" font-size="11" font-weight="700" fill="#1e293b">${tot}</text>`;
      }
      bars += `<text x="${cx.toFixed(1)}" y="${H - 8}" text-anchor="middle" font-size="11" fill="#64748b" font-family="ui-monospace,monospace">${esc(d.label)}</text>`;
      bars += `<rect class="wb-bar-hit" data-idx="${i}" x="${(cx - colW / 2).toFixed(1)}" y="${pad.top}" width="${colW.toFixed(1)}" height="${ch}" fill="transparent" style="cursor:pointer" />`;
    });

    container.innerHTML = `
      <div class="chart-box">
        <svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block">
          ${grid}
          ${bars}
        </svg>
        <div class="chart-tooltip"></div>
      </div>
    `;

    const tip = container.querySelector(".chart-tooltip");
    const box = container.querySelector(".chart-box");
    container.querySelectorAll(".wb-bar-hit").forEach((el) => {
      el.addEventListener("mouseenter", (ev) => {
        const d = data[Number(el.getAttribute("data-idx"))];
        tip.innerHTML = opts.formatTip ? opts.formatTip(d) : `<strong>${esc(d.label)}</strong><br/>${d.a} + ${d.b}`;
        tip.style.display = "block";
        const br = box.getBoundingClientRect();
        const left = Math.min(br.width - tip.offsetWidth - 8, Math.max(8, ev.clientX - br.left + 10));
        const top = Math.max(6, ev.clientY - br.top - tip.offsetHeight - 10);
        tip.style.left = left + "px";
        tip.style.top = top + "px";
      });
      el.addEventListener("mouseleave", () => {
        tip.style.display = "none";
      });
    });
  }

  return { renderLineChart, renderStackedBarChart };
})();
