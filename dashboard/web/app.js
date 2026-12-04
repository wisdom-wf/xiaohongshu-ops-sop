/* 小红书涨粉运营工作台 v3 · 涨粉漏斗 × 三大转粉目标池 × 原子指令控制台 */
(function () {
  "use strict";

  const TAB_META = {
    overview: { title: "涨粉驾驶舱", key: "1" },
    timeline: { title: "每日时间线", key: "2" },
    pools: { title: "转粉目标池", key: "3" },
    atomic: { title: "原子指令台", key: "4" },
    studio: { title: "内容生成", key: "5" },
    schedule: { title: "发布排期", key: "6" },
    analytics: { title: "数据分析", key: "7" },
    content: { title: "内容库", key: "8" },
    system: { title: "执行与系统", key: "9" },
  };

  const STATE = {
    data: null,
    tab: "overview",
    // 时间线状态
    timelineDate: null,      // null 表示跟今日一致
    timelineCache: null,     // 切换历史日时缓存 /api/timeline 结果
    timelineFilter: "all",   // all | scheduled | manual | signal | no_skip
    timelineShowEarly: false, // 是否展开 00:00–06:30 深夜段
    // 转粉目标池状态
    poolTab: "liker", // liker | commenter | outreach
    poolFilter: "actionable", // actionable | all | pending | replied | contacted | followed | converted | ignored
    poolSearch: "",
    showAddLead: false,
    // 原子指令台状态
    atomicPoolFilter: "all", // all | growth | liker | commenter | outreach | publish | studio
    execFilter: "all", // all | running | done | failed
    // 内容生成板块（Content Studio）状态
    studioView: "topics",       // topics | brainstorm | peers | comments
    studioSearch: "",
    studioKind: "all",          // all | image | video
    studioPillar: "all",        // all | <pillar>
    studioStage: "active",      // active | all | idea | approved | producing | ready | scheduled | published | archived
    studioQc: "all",            // all | pass | warn_fail | none
    studioSched: "all",         // all | scheduled | unscheduled
    peerFilter: "all",          // all | viral | same_topic | queue
    peerSearch: "",
    bsMode: "comments",         // comments | viral | pillar | custom
    bsKind: "图文+视频混合",
    bsPillar: "",
    // 其他工作区状态
    overviewMetric: "fans",
    analyticsMetric: "fans",
    scheduleView: "calendar",
    scheduleFilter: "upcoming",
    scheduleMonth: null,
    selectedDate: null,
    contentSearch: "",
    contentTier: "all",
    contentSortKey: "views",
    contentSortAsc: false,
    runsFilter: "all",
    reviewIdx: 0,
    activeDrawer: null, // 'pkg' | 'inbox' | null
    pollTimer: null,
    pollIntervalMs: 30000,
  };

  /* ===== Utilities ===== */
  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function fmtNum(v) {
    if (v == null || Number.isNaN(Number(v))) return "—";
    return Number(v).toLocaleString("zh-CN");
  }

  function fmtPct(v, digits = 1) {
    if (v == null || Number.isNaN(Number(v))) return "—";
    return (Number(v) * 100).toFixed(digits) + "%";
  }

  function fmtAge(hours) {
    if (hours == null) return "—";
    if (hours < 1) return Math.round(hours * 60) + " 分钟前";
    if (hours < 48) return hours.toFixed(1) + " 小时前";
    return (hours / 24).toFixed(1) + " 天前";
  }

  function toast(msg, kind = "") {
    const wrap = document.getElementById("toastWrap");
    const el = document.createElement("div");
    el.className = "toast " + kind;
    el.textContent = msg;
    wrap.appendChild(el);
    setTimeout(() => el.remove(), 3600);
  }

  function copyText(text, label = "内容") {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(
        () => toast(`已复制${label}`, "ok"),
        () => toast("复制失败，请手动选中", "err")
      );
    } else {
      toast("当前环境不支持剪贴板", "err");
    }
  }

  function statusTag(status) {
    const map = {
      scheduled: ["已挂定时", "info"],
      published: ["已发布", "ok"],
      published_unverified: ["已过点待核", "ok"],
      ready: ["质检待上线", "ok"],
      to_produce: ["待生产", "warn"],
      planned: ["已排期", "purple"],
      queued: ["执行中", "brand"],
      skip: ["已跳过", ""],
      cancelled: ["已取消", ""],
    };
    const [label, cls] = map[status] || [status || "未知", ""];
    return `<span class="tag ${cls}">${esc(label)}</span>`;
  }

  function poolStageTag(pool, stage, overdue) {
    if (pool === "commenter" && stage === "pending") {
      return `<span class="tag danger">${overdue ? "超时未回" : "待回复提问"}</span>`;
    }
    const map = {
      pending: pool === "outreach" ? ["24h待回扫", "warn"] : ["待回访", "warn"],
      replied: ["已回复待转粉", "info"],
      contacted: ["已回访触达", "purple"],
      followed: ["已回扫关注", "info"],
      converted: ["已转粉 ✓", "ok"],
      ignored: ["已忽略", ""],
    };
    const [label, cls] = map[stage] || [stage || "—", ""];
    return `<span class="tag ${cls}">${esc(label)}</span>`;
  }

  function renderMarkdown(md) {
    if (!md) return '<div class="empty-state">无内容</div>';
    const lines = md.replace(/\r\n/g, "\n").split("\n");
    let html = "";
    let inList = false;
    let inTable = false;

    const inline = (s) =>
      esc(s)
        .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
        .replace(/`([^`]+)`/g, '<code style="background:#eef2f7;padding:1px 5px;border-radius:4px;font-family:var(--font-mono);font-size:12px">$1</code>');

    const closeAll = () => {
      if (inList) {
        html += "</ul>";
        inList = false;
      }
      if (inTable) {
        html += "</tbody></table></div>";
        inTable = false;
      }
    };

    for (let i = 0; i < lines.length; i++) {
      const line = lines[i].trim();
      if (!line) {
        closeAll();
        continue;
      }
      if (line.startsWith("|") && line.endsWith("|")) {
        if (inList) {
          html += "</ul>";
          inList = false;
        }
        const cells = line.slice(1, -1).split("|").map((c) => c.trim());
        if (cells.every((c) => /^:?-+:?$/.test(c))) continue;
        if (!inTable) {
          inTable = true;
          html += '<div class="table-wrap"><table><thead><tr>' + cells.map((c) => `<th>${inline(c)}</th>`).join("") + "</tr></thead><tbody>";
        } else {
          html += "<tr>" + cells.map((c) => `<td>${inline(c)}</td>`).join("") + "</tr>";
        }
        continue;
      }
      if (inTable) closeAll();
      if (line.startsWith("### ")) { closeAll(); html += `<h3>${inline(line.slice(4))}</h3>`; }
      else if (line.startsWith("## ")) { closeAll(); html += `<h2>${inline(line.slice(3))}</h2>`; }
      else if (line.startsWith("# ")) { closeAll(); html += `<h1>${inline(line.slice(2))}</h1>`; }
      else if (line.startsWith("> ")) { closeAll(); html += `<blockquote>${inline(line.slice(2))}</blockquote>`; }
      else if (/^[-*]\s+/.test(line) || /^\d+\.\s+/.test(line)) {
        if (!inList) { html += "<ul>"; inList = true; }
        html += `<li>${inline(line.replace(/^([-*]|\d+\.)\s+/, ""))}</li>`;
      } else {
        closeAll();
        html += `<p style="margin:6px 0">${inline(line)}</p>`;
      }
    }
    closeAll();
    return html;
  }

  /* ===== Atomic Dispatch & Pool Stage API ===== */
  async function runAtomicAction(actionId, params = {}, skipConfirm = false) {
    const catalog = (STATE.data && STATE.data.atomic_catalog) || [];
    const spec = catalog.find((x) => x.id === actionId);
    if (!spec) {
      toast("未找到原子动作：" + actionId, "err");
      return;
    }
    if (spec.needs_confirm && !skipConfirm) {
      const targetStr = params.target_name ? `\n目标对象：${params.target_name}` : "";
      const ok = window.confirm(
        `确认下发单条原子写操作？\n\n动作：${spec.name}${targetStr}\n说明：${spec.description}\n\n（确认即视为授权执行该单条合规动作，过程与结果将在监视器实时展示）`
      );
      if (!ok) return;
    }
    try {
      const res = await fetch("/api/atomic/run", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action_id: actionId, params }),
      });
      const j = await res.json();
      if (!j.ok) throw new Error(j.error || "下发失败");
      toast(j.note || "已下发原子指令", "ok");
      schedulePolling(3000);
      await loadWorkbench(true);
      // 本地直跑任务 1.5s 后立即再刷一次让结果秒出
      if (spec.mode === "script") {
        setTimeout(() => loadWorkbench(true), 1600);
      }
    } catch (err) {
      toast("下发失败：" + err.message, "err");
    }
  }

  async function setPoolMemberStage(pool, memberKey, stage, note = "") {
    try {
      const res = await fetch("/api/pools/stage", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pool, member_key: memberKey, stage, note }),
      });
      const j = await res.json();
      if (!j.ok) throw new Error(j.error || "更新失败");
      const lbl = stage === "converted" ? "已标记为转粉 ✓" : stage === "ignored" ? "已忽略" : "状态已更新";
      toast(lbl, "ok");
      await loadWorkbench(true);
    } catch (err) {
      toast(err.message, "err");
    }
  }

  /* ===== Polling & Data Loading ===== */
  function schedulePolling(ms) {
    if (STATE.pollIntervalMs === ms && STATE.pollTimer) return;
    STATE.pollIntervalMs = ms;
    if (STATE.pollTimer) clearInterval(STATE.pollTimer);
    STATE.pollTimer = setInterval(() => loadWorkbench(true), ms);
  }

  async function loadWorkbench(silent = false) {
    try {
      const res = await fetch("/api/workbench", { cache: "no-store" });
      const json = await res.json();
      if (!json.ok) throw new Error(json.error || "服务端返回失败");
      STATE.data = json.data;
      if (!STATE.scheduleMonth && STATE.data.meta.today) {
        STATE.scheduleMonth = STATE.data.meta.today.slice(0, 7);
      }

      // 动态调整轮询：有运行中指令切 3 秒实时刷新，空闲切回 30 秒
      const running = (STATE.data.inbox && STATE.data.inbox.running) || 0;
      schedulePolling(running > 0 ? 3000 : 30000);

      updateChrome();
      renderActiveTab();
      if (STATE.activeDrawer === "inbox") renderInboxDrawer();
      if (!silent) toast("看板数据已更新", "ok");
    } catch (err) {
      document.getElementById("syncDot").className = "pulse-dot err";
      document.getElementById("syncText").textContent = "同步失败";
      if (!silent) toast("刷新失败：" + err.message, "err");
    }
  }

  function updateChrome() {
    const d = STATE.data;
    if (!d) return;

    document.getElementById("sbAccountName").textContent = d.meta.account_name + (d.meta.demo_mode ? " (Demo)" : "");
    document.title = `${d.meta.account_name} · 涨粉运营工作台`;
    const markEl = document.getElementById("sbBrandMark");
    if (markEl) {
      const m = (d.meta.account_name || "XHS").replace(/[^\w\u4e00-\u9fa5]/g, "");
      markEl.textContent = m.slice(0, 2) || "XHS";
    }
    document.getElementById("sbRegion").textContent = d.meta.default_region + "口径";
    document.getElementById("sbSkillVer").textContent = "v" + d.meta.skill_version;
    document.getElementById("sbDateText").textContent = `${d.meta.today} ${d.meta.weekday} · ${d.meta.now_hm}`;

    const ws = d.window_status;
    const pill = document.getElementById("windowPill");
    pill.className = "window-pill " + ws.state;
    const hrs = Math.floor(ws.mins_left / 60);
    const mins = ws.mins_left % 60;
    const leftTxt = hrs > 0 ? `${hrs}h${mins}m` : `${mins}m`;
    document.getElementById("windowPillText").textContent = `${ws.label} · ${leftTxt} 后切${ws.next_label}`;

    // 实时运行中指示灯
    const running = (d.inbox && d.inbox.running) || 0;
    const runPill = document.getElementById("liveRunningPill");
    if (running > 0) {
      runPill.style.display = "inline-flex";
      document.getElementById("liveRunningText").textContent = `${running} 条指令执行中（3s轮询）`;
    } else {
      runPill.style.display = "none";
    }

    document.getElementById("syncDot").className = "pulse-dot";
    document.getElementById("syncText").textContent = `实时数 ${d.account.age_minutes != null ? Math.round(d.account.age_minutes) + "m 前" : "—"}`;

    // 导航角标
    const sp = d.goal_sprint;
    const bOv = document.getElementById("badgeOverview");
    bOv.textContent = `${sp.current_fans}/${sp.target_fans}`;
    bOv.className = "nav-badge " + (sp.on_track ? "" : "warn");

    const tl = d.timeline || {};
    const bTl = document.getElementById("badgeTimeline");
    if (bTl) {
      const fGain = (tl.summary && tl.summary.fans_gain_all_day) || 0;
      const evCnt = (tl.summary && tl.summary.main_count) || 0;
      bTl.textContent = fGain > 0 ? `+${fGain}粉 · ${evCnt}` : `${evCnt} 条`;
      bTl.className = "nav-badge " + (fGain > 0 ? "" : "");
    }

    const gp = d.growth_pools || {};
    const urgentPools = (gp.summary && gp.summary.urgent_actions) || 0;
    const bPools = document.getElementById("badgePools");
    bPools.textContent = `${urgentPools} 待推`;
    bPools.className = "nav-badge " + (gp.pools && gp.pools.commenter.counts.pending > 0 ? "danger" : urgentPools > 0 ? "warn" : "");

    const bAtom = document.getElementById("badgeAtomic");
    bAtom.textContent = running > 0 ? `${running} 运行` : `${(d.atomic_catalog || []).length} 动作`;
    bAtom.className = "nav-badge " + (running > 0 ? "warn" : "");

    const cs = d.content_studio || {};
    const bStu = document.getElementById("badgeStudio");
    if (bStu && cs.summary) {
      const prod = cs.summary.producing || 0;
      const pend = (cs.summary.approved || 0) + (cs.summary.idea || 0);
      bStu.textContent = prod > 0 ? `${prod} 制作中` : `${pend} 待产`;
      bStu.className = "nav-badge " + (prod > 0 ? "warn" : "");
    }

    const bSch = document.getElementById("badgeSchedule");
    const cfl = d.schedule.counts.conflicts;
    bSch.textContent = cfl ? `${cfl} 冲突` : `${d.schedule.counts.scheduled} 定时`;
    bSch.className = "nav-badge " + (cfl ? "danger" : "");

    document.getElementById("badgeContent").textContent = `${d.content_library.count}`;

    const staleCnt = d.freshness.filter((f) => f.status === "stale").length;
    const bSys = document.getElementById("badgeSystem");
    bSys.textContent = staleCnt ? `${staleCnt} 陈旧` : `${d.runs.today_count} 回执`;
    bSys.className = "nav-badge " + (staleCnt ? "warn" : "");

    document.getElementById("inboxCountPill").textContent = d.inbox.open > 0 ? `(${d.inbox.open})` : "";
    document.getElementById("pageTitle").textContent = TAB_META[STATE.tab].title;
  }

  function renderWindowBar(ws) {
    const pctPos = Math.min(100, Math.max(0, (ws.minute_of_day / 1440) * 100));
    const segs = ws.segments
      .map((s) => `<div class="window-seg ${s.state}" style="width:${((s.end - s.start) / 1440) * 100}%" title="${esc(s.label)}"></div>`)
      .join("");
    const ticks = (ws.ticks && ws.ticks.length ? ws.ticks : ["00:00", "02:00", "06:30", "18:00", "24:00"])
      .map((t) => `<span>${esc(t)}</span>`)
      .join("");
    return `
      <div class="window-bar-wrap">
        <div class="window-bar">${segs}</div>
        <div class="window-needle" style="left:${pctPos.toFixed(2)}%" title="当前 ${esc(ws.now_hm)}"></div>
        <div class="window-ticks">${ticks}</div>
      </div>
    `;
  }

  function renderExecMonitorList(items, limit = 8) {
    if (!items || !items.length) {
      return '<div class="empty-state" style="padding:18px">暂无指令执行记录，点击任意原子动作立即运行</div>';
    }
    return items
      .slice(0, limit)
      .map((it) => {
        const st = it.status || (it.done ? "done" : "pending");
        const stCls = st === "done" || st === "completed" ? "ok" : st === "failed" ? "danger" : st === "running" ? "info" : "warn";
        const stTxt = st === "done" || st === "completed" ? "已完成" : st === "failed" ? "失败" : st === "running" ? "执行中…" : "排队中…";
        const title = it.display_title || (it.text || "").split("\n")[0].slice(0, 56);
        const modeTag = it.action_mode === "script" ? '<span class="tag ok">⚡ 本地直跑</span>' : it.action_mode === "agent" ? '<span class="tag purple">🤖 AI代理</span>' : "";
        const steps = (it.steps || []).slice(-5);
        return `
          <div class="exec-monitor-item ${st}">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
              <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
                ${st === "running" || st === "pending" ? '<span class="live-dot"></span>' : ""}
                <span class="tag ${stCls}">${stTxt}</span>
                ${modeTag}
                <span class="tag">${esc(it.tag || "指令")}</span>
                <strong style="font-size:13px">${esc(title)}</strong>
              </div>
              <div style="display:flex;align-items:center;gap:6px">
                <span class="card-sub num">${esc((it.at || "").slice(5, 19).replace("T", " "))}</span>
                ${it.action_id ? `<button class="btn btn-sm btn-ghost" data-rerun-action="${esc(it.action_id)}" data-rerun-target="${esc(it.target_name || "")}" data-rerun-uid="${esc(it.target_uid || "")}" title="再跑一次">↻</button>` : ""}
                ${it.result ? `<button class="btn btn-sm btn-ghost" data-copy-res="${esc(it.id)}" title="复制结果">复制</button>` : ""}
              </div>
            </div>
            ${
              steps.length
                ? `<div class="inbox-steps">${steps
                    .map(
                      (s) => `<div><span class="num card-sub">${esc((s.at || "").slice(11, 19))}</span> <span style="color:${s.kind === "err" ? "var(--danger)" : s.kind === "ok" ? "var(--ok)" : "var(--text-2)"}">${esc(s.text)}</span></div>`
                    )
                    .join("")}</div>`
                : ""
            }
            ${
              it.result
                ? `<div class="result-box ${st === "failed" ? "err" : "ok"}">${esc(it.result)}</div>`
                : st === "running" || st === "pending"
                ? '<div class="card-sub">正在执行中，页面每 3 秒自动刷新进度与结果…</div>'
                : ""
            }
          </div>
        `;
      })
      .join("");
  }

  function bindMonitorButtons(container) {
    container.querySelectorAll("[data-rerun-action]").forEach((btn) =>
      btn.addEventListener("click", () => {
        runAtomicAction(btn.getAttribute("data-rerun-action"), {
          target_name: btn.getAttribute("data-rerun-target") || "",
          target_uid: btn.getAttribute("data-rerun-uid") || "",
        });
      })
    );
    container.querySelectorAll("[data-copy-res]").forEach((btn) =>
      btn.addEventListener("click", () => {
        const id = btn.getAttribute("data-copy-res");
        const it = (STATE.data.inbox.items || []).find((x) => x.id === id);
        if (it && it.result) copyText(it.result, "执行结果");
      })
    );
  }

  /* ===== TAB 1: 涨粉驾驶舱 ===== */
  function renderOverview(root) {
    const d = STATE.data;
    const acc = d.account;
    const sp = d.goal_sprint;
    const gp = d.growth_pools;
    const ns = gp.north_star;
    const sd = ns.seven_day;
    const at = ns.all_time;
    const lp = gp.pools.liker;
    const cp = gp.pools.commenter;
    const op = gp.pools.outreach;
    const todaySlots = d.schedule.today_slots || [];

    const todaySlotsHtml = todaySlots.length
      ? todaySlots
          .map((s) => {
            const thumb = s.package && (s.package.preview_270_url || s.package.cover_url);
            const thumbEl = thumb
              ? `<img class="slot-thumb" src="${thumb}" alt="封面" />`
              : `<div class="slot-thumb-placeholder">${s.kind === "video" ? "▶" : "▤"}</div>`;
            return `
              <div class="slot-mini" data-open-pkg="${esc(s.slug || "")}">
                ${thumbEl}
                <div style="min-width:0;flex:1">
                  <div style="display:flex;align-items:center;gap:6px;margin-bottom:3px">
                    <span class="tag ${s.kind === "video" ? "purple" : "brand"}">${s.kind === "video" ? "视频" : "图文"} ${esc(s.time)}</span>
                    ${statusTag(s.status)}
                    <span class="card-sub">${esc(s.pillar)}</span>
                  </div>
                  <div style="font-weight:600;font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(s.title)}</div>
                </div>
              </div>
            `;
          })
          .join("")
      : '<div class="empty-state" style="padding:12px">今日暂无排期</div>';

    root.innerHTML = `
      <!-- 1. 涨粉北极星拆解总览 -->
      <section class="card">
        <div class="card-head">
          <div>
            <h2 class="card-title">🎯 涨粉北极星拆解漏斗 <span class="tag brand">总粉丝 ${fmtNum(sp.current_fans)} / 目标 ${sp.target_fans}（差 ${sp.gap_fans}）</span></h2>
            <div class="card-sub">近 7 日（${esc(ns.period)}，发 ${acc.publish_note_num ?? "—"} 篇）实时内容转化链 · 全量 129 篇累计 ${fmtNum(at.views)} 浏览 / ${fmtNum(at.like_plus_collect)} 赞藏 / ${fmtNum(at.comments)} 评</div>
          </div>
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
            <span class="tag ${sp.on_track ? "ok" : "warn"}">近7日日均 +${sp.actual_per_day_7d ?? "—"}（需 +${sp.need_per_day}/日）</span>
            <button class="btn btn-sm" data-run-atomic="fetch_account_live">⚡ 采实时数</button>
          </div>
        </div>

        <div class="funnel-flow">
          <div class="funnel-step">
            <div class="funnel-step-k">① 发内容 → 曝光</div>
            <div class="funnel-step-v num">${fmtNum(sd.exposure)}</div>
            <div class="funnel-step-sub">CTR <strong>${fmtPct(acc.period_cover_ctr, 1)}</strong> · 完播 ${fmtPct(acc.period_completion_rate, 1)}</div>
          </div>
          <div class="funnel-step">
            <div class="funnel-step-k">② 有效浏览</div>
            <div class="funnel-step-v num">${fmtNum(sd.views)}</div>
            <div class="funnel-step-sub">日均 ${fmtNum(acc.derived.daily_views_7d)} · 均播 ${acc.avg_watch_s ?? "—"}s</div>
          </div>
          <div class="funnel-step pool-node" style="cursor:pointer" data-goto-pool="liker">
            <div class="funnel-step-k">③ 点赞 + 收藏（高意向池）</div>
            <div class="funnel-step-v num" style="color:var(--brand)">${fmtNum(sd.like_plus_collect)}</div>
            <div class="funnel-step-sub">赞 <strong>${fmtNum(sd.likes)}</strong> + 藏 <strong>${fmtNum(sd.collects)}</strong> · 互动率 ${sd.interact_rate_pct ?? "—"}%</div>
          </div>
          <div class="funnel-step pool-node" style="cursor:pointer" data-goto-pool="commenter">
            <div class="funnel-step-k">④ 留言区互动（全员转粉）</div>
            <div class="funnel-step-v num" style="color:var(--info)">${fmtNum(sd.comments)}</div>
            <div class="funnel-step-sub">全量 ${fmtNum(at.comments)} 评 · 归并 <strong>${cp.tracked_total}</strong> 人</div>
          </div>
          <div class="funnel-step">
            <div class="funnel-step-k">⑤ 主页访客（承接枢纽）</div>
            <div class="funnel-step-v num">${fmtNum(sd.profile_visits)}</div>
            <div class="funnel-step-sub" style="color:${(acc.visits_drawdown_pct || 0) <= -30 ? "var(--danger)" : "var(--text-2)"}">
              访客转粉率 <strong>${sd.follow_from_visits_pct ?? "—"}%</strong>${acc.visits_drawdown_pct != null ? ` · 较峰 ${acc.visits_drawdown_pct}%` : ""}
            </div>
          </div>
          <div class="funnel-step highlight">
            <div class="funnel-step-k">⑥ 净涨粉（北极星结果）</div>
            <div class="funnel-step-v num" style="color:var(--brand)">+${fmtNum(sd.net_follows)}</div>
            <div class="funnel-step-sub">新增 ${sd.new_follows} / 取关 ${sd.lost_follows} · 赞藏转粉 ${sd.follow_from_like_fav_pct ?? "—"}%</div>
          </div>
        </div>

        <div style="margin-top:12px">
          <div style="display:flex;justify-content:space-between;font-size:12px;margin-bottom:4px">
            <span>12-08 冲刺 500 粉进度（今日已 +${acc.today_fans_delta}，剩 ${sp.days_left} 天，预计 ${sp.eta_days ?? "—"} 天达标）</span>
            <strong class="num">${sp.current_fans} / ${sp.target_fans} (${sp.progress_pct}%)</strong>
          </div>
          <div class="progress-track"><div class="progress-fill ${sp.on_track ? "ok" : ""}" style="width:${Math.min(100, sp.progress_pct)}%"></div></div>
        </div>
      </section>

      <!-- 2. 三大转粉目标池总览（核心阵地） -->
      <section class="grid-3">
        <!-- 池 ①：点赞 + 收藏未关注池 -->
        <div class="pool-card liker">
          <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:8px">
            <div>
              <div style="font-weight:800;font-size:14.5px">① 点赞+收藏未关注池</div>
              <div class="card-sub">最可能转粉的高意向人群（近7日 ${sd.like_plus_collect} 次赞藏信号）</div>
            </div>
            <span class="tag brand">在池 ${lp.tracked_total} 人</span>
          </div>
          <div class="pool-metrics">
            <div><div class="pool-metric-num num" style="color:var(--warn)">${lp.counts.pending}</div><div class="pool-metric-lbl">待回访</div></div>
            <div><div class="pool-metric-num num" style="color:var(--brand)">${lp.counts.high_intent_pending}</div><div class="pool-metric-lbl">赞+藏双高</div></div>
            <div><div class="pool-metric-num num" style="color:var(--info)">${lp.counts.contacted + lp.counts.followed}</div><div class="pool-metric-lbl">已触达</div></div>
            <div><div class="pool-metric-num num" style="color:var(--ok)">${lp.counts.converted}</div><div class="pool-metric-lbl">已转粉</div></div>
          </div>
          <div>
            <div style="display:flex;justify-content:space-between;font-size:11.5px;margin-bottom:4px">
              <span>池内触达推进进度</span><strong class="num">${lp.touch_rate_pct}%（确认转粉 ${lp.convert_rate_pct}%）</strong>
            </div>
            <div class="progress-track" style="height:6px"><div class="progress-fill" style="width:${lp.touch_rate_pct}%"></div></div>
          </div>
          <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:auto">
            <button class="btn btn-sm btn-primary" data-goto-pool="liker">进池逐人推进 →</button>
            <button class="btn btn-sm" data-run-atomic="scan_likers_pool">🔍 扫赞藏新线索</button>
          </div>
        </div>

        <!-- 池 ②：留言区人员转粉池 -->
        <div class="pool-card commenter">
          <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:8px">
            <div>
              <div style="font-weight:800;font-size:14.5px">② 留言区人员转粉池</div>
              <div class="card-sub">目标：全部留言者高实操回复 → 主页回访 → 转为粉丝</div>
            </div>
            <span class="tag info">在池 ${cp.tracked_total} 人</span>
          </div>
          <div class="pool-metrics">
            <div><div class="pool-metric-num num" style="color:${cp.counts.pending > 0 ? "var(--danger)" : "var(--ok)"}">${cp.counts.pending}</div><div class="pool-metric-lbl">待回复红灯</div></div>
            <div><div class="pool-metric-num num" style="color:var(--info)">${cp.counts.replied}</div><div class="pool-metric-lbl">已回待回访</div></div>
            <div><div class="pool-metric-num num" style="color:var(--purple)">${cp.counts.contacted}</div><div class="pool-metric-lbl">已主页回访</div></div>
            <div><div class="pool-metric-num num" style="color:var(--ok)">${cp.counts.converted}</div><div class="pool-metric-lbl">已转粉</div></div>
          </div>
          <div>
            <div style="display:flex;justify-content:space-between;font-size:11.5px;margin-bottom:4px">
              <span>回复率 <strong>${cp.reply_coverage_pct}%</strong> · 深度回访/转粉进度</span><strong class="num">${cp.deep_touch_pct}%</strong>
            </div>
            <div class="progress-track" style="height:6px"><div class="progress-fill info" style="width:${Math.max(4, cp.deep_touch_pct)}%"></div></div>
          </div>
          <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:auto">
            <button class="btn btn-sm btn-primary" data-goto-pool="commenter">进池逐人转粉 →</button>
            <button class="btn btn-sm" data-run-atomic="scan_reply_gaps">🔍 扫未回提问</button>
          </div>
        </div>

        <!-- 池 ③：双池外联接触目标池 -->
        <div class="pool-card outreach">
          <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:8px">
            <div>
              <div style="font-weight:800;font-size:14.5px">③ 双池外联接触目标池</div>
              <div class="card-sub">同主题 ${op.unique_same_topic} + 爆款 ${op.unique_viral}（近7日接触 ${op.unique_7d} 人）</div>
            </div>
            <span class="tag purple">累计 ${op.tracked_total} 人</span>
          </div>
          <div class="pool-metrics">
            <div><div class="pool-metric-num num" style="color:var(--warn)">${op.counts.pending}</div><div class="pool-metric-lbl">24h待回扫</div></div>
            <div><div class="pool-metric-num num" style="color:${op.queue_viral < 5 ? "var(--danger)" : "var(--text)"}">${op.queue_viral}</div><div class="pool-metric-lbl">爆款队列</div></div>
            <div><div class="pool-metric-num num" style="color:var(--info)">${op.counts.followed}</div><div class="pool-metric-lbl">已回扫关注</div></div>
            <div><div class="pool-metric-num num" style="color:var(--ok)">${op.counts.converted}</div><div class="pool-metric-lbl">已转粉</div></div>
          </div>
          <div>
            <div style="display:flex;justify-content:space-between;font-size:11.5px;margin-bottom:4px">
              <span>已回扫关注率 <strong>${op.follow_rate_pct}%</strong> · 爆款占比</span><strong class="num">${op.viral_unique_pct}%</strong>
            </div>
            <div class="progress-track" style="height:6px"><div class="progress-fill warn" style="width:${Math.min(100, op.follow_rate_pct)}%"></div></div>
          </div>
          <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:auto">
            <button class="btn btn-sm btn-primary" data-goto-pool="outreach">进池管外联 →</button>
            <button class="btn btn-sm" data-run-atomic="collect_viral_candidates">🔍 补爆款候选</button>
          </div>
        </div>
      </section>

      <!-- 3. 实时指令执行动态 + 今日发布槽位 -->
      <section class="grid-asym">
        <div class="card">
          <div class="card-head">
            <div>
              <h2 class="card-title">⚡ 原子指令实时动态</h2>
              <div class="card-sub">下发即执行，运行中每 3 秒自动更新步骤与结果</div>
            </div>
            <div style="display:flex;gap:6px">
              <button class="btn btn-sm" data-run-atomic="sync_growth_audit">⚡ 重算三池清单</button>
              <button class="btn btn-sm btn-ghost" data-goto-tab="atomic">全部 15 个动作 →</button>
            </div>
          </div>
          <div style="display:flex;flex-direction:column;gap:8px" id="ovExecList">
            ${renderExecMonitorList(d.inbox.items, 3)}
          </div>
        </div>

        <div style="display:flex;flex-direction:column;gap:14px">
          <div class="card">
            <div class="card-head" style="margin-bottom:10px">
              <h2 class="card-title">今日发布槽位（${esc(d.meta.today.slice(5))}）</h2>
              <div style="display:flex;gap:6px">
                <button class="btn btn-sm" data-run-atomic="preflight_today">盘前自检</button>
                <button class="btn btn-sm btn-ghost" data-goto-tab="schedule">排期 →</button>
              </div>
            </div>
            <div style="display:flex;flex-direction:column;gap:8px">${todaySlotsHtml}</div>
          </div>

          <div class="card">
            <div class="card-head" style="margin-bottom:6px">
              <h2 class="card-title">O-15 窗口 & 今日外联</h2>
              <span class="tag ${d.window_status.can_outreach ? "ok" : "warn"}">${d.window_status.can_outreach ? "可执行" : "静默窗"}</span>
            </div>
            <div class="card-sub">${esc(d.window_status.label)}（${esc(d.window_status.next_at)} 切${esc(d.window_status.next_label)}）</div>
            ${renderWindowBar(d.window_status)}
            <div style="display:flex;justify-content:space-between;font-size:12px;margin-top:6px">
              <span>今日已发：<strong>${d.outreach.today.total}/${d.outreach.today.ceiling}</strong></span>
              <span>近7日高峰占比：<strong>${d.outreach.last_7d.peak_share_pct}%</strong>（目标60%）</span>
            </div>
          </div>
        </div>
      </section>

      <!-- 4. 双趋势图 -->
      <section class="grid-asym">
        <div class="card">
          <div class="card-head">
            <div>
              <h2 class="card-title">14 天涨粉与主页访客走势</h2>
              <div class="card-sub">来自 dashboard/data/account_live.jsonl</div>
            </div>
            <div class="seg-group">
              <button class="seg-btn ${STATE.overviewMetric === "fans" ? "active" : ""}" data-ov-m="fans">总粉丝</button>
              <button class="seg-btn ${STATE.overviewMetric === "visits_7d" ? "active" : ""}" data-ov-m="visits_7d">7日主页访客</button>
              <button class="seg-btn ${STATE.overviewMetric === "df" ? "active" : ""}" data-ov-m="df">日净涨粉</button>
            </div>
          </div>
          <div id="ovLineChart"></div>
        </div>

        <div class="card">
          <div class="card-head">
            <div>
              <h2 class="card-title">近 7 日双池外联堆叠</h2>
              <div class="card-sub">同主题 ${d.outreach.last_7d.same_topic} · 爆款 ${d.outreach.last_7d.viral}</div>
            </div>
            <div style="display:flex;gap:8px;font-size:11.5px">
              <span style="color:#2563eb">■ 同主题</span>
              <span style="color:#e11d48">■ 爆款</span>
            </div>
          </div>
          <div id="ovBarChart"></div>
        </div>
      </section>
    `;

    bindMonitorButtons(document.getElementById("ovExecList"));

    root.querySelectorAll("[data-goto-tab]").forEach((btn) =>
      btn.addEventListener("click", () => switchTab(btn.getAttribute("data-goto-tab")))
    );
    root.querySelectorAll("[data-goto-pool]").forEach((el) =>
      el.addEventListener("click", () => {
        STATE.poolTab = el.getAttribute("data-goto-pool");
        STATE.poolFilter = "actionable";
        switchTab("pools");
      })
    );
    root.querySelectorAll("[data-run-atomic]").forEach((btn) =>
      btn.addEventListener("click", () => runAtomicAction(btn.getAttribute("data-run-atomic")))
    );
    root.querySelectorAll("[data-open-pkg]").forEach((el) =>
      el.addEventListener("click", () => {
        const slug = el.getAttribute("data-open-pkg");
        if (slug) openPackageDrawer(slug);
        else switchTab("schedule");
      })
    );
    root.querySelectorAll("[data-ov-m]").forEach((btn) =>
      btn.addEventListener("click", () => {
        STATE.overviewMetric = btn.getAttribute("data-ov-m");
        renderOverview(root);
      })
    );

    const s14 = (acc.series || []).slice(-14);
    const cfgMap = {
      fans: { color: "#e11d48", target: 500, targetLabel: "12-08 目标 500粉", zeroBase: false },
      visits_7d: { color: "#2563eb", target: 560, targetLabel: "周目标 560 (80/日)", zeroBase: true },
      df: { color: "#059669", target: 8, targetLabel: "日目标 +8粉", zeroBase: true },
    }[STATE.overviewMetric];

    window.WBCharts.renderLineChart(document.getElementById("ovLineChart"), {
      data: s14.map((x) => ({ label: x.label, date: x.date, value: x[STATE.overviewMetric], raw: x })),
      color: cfgMap.color,
      target: cfgMap.target,
      targetLabel: cfgMap.targetLabel,
      zeroBase: cfgMap.zeroBase,
      formatTip: (pt) =>
        `<strong>${esc(pt.date)}</strong><br/>总粉丝：${fmtNum(pt.raw.fans)}（日增 ${pt.raw.df == null ? "—" : (pt.raw.df >= 0 ? "+" : "") + pt.raw.df}）<br/>7日主页访客：${fmtNum(pt.raw.visits_7d)}`,
    });

    window.WBCharts.renderStackedBarChart(document.getElementById("ovBarChart"), {
      data: d.outreach.last_7d.daily.map((x) => ({ label: x.label, date: x.date, a: x.same_topic, b: x.viral, peak: x.peak, q: x.questions })),
      colorA: "#2563eb",
      colorB: "#e11d48",
      formatTip: (pt) =>
        `<strong>${esc(pt.date)}</strong><br/>同主题：${pt.a} 条 · 爆款：${pt.b} 条<br/>高峰段：${pt.peak} 条 · 问句：${pt.q} 条`,
    });
  }

  /* ===== TAB 2: 转粉目标池（三池逐人运营） ===== */
  function renderPools(root) {
    const gp = STATE.data.growth_pools;
    const lp = gp.pools.liker;
    const cp = gp.pools.commenter;
    const op = gp.pools.outreach;
    const activeKey = STATE.poolTab;
    const curPool = gp.pools[activeKey];

    // 过滤成员
    let members = (curPool.members || []).slice();
    const q = STATE.poolSearch.trim().toLowerCase();
    if (q) {
      members = members.filter((m) =>
        [m.name, m.user_id, m.signal, m.last_comment, m.last_text, m.note]
          .filter(Boolean)
          .some((s) => String(s).toLowerCase().includes(q))
      );
    }

    const f = STATE.poolFilter;
    if (f === "actionable") {
      if (activeKey === "liker") members = members.filter((m) => m.stage === "pending" || m.stage === "contacted");
      else if (activeKey === "commenter") members = members.filter((m) => m.stage === "pending" || m.stage === "replied");
      else members = members.filter((m) => m.stage === "pending" || m.in_7d);
    } else if (f === "high_intent") {
      members = members.filter((m) => m.high_intent && m.stage !== "converted" && m.stage !== "ignored");
    } else if (f === "viral") {
      members = members.filter((m) => m.kind === "viral");
    } else if (f !== "all") {
      members = members.filter((m) => m.stage === f);
    }

    // 池专属操作条与筛选按钮
    let poolActionsHtml = "";
    let filterButtonsHtml = "";
    if (activeKey === "liker") {
      poolActionsHtml = `
        <button class="btn btn-sm btn-primary" data-pool-atomic="scan_likers_pool">🔍 扫通知页赞藏新线索</button>
        <button class="btn btn-sm" id="btnToggleAddLead">＋ 手动录入线索</button>
      `;
      filterButtonsHtml = `
        <button class="seg-btn ${f === "actionable" ? "active" : ""}" data-pf="actionable">待推进 (${lp.counts.pending + lp.counts.contacted})</button>
        <button class="seg-btn ${f === "pending" ? "active" : ""}" data-pf="pending">待回访 (${lp.counts.pending})</button>
        <button class="seg-btn ${f === "high_intent" ? "active" : ""}" data-pf="high_intent">赞+藏双高 (${lp.counts.high_intent_pending})</button>
        <button class="seg-btn ${f === "converted" ? "active" : ""}" data-pf="converted">已转粉 (${lp.counts.converted})</button>
        <button class="seg-btn ${f === "all" ? "active" : ""}" data-pf="all">全部 (${lp.members.length})</button>
      `;
    } else if (activeKey === "commenter") {
      poolActionsHtml = `
        <button class="btn btn-sm btn-primary" data-pool-atomic="scan_reply_gaps">🔍 扫未回有效提问</button>
        <button class="btn btn-sm" id="btnToggleAddLead">＋ 手动录入</button>
      `;
      filterButtonsHtml = `
        <button class="seg-btn ${f === "actionable" ? "active" : ""}" data-pf="actionable">待转粉 (${cp.counts.pending + cp.counts.replied})</button>
        <button class="seg-btn ${f === "high_intent" ? "active" : ""}" data-pf="high_intent">🔥 反复提问准粉 (${cp.counts.repeat_high_intent || 0})</button>
        <button class="seg-btn ${f === "pending" ? "active" : ""}" data-pf="pending">🔴未回复 (${cp.counts.pending})</button>
        <button class="seg-btn ${f === "replied" ? "active" : ""}" data-pf="replied">已回复待回访 (${cp.counts.replied})</button>
        <button class="seg-btn ${f === "contacted" ? "active" : ""}" data-pf="contacted">已回访 (${cp.counts.contacted})</button>
        <button class="seg-btn ${f === "converted" ? "active" : ""}" data-pf="converted">已转粉 (${cp.counts.converted})</button>
        <button class="seg-btn ${f === "all" ? "active" : ""}" data-pf="all">全部 (${cp.members.length})</button>
      `;
    } else {
      poolActionsHtml = `
        <button class="btn btn-sm btn-primary" data-pool-atomic="run_follow_back_round">👥 执行1轮关注回扫</button>
        <button class="btn btn-sm" data-pool-atomic="collect_viral_candidates">🔍 补采爆款池</button>
        <button class="btn btn-sm" data-pool-atomic="run_one_outreach_round">⚡ 跑1轮双池外联</button>
      `;
      filterButtonsHtml = `
        <button class="seg-btn ${f === "actionable" ? "active" : ""}" data-pf="actionable">24h待扫+近7日</button>
        <button class="seg-btn ${f === "pending" ? "active" : ""}" data-pf="pending">24h待回扫 (${op.counts.pending})</button>
        <button class="seg-btn ${f === "viral" ? "active" : ""}" data-pf="viral">爆款池 (${op.unique_viral})</button>
        <button class="seg-btn ${f === "followed" ? "active" : ""}" data-pf="followed">已关注 (${op.counts.followed})</button>
        <button class="seg-btn ${f === "converted" ? "active" : ""}" data-pf="converted">已转粉 (${op.counts.converted})</button>
        <button class="seg-btn ${f === "all" ? "active" : ""}" data-pf="all">全部 (前120)</button>
      `;
    }

    // 表格行渲染
    const rowsHtml = members.length
      ? members
          .slice(0, 80)
          .map((m) => {
            let signalCol = "";
            let actionBtns = "";
            if (activeKey === "liker") {
              signalCol = `
                <span class="tag ${m.high_intent ? "brand" : "info"}">${esc(m.signal)}</span>
                <div class="card-sub" style="margin-top:3px">${esc(m.note || "")}</div>
              `;
              actionBtns = `
                ${m.stage !== "converted" ? `<button class="btn btn-sm btn-primary" data-member-act="revisit_one_liker" data-mname="${esc(m.name)}" data-muid="${esc(m.user_id || "")}" data-murl="${esc(m.note_url || "")}" data-mtext="${esc(m.signal || "")}">💬 回访留言</button>` : ""}
                ${m.stage === "pending" ? `<button class="btn btn-sm" data-member-act="dm_thanks_one_liker" data-mname="${esc(m.name)}" data-muid="${esc(m.user_id || "")}">✉ 感谢私信</button>` : ""}
                ${m.stage !== "converted" ? `<button class="btn btn-sm" data-set-stage="converted" data-mk="${esc(m.member_key)}">✓ 已转粉</button>` : ""}
                ${m.stage !== "ignored" && m.stage !== "converted" ? `<button class="btn btn-sm btn-ghost" data-set-stage="ignored" data-mk="${esc(m.member_key)}">忽略</button>` : ""}
              `;
            } else if (activeKey === "commenter") {
              signalCol = `
                <div style="display:flex;align-items:center;gap:6px;margin-bottom:3px;flex-wrap:wrap">
                  ${m.high_intent ? `<span class="tag brand">🔥 反复提问 ×${m.comment_count}</span>` : ""}
                  <span style="font-size:12.5px;color:var(--text)">${esc((m.last_comment || "—").slice(0, 72))}${(m.last_comment || "").length > 72 ? "…" : ""}</span>
                </div>
                <div class="card-sub">互动 ${m.comment_count || 1} 次 · ${esc(m.note || "")}</div>
              `;
              actionBtns = `
                ${
                  m.stage === "pending"
                    ? `<button class="btn btn-sm btn-primary" data-member-act="reply_one_comment" data-mname="${esc(m.name)}" data-muid="${esc(m.user_id || "")}" data-mtext="${esc(m.last_comment || "")}">⚡ 回复提问</button>`
                    : m.stage !== "converted"
                    ? `<button class="btn btn-sm btn-primary" data-member-act="revisit_one_commenter" data-mname="${esc(m.name)}" data-muid="${esc(m.user_id || "")}" data-mtext="${esc(m.last_comment || "")}">🏠 主页回访</button>`
                    : ""
                }
                ${m.stage !== "converted" ? `<button class="btn btn-sm" data-set-stage="converted" data-mk="${esc(m.member_key)}">✓ 已转粉</button>` : ""}
                ${m.stage !== "ignored" && m.stage !== "converted" ? `<button class="btn btn-sm btn-ghost" data-set-stage="ignored" data-mk="${esc(m.member_key)}">忽略</button>` : ""}
              `;
            } else {
              signalCol = `
                <div style="display:flex;gap:5px;align-items:center;margin-bottom:3px">
                  <span class="tag ${m.kind === "viral" ? "brand" : "info"}">${m.kind === "viral" ? "爆款" : "同主题"}</span>
                  <span class="tag">${esc(m.window_tag || "—")}</span>
                  <span class="card-sub">触达 ${m.touch_count} 次</span>
                </div>
                <div class="card-sub">${esc((m.last_text || "").slice(0, 56))}</div>
              `;
              actionBtns = `
                ${m.stage === "pending" ? `<button class="btn btn-sm btn-primary" data-pool-atomic="run_follow_back_round">👥 去回扫</button>` : ""}
                ${m.stage !== "converted" ? `<button class="btn btn-sm" data-set-stage="converted" data-mk="${esc(m.member_key)}">✓ 已转粉</button>` : ""}
                ${m.note_url ? `<a class="btn btn-sm btn-ghost" href="${esc(m.note_url)}" target="_blank" rel="noopener">笔记↗</a>` : ""}
              `;
            }

            return `
              <tr>
                <td style="min-width:150px">
                  <div style="font-weight:700">${esc(m.name)}</div>
                  <div class="card-sub">
                    ${m.profile_url ? `<a href="${esc(m.profile_url)}" target="_blank" rel="noopener">主页↗</a> · ` : ""}
                    <span class="num">${esc((m.seen_at || m.last_at || "—").slice(0, 16))}</span>
                  </div>
                </td>
                <td style="max-width:380px">${signalCol}</td>
                <td>${poolStageTag(activeKey, m.stage, m.overdue)}</td>
                <td style="white-space:nowrap">
                  <div style="display:flex;gap:5px;flex-wrap:wrap">${actionBtns}</div>
                </td>
              </tr>
            `;
          })
          .join("")
      : '<tr><td colspan="4"><div class="empty-state">当前筛选条件下暂无人员</div></td></tr>';

    root.innerHTML = `
      <!-- 三池切换大卡 -->
      <section class="grid-3">
        <div class="pool-card liker" style="cursor:pointer;${activeKey === "liker" ? "outline:2px solid var(--brand)" : "opacity:0.82"}" data-switch-pool="liker">
          <div style="display:flex;justify-content:space-between;align-items:center">
            <strong>① 点赞+收藏未关注池</strong>
            <span class="tag brand">待回访 ${lp.counts.pending} / 共 ${lp.tracked_total}</span>
          </div>
          <div class="card-sub">触达 ${lp.touch_rate_pct}% · 确认转粉 ${lp.counts.converted}（${lp.convert_rate_pct}%） · 7日赞藏信号 ${lp.seven_day_signals}</div>
        </div>
        <div class="pool-card commenter" style="cursor:pointer;${activeKey === "commenter" ? "outline:2px solid var(--info)" : "opacity:0.82"}" data-switch-pool="commenter">
          <div style="display:flex;justify-content:space-between;align-items:center">
            <strong>② 留言区人员转粉池</strong>
            <span class="tag ${cp.counts.pending > 0 ? "danger" : "info"}">未回 ${cp.counts.pending} · 待回访 ${cp.counts.replied}</span>
          </div>
          <div class="card-sub">总 ${cp.tracked_total} 人 · 回复率 ${cp.reply_coverage_pct}% · 深度转粉推进 ${cp.deep_touch_pct}%</div>
        </div>
        <div class="pool-card outreach" style="cursor:pointer;${activeKey === "outreach" ? "outline:2px solid var(--purple)" : "opacity:0.82"}" data-switch-pool="outreach">
          <div style="display:flex;justify-content:space-between;align-items:center">
            <strong>③ 双池外联接触目标池</strong>
            <span class="tag purple">24h待扫 ${op.counts.pending} / 共 ${op.tracked_total}</span>
          </div>
          <div class="card-sub">近7日 ${op.unique_7d} 人 · 爆款队列仅 ${op.queue_viral} 条 · 回扫率 ${op.follow_rate_pct}%</div>
        </div>
      </section>

      <!-- 当前池人员明细与逐人原子指令 -->
      <section class="card">
        <div class="card-head">
          <div>
            <h2 class="card-title">${esc(curPool.name)}</h2>
            <div class="card-sub">${esc(curPool.goal)}</div>
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap">${poolActionsHtml}</div>
        </div>

        ${
          STATE.showAddLead
            ? `
          <form class="inline-add-bar" id="addLeadForm">
            <input id="leadName" placeholder="小红书昵称（必填）" required />
            <input id="leadUid" placeholder="userId（可选）" />
            <input id="leadSignal" placeholder="行为信号，如：赞+收藏 / 提问失业金" style="min-width:200px" />
            <input id="leadNote" placeholder="备注（可选）" style="min-width:180px" />
            <button type="submit" class="btn btn-sm btn-primary">入池保存</button>
            <button type="button" class="btn btn-sm btn-ghost" id="btnCancelLead">取消</button>
          </form>
        `
            : ""
        }

        <div class="toolbar">
          <input class="search-input" id="poolSearchInput" placeholder="搜昵称 / userId / 留言内容 / 备注…" value="${esc(STATE.poolSearch)}" />
          <div class="seg-group">${filterButtonsHtml}</div>
        </div>

        <div class="table-wrap" style="max-height:580px;overflow-y:auto">
          <table>
            <thead>
              <tr>
                <th>目标用户</th>
                <th>互动信号 / 原话 / 备注</th>
                <th>当前阶段</th>
                <th>原子动作（点击即下发执行）</th>
              </tr>
            </thead>
            <tbody>${rowsHtml}</tbody>
          </table>
        </div>
      </section>
    `;

    root.querySelectorAll("[data-switch-pool]").forEach((el) =>
      el.addEventListener("click", () => {
        STATE.poolTab = el.getAttribute("data-switch-pool");
        STATE.poolFilter = "actionable";
        STATE.showAddLead = false;
        renderPools(root);
      })
    );
    root.querySelectorAll("[data-pf]").forEach((btn) =>
      btn.addEventListener("click", () => {
        STATE.poolFilter = btn.getAttribute("data-pf");
        renderPools(root);
      })
    );
    const sInp = document.getElementById("poolSearchInput");
    sInp.addEventListener("input", (e) => {
      STATE.poolSearch = e.target.value;
      renderPools(root);
      const next = document.getElementById("poolSearchInput");
      next.focus();
      next.setSelectionRange(next.value.length, next.value.length);
    });
    const tBtn = document.getElementById("btnToggleAddLead");
    if (tBtn) {
      tBtn.addEventListener("click", () => {
        STATE.showAddLead = !STATE.showAddLead;
        renderPools(root);
      });
    }
    const cBtn = document.getElementById("btnCancelLead");
    if (cBtn) {
      cBtn.addEventListener("click", () => {
        STATE.showAddLead = false;
        renderPools(root);
      });
    }
    const leadForm = document.getElementById("addLeadForm");
    if (leadForm) {
      leadForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const res = await fetch("/api/pools/add", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            pool: activeKey,
            name: document.getElementById("leadName").value.trim(),
            user_id: document.getElementById("leadUid").value.trim(),
            signal: document.getElementById("leadSignal").value.trim(),
            note: document.getElementById("leadNote").value.trim(),
          }),
        });
        const j = await res.json();
        if (!j.ok) return toast(j.error || "录入失败", "err");
        STATE.showAddLead = false;
        toast("已录入目标池", "ok");
        await loadWorkbench(true);
      });
    }

    root.querySelectorAll("[data-pool-atomic]").forEach((btn) =>
      btn.addEventListener("click", () => runAtomicAction(btn.getAttribute("data-pool-atomic")))
    );
    root.querySelectorAll("[data-member-act]").forEach((btn) =>
      btn.addEventListener("click", () => {
        runAtomicAction(btn.getAttribute("data-member-act"), {
          target_name: btn.getAttribute("data-mname") || "",
          target_uid: btn.getAttribute("data-muid") || "",
          note_url: btn.getAttribute("data-murl") || "",
          target_text: btn.getAttribute("data-mtext") || "",
        });
      })
    );
    root.querySelectorAll("[data-set-stage]").forEach((btn) =>
      btn.addEventListener("click", () => {
        setPoolMemberStage(activeKey, btn.getAttribute("data-mk"), btn.getAttribute("data-set-stage"));
      })
    );
  }

  /* ===== TAB 3: 原子指令台（下发 + 实时监视） ===== */
  function renderAtomic(root) {
    const d = STATE.data;
    const catalog = d.atomic_catalog || [];
    const poolNames = { all: "全部动作", growth: "涨粉总盘", liker: "赞藏池", commenter: "留言池", outreach: "外联池", publish: "发布与盘前", studio: "内容生成" };
    const filteredCat = STATE.atomicPoolFilter === "all" ? catalog : catalog.filter((a) => a.pool === STATE.atomicPoolFilter);

    let execItems = (d.inbox && d.inbox.items) || [];
    if (STATE.execFilter === "running") execItems = execItems.filter((x) => !x.done && (x.status === "running" || x.status === "pending"));
    else if (STATE.execFilter === "done") execItems = execItems.filter((x) => x.status === "done" || x.status === "completed");
    else if (STATE.execFilter === "failed") execItems = execItems.filter((x) => x.status === "failed");

    root.innerHTML = `
      <section class="grid-asym">
        <!-- 左侧：原子化动作目录 -->
        <div class="card">
          <div class="card-head">
            <div>
              <h2 class="card-title">⚡ 原子化动作目录（${filteredCat.length} 项）</h2>
              <div class="card-sub">「本地直跑」秒出结构化结果 · 「AI代理」单点授权执行浏览器交互</div>
            </div>
          </div>
          <div class="toolbar">
            <div class="seg-group">
              ${Object.entries(poolNames)
                .map(([k, v]) => `<button class="seg-btn ${STATE.atomicPoolFilter === k ? "active" : ""}" data-apf="${k}">${v}</button>`)
                .join("")}
            </div>
          </div>
          <div class="atomic-grid">
            ${filteredCat
              .map(
                (a) => `
              <div class="atomic-card">
                <div style="display:flex;flex-direction:column;gap:6px">
                  <div style="display:flex;justify-content:space-between;align-items:center;gap:6px">
                    <span class="atomic-card-title">${esc(a.name)}</span>
                    <span class="tag ${a.mode === "script" ? "ok" : "purple"}">${a.mode === "script" ? "⚡ 本地直跑" : "🤖 AI代理"}</span>
                  </div>
                  <div style="display:flex;gap:5px;flex-wrap:wrap">
                    <span class="tag">${esc(poolNames[a.pool] || a.pool)}</span>
                    <span class="tag ${a.risk === "write" ? "warn" : "info"}">${a.risk === "write" ? "写操作·需确认" : "只读安全"}</span>
                    <span class="card-sub">约 ${esc(a.est)}</span>
                  </div>
                  <div class="atomic-card-desc">${esc(a.description)}</div>
                  ${
                    a.supports_target
                      ? `<input class="search-input" style="min-width:0;width:100%;padding:5px 8px;font-size:12px" id="target_${esc(a.id)}" placeholder="可选：指定目标用户昵称（留空自动选最高优）" />`
                      : ""
                  }
                </div>
                <div style="display:flex;justify-content:flex-end">
                  <button class="btn btn-sm ${a.risk === "write" ? "btn-primary" : ""}" data-dispatch-id="${esc(a.id)}">
                    ${a.mode === "script" ? "▶ 立即直跑" : "▶ 下发执行"}
                  </button>
                </div>
              </div>
            `
              )
              .join("")}
          </div>
        </div>

        <!-- 右侧：实时执行监视器 -->
        <div class="card">
          <div class="card-head">
            <div>
              <h2 class="card-title">实时指令执行监视器</h2>
              <div class="card-sub">${d.inbox.running > 0 ? `有 ${d.inbox.running} 条正在跑（每 3 秒自动刷新）` : "全部已落盘，点任意动作即可实时跟踪步骤与结果"}</div>
            </div>
            <button class="btn btn-sm btn-primary" id="btnAtomicFree">＋ 自由指令</button>
          </div>
          <div class="toolbar">
            <div class="seg-group">
              <button class="seg-btn ${STATE.execFilter === "all" ? "active" : ""}" data-ef="all">全部 (${d.inbox.total})</button>
              <button class="seg-btn ${STATE.execFilter === "running" ? "active" : ""}" data-ef="running">运行中 (${d.inbox.running})</button>
              <button class="seg-btn ${STATE.execFilter === "done" ? "active" : ""}" data-ef="done">已完成</button>
              <button class="seg-btn ${STATE.execFilter === "failed" ? "active" : ""}" data-ef="failed">失败</button>
            </div>
          </div>
          <div style="display:flex;flex-direction:column;gap:10px;max-height:760px;overflow-y:auto" id="atomicExecList">
            ${renderExecMonitorList(execItems, 20)}
          </div>
        </div>
      </section>
    `;

    root.querySelectorAll("[data-apf]").forEach((b) =>
      b.addEventListener("click", () => {
        STATE.atomicPoolFilter = b.getAttribute("data-apf");
        renderAtomic(root);
      })
    );
    root.querySelectorAll("[data-ef]").forEach((b) =>
      b.addEventListener("click", () => {
        STATE.execFilter = b.getAttribute("data-ef");
        renderAtomic(root);
      })
    );
    root.querySelectorAll("[data-dispatch-id]").forEach((b) =>
      b.addEventListener("click", () => {
        const id = b.getAttribute("data-dispatch-id");
        const inp = document.getElementById("target_" + id);
        runAtomicAction(id, { target_name: inp ? inp.value.trim() : "" });
      })
    );
    document.getElementById("btnAtomicFree").addEventListener("click", () => {
      renderInboxDrawer();
      openDrawer("inbox");
    });
    bindMonitorButtons(document.getElementById("atomicExecList"));
  }

  /* ===== TAB: 内容生成板块（脑暴 / 多维选题库 / 同行爆款参考 / 一键制作与质检） ===== */
  const TOPIC_STAGE_META = {
    idea: ["灵感待评", ""],
    approved: ["待制作", "info"],
    producing: ["制作中", "warn"],
    ready: ["质检待发", "ok"],
    scheduled: ["已挂定时", "purple"],
    published: ["已发布", "ok"],
    archived: ["已搁置", ""],
  };

  function openTopicModal(topic = null, modeTitle = null) {
    const cs = (STATE.data && STATE.data.content_studio) || {};
    const facets = cs.facets || {};
    const pList = document.getElementById("tmPillarList");
    if (pList) pList.innerHTML = (facets.pillars || []).map((p) => `<option value="${esc(p)}"></option>`).join("");
    const pkgList = document.getElementById("tmPkgList");
    if (pkgList) pkgList.innerHTML = (facets.available_packages || []).map((p) => `<option value="${esc(p)}"></option>`).join("");

    const t = topic || {};
    const isEdit = Boolean(t.id);
    document.getElementById("topicModalTitle").textContent = modeTitle || (isEdit ? "编辑选题 & 绑定排期/发布包" : "新建选题入库");
    document.getElementById("topicModalSub").textContent = isEdit
      ? `选题 ID: ${t.id} · 修改后立即生效并自动重新探测质检与发布状态`
      : "支持多维场景标注、排期与发布包绑定，入库后可一键开始制作";

    document.getElementById("tmId").value = t.id || "";
    document.getElementById("tmSourceType").value = t.source_type || "manual";
    document.getElementById("tmSourceUrl").value = t.source_url || "";
    document.getElementById("tmTitle").value = t.title || "";
    document.getElementById("tmKind").value = t.kind || "image";
    document.getElementById("tmPillar").value = t.pillar && t.pillar !== "未分类" ? t.pillar : "";
    document.getElementById("tmScene").value = t.scene || "";
    document.getElementById("tmStage").value = t.stage || "approved";
    document.getElementById("tmSchedDate").value = t.scheduled_date || "";
    document.getElementById("tmSchedTime").value = t.scheduled_time || "";
    document.getElementById("tmPriority").value = t.priority || "normal";
    document.getElementById("tmPromise").value = t.promise || "";
    document.getElementById("tmHook").value = t.hook || "";
    document.getElementById("tmPackage").value = t.package || "";
    document.getElementById("tmSourceRef").value = t.source_ref || "";
    document.getElementById("tmNote").value = t.note || "";

    const delBtn = document.getElementById("btnDeleteTopic");
    if (delBtn) delBtn.style.display = isEdit ? "inline-flex" : "none";
    updateTmTitleCount();
    document.getElementById("topicModalBackdrop").classList.add("open");
    setTimeout(() => document.getElementById("tmTitle").focus(), 40);
  }

  function closeTopicModal() {
    const bd = document.getElementById("topicModalBackdrop");
    if (bd) bd.classList.remove("open");
  }

  function updateTmTitleCount() {
    const inp = document.getElementById("tmTitle");
    const cnt = document.getElementById("tmTitleCount");
    if (!inp || !cnt) return;
    const len = inp.value.trim().length;
    cnt.textContent = `${len}/20 字`;
    cnt.style.color = len > 20 ? "var(--danger)" : len >= 8 ? "var(--ok)" : "var(--text-3)";
  }

  async function saveTopicModal(e) {
    e.preventDefault();
    const id = document.getElementById("tmId").value.trim();
    const payload = {
      title: document.getElementById("tmTitle").value.trim(),
      kind: document.getElementById("tmKind").value,
      pillar: document.getElementById("tmPillar").value.trim(),
      scene: document.getElementById("tmScene").value.trim(),
      stage: document.getElementById("tmStage").value,
      scheduled_date: document.getElementById("tmSchedDate").value.trim(),
      scheduled_time: document.getElementById("tmSchedTime").value.trim(),
      priority: document.getElementById("tmPriority").value,
      promise: document.getElementById("tmPromise").value.trim(),
      hook: document.getElementById("tmHook").value.trim(),
      package: document.getElementById("tmPackage").value.trim(),
      source_type: document.getElementById("tmSourceType").value.trim() || "manual",
      source_ref: document.getElementById("tmSourceRef").value.trim(),
      source_url: document.getElementById("tmSourceUrl").value.trim(),
      note: document.getElementById("tmNote").value.trim(),
    };
    if (!payload.title) return toast("请输入选题标题", "err");
    try {
      const url = id ? "/api/studio/topics/update" : "/api/studio/topics";
      const body = id ? { id, patch: payload } : payload;
      const res = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const j = await res.json();
      if (!j.ok) throw new Error(j.error || "保存失败");
      closeTopicModal();
      toast(id ? "选题已更新并刷新状态" : "新选题已入选题库", "ok");
      STATE.studioView = "topics";
      await loadWorkbench(true);
    } catch (err) {
      toast("保存失败：" + err.message, "err");
    }
  }

  async function deleteTopicFromModal() {
    const id = document.getElementById("tmId").value.trim();
    if (!id) return;
    if (!window.confirm("确认归档/删除这条选题吗？（不会删除磁盘上的发布包文件）")) return;
    try {
      const res = await fetch("/api/studio/topics/delete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id }),
      });
      const j = await res.json();
      if (!j.ok) throw new Error(j.error || "操作失败");
      closeTopicModal();
      toast(j.action === "deleted" ? "已删除选题" : "已归档到已搁置", "ok");
      await loadWorkbench(true);
    } catch (err) {
      toast("操作失败：" + err.message, "err");
    }
  }

  async function triggerProduceTopic(topic) {
    const kindCn = topic.kind === "video" ? "口播视频（小米 MiMo TTS + 零成本先行）" : "图文卡片（含 270px 预览 + 联系表 + V01-V10 质检）";
    const ok = window.confirm(
      `确认一键开始制作这条选题？\n\n标题：${topic.title}\n类型：${kindCn}\n\nAI 代理将严格按 xiaohongshu-ops 规则生成发布包并跑完质检，停在待发布状态，绝不自动发布。`
    );
    if (!ok) return;
    try {
      const res = await fetch("/api/studio/produce", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          topic_id: topic.id,
          title: topic.title,
          kind: topic.kind,
          pillar: topic.pillar,
          scene: topic.scene,
          promise: topic.promise || "",
          hook: topic.hook || "",
          source_ref: topic.source_ref || "",
          package: topic.package || "",
          note: topic.note || "",
        }),
      });
      const j = await res.json();
      if (!j.ok) throw new Error(j.error || "派发失败");
      toast(`已启动制作「${topic.title.slice(0, 16)}」，每 3 秒自动更新进度`, "ok");
      schedulePolling(3000);
      await loadWorkbench(true);
    } catch (err) {
      toast("启动制作失败：" + err.message, "err");
    }
  }

  async function triggerCheckTopic(topic) {
    if (!topic.package) {
      return toast("该选题尚未绑定发布包目录，请先点「编辑」绑定 publish/<slug>", "err");
    }
    try {
      const res = await fetch("/api/studio/check", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          topic_id: topic.id,
          title: topic.title,
          package: topic.package,
          kind: topic.kind,
        }),
      });
      const j = await res.json();
      if (!j.ok) throw new Error(j.error || "质检启动失败");
      toast("正在本地直跑 check_publish_package 质检…", "ok");
      schedulePolling(3000);
      setTimeout(() => loadWorkbench(true), 1600);
    } catch (err) {
      toast("质检失败：" + err.message, "err");
    }
  }

  async function triggerBrainstorm(sourceMode, kind, pillar, keyword) {
    try {
      const res = await fetch("/api/studio/brainstorm", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ source_mode: sourceMode, kind, pillar, keyword }),
      });
      const j = await res.json();
      if (!j.ok) throw new Error(j.error || "脑暴派发失败");
      toast("AI 脑暴任务已启动，新选题将自动写入选题库（3秒轮询）", "ok");
      schedulePolling(3000);
      await loadWorkbench(true);
    } catch (err) {
      toast("脑暴启动失败：" + err.message, "err");
    }
  }

  /* ===== 上线发布 / 挂平台定时弹窗逻辑 ===== */
  function findRecommendedSlots(kind) {
    const d = STATE.data;
    if (!d || !d.schedule) return [];
    const byDate = d.schedule.by_date || {};
    const todayStr = d.meta.today;
    const base = new Date(todayStr + "T00:00:00");
    const defaultHm = kind === "video" ? "19:35" : "07:35";
    const out = [];
    for (let offset = 0; offset <= 9 && out.length < 5; offset++) {
      const dtObj = new Date(base.getTime() + offset * 86400000);
      const y = dtObj.getFullYear();
      const m = String(dtObj.getMonth() + 1).padStart(2, "0");
      const day = String(dtObj.getDate()).padStart(2, "0");
      const dtStr = `${y}-${m}-${day}`;
      const arr = (byDate[dtStr] || []).filter((x) => x.status === "scheduled" || x.status === "published" || x.status === "queued");
      if (arr.length >= 2) continue;
      if (arr.some((x) => x.kind === kind)) continue;
      if (offset === 0) {
        // 今日若未过窗口再推荐定时，否则推荐从明天/后天开始
        const nowHm = d.meta.now_hm || "23:59";
        if (nowHm >= defaultHm) continue;
      }
      out.push({ date: dtStr, time: defaultHm, existing: arr.length });
    }
    return out;
  }

  function updatePubModalSlotCheck() {
    const alertEl = document.getElementById("pmSlotCheckAlert");
    const fieldsEl = document.getElementById("pmScheduleFields");
    if (!alertEl || !fieldsEl) return;
    const modeRadio = document.querySelector('input[name="pmMode"]:checked');
    const mode = modeRadio ? modeRadio.value : "schedule";
    document.getElementById("pmModeSchedCard").classList.toggle("active", mode === "schedule");
    document.getElementById("pmModeNowCard").classList.toggle("active", mode === "now");
    fieldsEl.style.display = mode === "schedule" ? "block" : "none";

    const d = STATE.data;
    if (!d || !d.schedule) {
      alertEl.style.display = "none";
      return;
    }
    const pkg = document.getElementById("pmPackage").value.trim();
    const targetDt = mode === "now" ? d.meta.today : document.getElementById("pmDate").value.trim();
    const targetHm = document.getElementById("pmTime").value.trim();
    if (!targetDt) {
      alertEl.style.display = "none";
      return;
    }
    const sameDay = ((d.schedule.by_date || {})[targetDt] || []).filter(
      (x) => (x.status === "scheduled" || x.status === "published" || x.status === "queued") && (x.slug || "").replace(/^\/+/, "") !== pkg.replace(/^\/+/, "")
    );
    alertEl.style.display = "block";
    if (sameDay.length >= 2) {
      alertEl.style.background = "var(--danger-soft)";
      alertEl.style.border = "1px solid var(--danger-border)";
      alertEl.style.color = "var(--danger)";
      alertEl.innerHTML = `⚠️ <strong>槽位冲突预警</strong>：${esc(targetDt)} 当天已有 <strong>${sameDay.length} 条</strong>排期（${sameDay.map((x) => esc(x.title)).join("、")}），已达每日最多 2 条硬上限！请点击上方推荐空闲槽位切换日期。`;
    } else if (mode === "schedule" && sameDay.some((x) => x.time === targetHm)) {
      alertEl.style.background = "var(--danger-soft)";
      alertEl.style.border = "1px solid var(--danger-border)";
      alertEl.style.color = "var(--danger)";
      alertEl.innerHTML = `⚠️ <strong>同时间撞槽</strong>：${esc(targetDt)} ${esc(targetHm)} 已有定时笔记，请错开时间！`;
    } else {
      alertEl.style.background = "var(--ok-soft)";
      alertEl.style.border = "1px solid var(--ok-border)";
      alertEl.style.color = "var(--ok)";
      alertEl.innerHTML = `✓ <strong>槽位可用</strong>：${esc(targetDt)} 当前已排 ${sameDay.length}/2 条${sameDay.length ? "（" + sameDay.map((x) => esc(x.kind === "video" ? "视频" : "图文") + " " + esc(x.time)).join("、") + "）" : "（全天无占用）"}，可安全上线。`;
    }
  }

  function openPublishModal(opts) {
    const pkg = (opts.package || "").trim();
    if (!pkg) {
      return toast("该选题尚未绑定发布包目录，请先制作或绑定 publish/<slug>", "err");
    }
    const kind = opts.kind || "image";
    const title = opts.title || pkg.replace(/^publish\//, "");
    const topicId = opts.topic_id || "";
    const recs = findRecommendedSlots(kind);

    let initDate = opts.scheduled_date || "";
    let initTime = opts.scheduled_time || (kind === "video" ? "19:35" : "07:35");
    // 若未填日期，默认选第一个无冲突推荐日期
    if (!initDate && recs.length) {
      initDate = recs[0].date;
      initTime = recs[0].time;
    }

    document.getElementById("pmTopicId").value = topicId;
    document.getElementById("pmPackage").value = pkg;
    document.getElementById("pmKind").value = kind;
    document.getElementById("pmTitle").value = title;
    document.getElementById("pmDate").value = initDate;
    document.getElementById("pmTime").value = initTime;
    const schedRadio = document.querySelector('input[name="pmMode"][value="schedule"]');
    if (schedRadio) schedRadio.checked = true;

    document.getElementById("pmSummaryBox").innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
        <strong>${esc(title)}</strong>
        <span class="tag ${kind === "video" ? "purple" : "info"}">${kind === "video" ? "▶ 视频成片包" : "▤ 图文卡片包"}</span>
      </div>
      <div class="card-sub" style="margin-top:4px;font-family:var(--font-mono)">📦 ${esc(pkg)}${topicId ? ` · 选题 ${esc(topicId)}` : ""}</div>
    `;

    const slotsWrap = document.getElementById("pmSuggestedSlots");
    slotsWrap.innerHTML = recs.length
      ? recs
          .map(
            (s) =>
              `<button type="button" class="btn btn-sm" data-pick-date="${esc(s.date)}" data-pick-time="${esc(s.time)}">${esc(s.date.slice(5))} ${esc(s.time)}（已排${s.existing}/2）</button>`
          )
          .join("")
      : '<span class="card-sub">未来 9 天暂无默认推荐位，可手动指定日期</span>';

    slotsWrap.querySelectorAll("[data-pick-date]").forEach((b) =>
      b.addEventListener("click", () => {
        document.getElementById("pmDate").value = b.getAttribute("data-pick-date");
        document.getElementById("pmTime").value = b.getAttribute("data-pick-time");
        updatePubModalSlotCheck();
      })
    );

    updatePubModalSlotCheck();
    document.getElementById("publishModalBackdrop").classList.add("open");
  }

  function closePublishModal() {
    const el = document.getElementById("publishModalBackdrop");
    if (el) el.classList.remove("open");
  }

  async function submitPublishModal(e) {
    e.preventDefault();
    const pkg = document.getElementById("pmPackage").value.trim();
    const kind = document.getElementById("pmKind").value.trim() || "image";
    const title = document.getElementById("pmTitle").value.trim();
    const topicId = document.getElementById("pmTopicId").value.trim();
    const modeRadio = document.querySelector('input[name="pmMode"]:checked');
    const mode = modeRadio ? modeRadio.value : "schedule";
    const scheduled_date = document.getElementById("pmDate").value.trim();
    const scheduled_time = document.getElementById("pmTime").value.trim();

    const btn = document.getElementById("btnConfirmPubModal");
    btn.disabled = true;
    btn.textContent = "校验门禁并下发中…";
    try {
      const res = await fetch("/api/studio/publish", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          topic_id: topicId,
          package: pkg,
          kind,
          title,
          mode,
          scheduled_date,
          scheduled_time,
        }),
      });
      const j = await res.json();
      if (!j.ok) {
        toast(j.error || "上线校验未通过", "err");
        return;
      }
      closePublishModal();
      closeDrawers();
      toast(`已下发上线任务「${title.slice(0, 14)}」，每 3 秒自动刷新进度`, "ok");
      schedulePolling(3000);
      await loadWorkbench(true);
      renderInboxDrawer();
      openDrawer("inbox");
    } catch (err) {
      toast("上线请求失败：" + err.message, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = "🚀 确认上线执行";
    }
  }

  function renderStudio(root) {
    const cs = (STATE.data && STATE.data.content_studio) || {};
    const sum = cs.summary || {};
    const facets = cs.facets || {};
    const allTopics = cs.topics || [];
    const peerObj = cs.peer_references || { items: [] };
    const commentInsights = cs.comment_insights || [];
    const recentTasks = cs.recent_tasks || [];

    // ---- 多维度过滤选题库 ----
    const q = (STATE.studioSearch || "").trim().toLowerCase();
    const filteredTopics = allTopics.filter((t) => {
      if (STATE.studioKind !== "all" && t.kind !== STATE.studioKind) return false;
      if (STATE.studioPillar !== "all" && t.pillar !== STATE.studioPillar) return false;
      if (STATE.studioStage === "active") {
        if (t.stage === "published" || t.stage === "archived") return false;
      } else if (STATE.studioStage !== "all" && t.stage !== STATE.studioStage) {
        return false;
      }
      if (STATE.studioQc === "pass" && (t.qc || {}).qc_status !== "pass") return false;
      if (STATE.studioQc === "warn_fail" && !["warn", "fail"].includes((t.qc || {}).qc_status)) return false;
      if (STATE.studioQc === "none" && (t.qc || {}).qc_status !== "none") return false;
      if (STATE.studioSched === "scheduled" && !t.scheduled_date) return false;
      if (STATE.studioSched === "unscheduled" && t.scheduled_date) return false;
      if (q) {
        const hay = `${t.title || ""} ${t.alt_title || ""} ${t.pillar || ""} ${t.scene || ""} ${t.hook || ""} ${t.promise || ""} ${t.package || ""} ${t.source_ref || ""} ${t.note || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    // ---- 过滤同行爆款参考 ----
    const pq = (STATE.peerSearch || "").trim().toLowerCase();
    const filteredPeers = (peerObj.items || []).filter((p) => {
      if (STATE.peerFilter === "viral" && p.kind !== "viral") return false;
      if (STATE.peerFilter === "same_topic" && p.kind !== "same_topic") return false;
      if (STATE.peerFilter === "queue" && p.source !== "outreach_queue") return false;
      if (pq) {
        const hay = `${p.title || ""} ${p.author || ""} ${p.our_comment || ""}`.toLowerCase();
        if (!hay.includes(pq)) return false;
      }
      return true;
    });

    // ---- 主视图内容 ----
    let bodyHtml = "";

    if (STATE.studioView === "topics") {
      const rowsHtml = filteredTopics.length
        ? filteredTopics
            .map((t) => {
              const [stLabel, stCls] = TOPIC_STAGE_META[t.stage] || [t.stage, ""];
              const qc = t.qc || {};
              const qcCls = qc.qc_status === "pass" ? "ok" : qc.qc_status === "fail" ? "danger" : qc.qc_status === "warn" ? "warn" : "";
              const pubCls = t.publish_status === "published" ? "ok" : t.publish_status === "scheduled" ? "purple" : t.publish_status === "planned" ? "info" : "";
              const srcMap = {
                comment_insight: "💬 评论痛点",
                peer_viral: "🔥 同行爆款",
                plan_doc: "📄 策划文档",
                schedule: "📅 排期同步",
                ai_brainstorm: "✨ AI脑暴",
                manual: "✎ 手工立题",
              };
              const isProducingLive = t.live_task && (t.live_task.status === "running" || t.live_task.status === "pending");
              const liveLabel = isProducingLive && t.live_task.action_id === "publish_package" ? "上线执行中" : "制作中";
              const canPublish = Boolean(t.package) && t.publish_status !== "published" && t.publish_status !== "scheduled";
              const tLen = (t.title || "").length;
              return `
                <tr>
                  <td style="min-width:260px;max-width:360px">
                    <div class="studio-topic-title">
                      ${t.priority === "high" ? '<span class="tag danger" style="margin-right:4px">高优</span>' : ""}
                      ${esc(t.title)}
                      <span class="card-sub" style="margin-left:4px;font-weight:400">${tLen}字</span>
                    </div>
                    ${t.promise ? `<div class="studio-topic-sub">首图承诺：${esc(t.promise)}</div>` : t.hook ? `<div class="studio-topic-sub">${esc(t.hook)}</div>` : ""}
                    <div class="studio-meta-row">
                      <span class="tag">${srcMap[t.source_type] || esc(t.source_type || "选题")}</span>
                      ${t.source_ref ? `<span class="card-sub">${esc(t.source_ref)}</span>` : ""}
                      ${t.package ? `<span class="card-sub" style="font-family:var(--font-mono)">📦 ${esc(t.package.replace(/^publish\//, ""))}</span>` : ""}
                    </div>
                  </td>
                  <td style="white-space:nowrap">
                    <span class="tag ${t.kind === "video" ? "purple" : "info"}">${t.kind === "video" ? "▶ 视频" : "▤ 图文"}</span>
                    <div style="margin-top:4px"><span class="tag">${esc(t.pillar)}</span></div>
                    ${t.scene && t.scene !== t.pillar ? `<div class="card-sub" style="margin-top:2px;max-width:120px;overflow:hidden;text-overflow:ellipsis" title="${esc(t.scene)}">${esc(t.scene)}</div>` : ""}
                  </td>
                  <td style="white-space:nowrap">
                    ${
                      isProducingLive
                        ? `<span class="studio-producing-pill" data-open-inbox-live="1" title="${esc(t.live_task.last_step || "正在后台执行")}"><span class="live-dot"></span>${liveLabel} · ${t.live_task.steps_count}步</span>`
                        : `<span class="tag ${stCls}">${stLabel}</span>`
                    }
                    ${t.live_task && !isProducingLive ? `<div class="card-sub" style="margin-top:3px">上次：${esc(t.live_task.status)}</div>` : ""}
                  </td>
                  <td style="min-width:130px">
                    <span class="tag ${qcCls}" title="${esc(qc.qc_detail || "")}">${esc(qc.qc_label || "未建包")}</span>
                    <div class="card-sub" style="margin-top:3px;max-width:160px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(qc.qc_detail || "")}">${esc(qc.qc_detail || "—")}</div>
                  </td>
                  <td style="white-space:nowrap">
                    <span class="tag ${pubCls}">${esc(t.publish_label || "未排期")}</span>
                    ${t.note_id ? `<div class="card-sub" style="margin-top:3px;font-family:var(--font-mono)">${esc(t.note_id.slice(0, 10))}…</div>` : ""}
                  </td>
                  <td style="white-space:nowrap">
                    <div class="studio-actions-cell">
                      ${
                        canPublish
                          ? `<button class="btn btn-sm btn-primary" data-publish-tid="${esc(t.id)}" title="质检通过后挂小红书定时或立即发布">📤 上线</button>`
                          : ""
                      }
                      ${
                        t.stage !== "published"
                          ? `<button class="btn btn-sm ${canPublish ? "" : "btn-primary"}" data-produce-tid="${esc(t.id)}" title="一键派发 AI 按 SOP 制作发布包并跑质检">${t.package ? "↻ 重做" : "🚀 制作"}</button>`
                          : ""
                      }
                      ${
                        t.package
                          ? `<button class="btn btn-sm" data-check-tid="${esc(t.id)}" title="秒级本地直跑 check_publish_package 刷新质检状态">✓ 质检</button>
                             <button class="btn btn-sm btn-ghost" data-pkg-open="${esc(t.id)}|${esc(t.package)}" title="右侧抽屉预览成片/缩略图并上线">👁 透视</button>`
                          : ""
                      }
                      <button class="btn btn-sm btn-ghost" data-edit-tid="${esc(t.id)}">✎ 编辑</button>
                    </div>
                  </td>
                </tr>
              `;
            })
            .join("")
        : `<tr><td colspan="6"><div class="empty-state">当前筛选条件下没有匹配的选题，可放宽筛选或点击右上角「✨ AI 脑暴」/「＋ 新建选题」</div></td></tr>`;

      bodyHtml = `
        <div class="studio-filter-bar">
          <input class="input studio-search" id="studioSearchInp" value="${esc(STATE.studioSearch)}" placeholder="搜标题 / 承诺句 / 场景 / 发布包 / 来源…" />
          <select class="input studio-select" id="studioKindSel" title="按笔记类型筛选">
            <option value="all" ${STATE.studioKind === "all" ? "selected" : ""}>全部类型 (${sum.total || 0})</option>
            <option value="image" ${STATE.studioKind === "image" ? "selected" : ""}>图文卡片 (${sum.image_count || 0})</option>
            <option value="video" ${STATE.studioKind === "video" ? "selected" : ""}>口播视频 (${sum.video_count || 0})</option>
          </select>
          <select class="input studio-select" id="studioPillarSel" title="按笔记场景/支柱筛选">
            <option value="all" ${STATE.studioPillar === "all" ? "selected" : ""}>全部支柱/场景</option>
            ${(facets.pillars || []).map((p) => `<option value="${esc(p)}" ${STATE.studioPillar === p ? "selected" : ""}>${esc(p)}</option>`).join("")}
          </select>
          <select class="input studio-select" id="studioStageSel" title="按制作/发布状态筛选">
            <option value="active" ${STATE.studioStage === "active" ? "selected" : ""}>进行中 & 待产 (${(sum.idea || 0) + (sum.approved || 0) + (sum.producing || 0) + (sum.ready || 0) + (sum.scheduled || 0)})</option>
            <option value="all" ${STATE.studioStage === "all" ? "selected" : ""}>全部状态 (${sum.total || 0})</option>
            <option value="idea" ${STATE.studioStage === "idea" ? "selected" : ""}>灵感待评 (${sum.idea || 0})</option>
            <option value="approved" ${STATE.studioStage === "approved" ? "selected" : ""}>已立项待产 (${sum.approved || 0})</option>
            <option value="producing" ${STATE.studioStage === "producing" ? "selected" : ""}>制作中 (${sum.producing || 0})</option>
            <option value="ready" ${STATE.studioStage === "ready" ? "selected" : ""}>质检通过待发 (${sum.ready || 0})</option>
            <option value="scheduled" ${STATE.studioStage === "scheduled" ? "selected" : ""}>已挂定时 (${sum.scheduled || 0})</option>
            <option value="published" ${STATE.studioStage === "published" ? "selected" : ""}>已发布 (${sum.published || 0})</option>
            <option value="archived" ${STATE.studioStage === "archived" ? "selected" : ""}>已搁置 (${sum.archived || 0})</option>
          </select>
          <select class="input studio-select" id="studioQcSel" title="按质检状态筛选">
            <option value="all" ${STATE.studioQc === "all" ? "selected" : ""}>全部质检态</option>
            <option value="pass" ${STATE.studioQc === "pass" ? "selected" : ""}>质检通过 (${sum.qc_pass || 0})</option>
            <option value="warn_fail" ${STATE.studioQc === "warn_fail" ? "selected" : ""}>待补 / 未过 (${sum.qc_warn_or_fail || 0})</option>
            <option value="none" ${STATE.studioQc === "none" ? "selected" : ""}>未建包</option>
          </select>
          <select class="input studio-select" id="studioSchedSel" title="按排期状态筛选">
            <option value="all" ${STATE.studioSched === "all" ? "selected" : ""}>全部排期</option>
            <option value="scheduled" ${STATE.studioSched === "scheduled" ? "selected" : ""}>已排期</option>
            <option value="unscheduled" ${STATE.studioSched === "unscheduled" ? "selected" : ""}>未排期 (${sum.unscheduled || 0})</option>
          </select>
          <span class="card-sub" style="margin-left:auto">命中 <strong>${filteredTopics.length}</strong> 条</span>
        </div>

        <div class="card">
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>选题标题 / 承诺句 / 来源</th>
                  <th>类型与场景</th>
                  <th>制作阶段</th>
                  <th>实时质检状态</th>
                  <th>排期与发布状态</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>${rowsHtml}</tbody>
            </table>
          </div>
        </div>
      `;
    } else if (STATE.studioView === "brainstorm") {
      const modes = [
        { id: "comments", title: "💬 从评论区高频提问脑暴", desc: `基于近 48h 与历史 ${commentInsights.length} 条真实读者提问，切出高共鸣刚需题` },
        { id: "viral", title: "🔥 从同行爆款反推同题", desc: `拆解双池外联抓到的 ${peerObj.viral_count || 0} 条高赞爆款机制，借壳换己方支柱` },
        { id: "pillar", title: "⚖️ 补齐内容支柱排期缺口", desc: "对照 xiaohongshu-ops.yaml 支柱配比，定向补缺口题材" },
        { id: "custom", title: "🎯 按关键词/热点定向脑暴", desc: "输入任意场景、政策词或人群痛点，一次生成 3–5 个 S/A/B 选题" },
      ];
      bodyHtml = `
        <div class="brainstorm-grid">
          <div class="card">
            <div class="card-head">
              <div>
                <h2 class="card-title">✨ AI 一键脑暴新选题（自动写回选题库）</h2>
                <div class="card-sub">按 xiaohongshu-ops S/A/B 标题公式与数字独立兑现规则生成，纯策划不发布</div>
              </div>
            </div>
            <div class="brainstorm-mode-grid">
              ${modes
                .map(
                  (m) => `
                <button type="button" class="bs-mode-card ${STATE.bsMode === m.id ? "active" : ""}" data-bs-mode="${m.id}">
                  <div class="bs-mode-title">${m.title}</div>
                  <div class="bs-mode-desc">${m.desc}</div>
                </button>`
                )
                .join("")}
            </div>
            <div class="form-grid-2" style="margin-bottom:10px">
              <div>
                <label class="form-label">目标笔记类型</label>
                <select class="input" id="bsKindSel">
                  <option value="图文+视频混合" ${STATE.bsKind === "图文+视频混合" ? "selected" : ""}>图文 + 视频混合</option>
                  <option value="图文卡片" ${STATE.bsKind === "图文卡片" ? "selected" : ""}>纯图文卡片（6–8卡）</option>
                  <option value="口播视频" ${STATE.bsKind === "口播视频" ? "selected" : ""}>纯口播视频（45–60秒）</option>
                </select>
              </div>
              <div>
                <label class="form-label">聚焦内容支柱（可选）</label>
                <select class="input" id="bsPillarSel">
                  <option value="">不限（按当前缺口自动平衡）</option>
                  ${(facets.pillars || []).map((p) => `<option value="${esc(p)}" ${STATE.bsPillar === p ? "selected" : ""}>${esc(p)}</option>`).join("")}
                </select>
              </div>
            </div>
            <div class="form-row" style="margin-bottom:12px">
              <label class="form-label">补充关键词 / 指定人群或政策场景（可选）</label>
              <input class="input" id="bsKeywordInp" placeholder="如：4050社保补贴、灵活用工医保断缴、年底家庭省钱清单…" />
            </div>
            <div style="display:flex;align-items:center;justify-content:space-between;gap:10px">
              <span class="card-sub">输出将自动入库为「灵感待评」，随后可一键排期或制作</span>
              <button class="btn btn-primary" id="btnRunBrainstorm">⚡ 立即脑暴 3–5 个新选题</button>
            </div>
          </div>

          <div class="card">
            <div class="card-head">
              <div>
                <h2 class="card-title">最近脑暴 / 制作 / 质检执行动态</h2>
                <div class="card-sub">实时同步 inbox 任务进度（运行中每 3 秒刷新）</div>
              </div>
              <button class="btn btn-sm" id="btnQuickNewTopic">＋ 手工快速立题</button>
            </div>
            ${
              recentTasks.length
                ? `<div style="display:flex;flex-direction:column;gap:8px">
                    ${recentTasks
                      .slice(0, 6)
                      .map((rt) => {
                        const cls = rt.status === "done" ? "ok" : rt.status === "failed" ? "danger" : "warn";
                        return `
                          <div style="padding:10px 12px;border:1px solid var(--border);border-radius:var(--radius-sm);background:var(--surface-subtle)">
                            <div style="display:flex;justify-content:space-between;align-items:center;gap:6px">
                              <strong style="font-size:13px">${esc(rt.display_title)}</strong>
                              <span class="tag ${cls}">${esc(rt.status)}</span>
                            </div>
                            <div class="card-sub" style="margin-top:4px">${esc(rt.at)} · 已记 ${rt.steps_count} 步 · ${esc(rt.last_step)}</div>
                            ${rt.result ? `<div style="margin-top:6px;font-size:12px;color:var(--text-2);white-space:pre-wrap;max-height:84px;overflow:hidden">${esc(rt.result)}</div>` : ""}
                          </div>
                        `;
                      })
                      .join("")}
                  </div>`
                : '<div class="empty-state" style="padding:26px">还没有内容生成类执行记录，点击左侧「立即脑暴」或在选题库点「🚀 制作」开始</div>'
            }
          </div>
        </div>
      `;
    } else if (STATE.studioView === "peers") {
      const cardsHtml = filteredPeers.length
        ? filteredPeers
            .map(
              (p) => `
            <div class="peer-card ${p.kind === "viral" ? "viral" : "same_topic"}">
              <div class="peer-card-head">
                <div style="display:flex;gap:5px;align-items:center;flex-wrap:wrap">
                  <span class="tag ${p.kind === "viral" ? "danger" : "info"}">${p.kind === "viral" ? "🔥 同行爆款" : "🎯 同主题"}</span>
                  <span class="tag">${esc(p.source_label)}</span>
                  ${p.converted ? '<span class="tag ok">已转选题 ✓</span>' : ""}
                </div>
                <strong style="font-size:12.5px;color:${p.likes >= 1000 ? "var(--brand)" : "var(--text-2)"}">${p.likes > 0 ? fmtNum(p.likes) + " 赞" : "已互动"}</strong>
              </div>
              <div class="peer-title">${esc(p.title)}</div>
              <div class="card-sub">博主：@${esc(p.author)}${p.collected_at ? " · " + esc(p.collected_at) : ""}</div>
              ${p.our_comment ? `<div class="peer-comment">我方短评参考：${esc(p.our_comment)}</div>` : ""}
              <div class="peer-foot">
                ${p.url ? `<a class="btn btn-sm btn-ghost" href="${esc(p.url)}" target="_blank" rel="noopener">原帖 ↗</a>` : "<span></span>"}
                <button class="btn btn-sm btn-primary" data-peer-convert="${esc(p.ref_id)}">✨ 借壳转选题</button>
              </div>
            </div>
          `
            )
            .join("")
        : '<div class="card"><div class="empty-state">当前条件下没有同行参考，可切换「全部」或在原子指令台运行「只读补采爆款池外联候选」</div></div>';

      bodyHtml = `
        <div class="studio-filter-bar">
          <div class="seg-group">
            <button class="seg-btn ${STATE.peerFilter === "all" ? "active" : ""}" data-pf="all">全部 (${peerObj.total || 0})</button>
            <button class="seg-btn ${STATE.peerFilter === "viral" ? "active" : ""}" data-pf="viral">🔥 爆款参考 (${peerObj.viral_count || 0})</button>
            <button class="seg-btn ${STATE.peerFilter === "same_topic" ? "active" : ""}" data-pf="same_topic">🎯 同主题 (${peerObj.same_topic_count || 0})</button>
            <button class="seg-btn ${STATE.peerFilter === "queue" ? "active" : ""}" data-pf="queue">最新待外联队列 (${peerObj.queue_count || 0})</button>
          </div>
          <input class="input studio-search" id="peerSearchInp" value="${esc(STATE.peerSearch)}" placeholder="搜同行标题 / 博主昵称 / 评论关键词…" />
          <button class="btn btn-sm" id="btnCollectMoreViral">🔍 补采新爆款参考</button>
        </div>
        <div class="peer-grid">${cardsHtml}</div>
      `;
    } else if (STATE.studioView === "comments") {
      const ciHtml = commentInsights.length
        ? commentInsights
            .map(
              (c) => `
            <div class="peer-card same_topic">
              <div class="peer-card-head">
                <span class="tag ${c.status === "待回复热点" ? "danger" : "info"}">${esc(c.status)}</span>
                <span class="card-sub">${esc(c.at || "近期")}</span>
              </div>
              <div class="peer-title">“${esc(c.comment)}”</div>
              <div class="card-sub">提问者：@${esc(c.author)}${c.note_title ? " · 原帖：" + esc(c.note_title) : ""}</div>
              <div class="peer-foot">
                <span class="card-sub">评论区真实痛点</span>
                <button class="btn btn-sm btn-primary" data-ci-convert="${esc(c.id)}">✨ 转成新选题</button>
              </div>
            </div>
          `
            )
            .join("")
        : '<div class="card"><div class="empty-state">暂无评论区提问记录</div></div>';
      bodyHtml = `
        <div class="card" style="margin-bottom:12px;padding:12px 14px">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap">
            <div>
              <strong>💬 评论区原生痛点灵感（${commentInsights.length} 条）</strong>
              <span class="card-sub" style="margin-left:8px">来自真实读者在自家笔记下的追问，这类选题收藏与转粉率最高</span>
            </div>
            <button class="btn btn-sm btn-primary" id="btnBrainstormFromComments">✨ 让 AI 从这些提问批量脑暴选题</button>
          </div>
        </div>
        <div class="peer-grid">${ciHtml}</div>
      `;
    }

    root.innerHTML = `
      <section class="grid-4" style="margin-bottom:14px">
        <div class="kpi-card">
          <div class="kpi-head"><span>选题库总盘</span><span class="tag ${sum.producing ? "warn" : "info"}">${sum.producing ? `${sum.producing} 制作中` : "实时联动"}</span></div>
          <div class="kpi-val">${fmtNum(sum.total || 0)}</div>
          <div class="kpi-sub">图文 ${sum.image_count || 0} · 视频 ${sum.video_count || 0} · 待产 ${(sum.approved || 0) + (sum.idea || 0)}</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-head"><span>质检通过 / 待补</span><span class="tag ok">V01-V10</span></div>
          <div class="kpi-val" style="color:var(--ok)">${fmtNum(sum.qc_pass || 0)}</div>
          <div class="kpi-sub">待补或未过 ${sum.qc_warn_or_fail || 0} · 质检待发 ${sum.ready || 0}</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-head"><span>已挂定时 / 已发布</span><span class="tag purple">排期同步</span></div>
          <div class="kpi-val">${fmtNum(sum.scheduled || 0)} <span style="font-size:14px;color:var(--text-3);font-weight:500">/ ${fmtNum(sum.published || 0)} 已发</span></div>
          <div class="kpi-sub">未排期选题 ${sum.unscheduled || 0} 条待填入空位</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-head"><span>同行爆款 & 痛点参考</span><span class="tag danger">双池外联</span></div>
          <div class="kpi-val" style="color:var(--brand)">${fmtNum(sum.peer_viral_count || 0)} <span style="font-size:14px;color:var(--text-3);font-weight:500">爆款</span></div>
          <div class="kpi-sub">同行参考共 ${sum.peer_total || 0} 条 · 评论痛点 ${sum.comment_insights_count || 0} 条</div>
        </div>
      </section>

      <div class="studio-subbar">
        <div class="seg-group">
          <button class="seg-btn ${STATE.studioView === "topics" ? "active" : ""}" data-sv="topics">📋 选题库管理 (${sum.total || 0})</button>
          <button class="seg-btn ${STATE.studioView === "brainstorm" ? "active" : ""}" data-sv="brainstorm">✨ 脑暴新选题</button>
          <button class="seg-btn ${STATE.studioView === "peers" ? "active" : ""}" data-sv="peers">🔥 同行爆款参考 (${peerObj.total || 0})</button>
          <button class="seg-btn ${STATE.studioView === "comments" ? "active" : ""}" data-sv="comments">💬 评论区痛点 (${commentInsights.length})</button>
        </div>
        <div style="display:flex;gap:8px">
          <button class="btn btn-sm" id="btnStudioGotoBrainstorm">✨ AI 脑暴</button>
          <button class="btn btn-sm btn-primary" id="btnStudioNewTopic">＋ 新建选题</button>
        </div>
      </div>

      ${bodyHtml}
    `;

    // ---- 绑定事件 ----
    root.querySelectorAll("[data-sv]").forEach((b) =>
      b.addEventListener("click", () => {
        STATE.studioView = b.getAttribute("data-sv");
        renderStudio(root);
      })
    );
    document.getElementById("btnStudioNewTopic").addEventListener("click", () => openTopicModal());
    document.getElementById("btnStudioGotoBrainstorm").addEventListener("click", () => {
      STATE.studioView = "brainstorm";
      renderStudio(root);
    });

    if (STATE.studioView === "topics") {
      const sInp = document.getElementById("studioSearchInp");
      if (sInp) {
        sInp.addEventListener("input", () => {
          STATE.studioSearch = sInp.value;
          renderStudio(root);
          const next = document.getElementById("studioSearchInp");
          if (next) { next.focus(); next.setSelectionRange(next.value.length, next.value.length); }
        });
      }
      const bindSel = (id, key) => {
        const el = document.getElementById(id);
        if (el) el.addEventListener("change", () => { STATE[key] = el.value; renderStudio(root); });
      };
      bindSel("studioKindSel", "studioKind");
      bindSel("studioPillarSel", "studioPillar");
      bindSel("studioStageSel", "studioStage");
      bindSel("studioQcSel", "studioQc");
      bindSel("studioSchedSel", "studioSched");

      const byId = Object.fromEntries(allTopics.map((t) => [t.id, t]));
      root.querySelectorAll("[data-edit-tid]").forEach((b) =>
        b.addEventListener("click", () => openTopicModal(byId[b.getAttribute("data-edit-tid")]))
      );
      root.querySelectorAll("[data-publish-tid]").forEach((b) =>
        b.addEventListener("click", () => {
          const t = byId[b.getAttribute("data-publish-tid")];
          if (t) {
            openPublishModal({
              topic_id: t.id,
              package: t.package,
              kind: t.kind,
              title: t.title,
              scheduled_date: t.scheduled_date,
              scheduled_time: t.scheduled_time,
            });
          }
        })
      );
      root.querySelectorAll("[data-produce-tid]").forEach((b) =>
        b.addEventListener("click", () => {
          const t = byId[b.getAttribute("data-produce-tid")];
          if (t) triggerProduceTopic(t);
        })
      );
      root.querySelectorAll("[data-check-tid]").forEach((b) =>
        b.addEventListener("click", () => {
          const t = byId[b.getAttribute("data-check-tid")];
          if (t) triggerCheckTopic(t);
        })
      );
      root.querySelectorAll("[data-pkg-open]").forEach((b) =>
        b.addEventListener("click", () => {
          const raw = b.getAttribute("data-pkg-open") || "";
          const [tid, pkgPath] = raw.includes("|") ? raw.split("|", 2) : ["", raw];
          openPackageDrawer(pkgPath, byId[tid] || null);
        })
      );
      root.querySelectorAll("[data-open-inbox-live]").forEach((el) =>
        el.addEventListener("click", () => {
          renderInboxDrawer();
          openDrawer("inbox");
        })
      );
    } else if (STATE.studioView === "brainstorm") {
      root.querySelectorAll("[data-bs-mode]").forEach((b) =>
        b.addEventListener("click", () => {
          STATE.bsMode = b.getAttribute("data-bs-mode");
          renderStudio(root);
        })
      );
      document.getElementById("bsKindSel").addEventListener("change", (e) => { STATE.bsKind = e.target.value; });
      document.getElementById("bsPillarSel").addEventListener("change", (e) => { STATE.bsPillar = e.target.value; });
      document.getElementById("btnRunBrainstorm").addEventListener("click", () => {
        const kw = (document.getElementById("bsKeywordInp").value || "").trim();
        triggerBrainstorm(STATE.bsMode, STATE.bsKind, STATE.bsPillar, kw);
      });
      document.getElementById("btnQuickNewTopic").addEventListener("click", () => openTopicModal());
    } else if (STATE.studioView === "peers") {
      root.querySelectorAll("[data-pf]").forEach((b) =>
        b.addEventListener("click", () => {
          STATE.peerFilter = b.getAttribute("data-pf");
          renderStudio(root);
        })
      );
      const pInp = document.getElementById("peerSearchInp");
      if (pInp) {
        pInp.addEventListener("input", () => {
          STATE.peerSearch = pInp.value;
          renderStudio(root);
          const next = document.getElementById("peerSearchInp");
          if (next) { next.focus(); next.setSelectionRange(next.value.length, next.value.length); }
        });
      }
      document.getElementById("btnCollectMoreViral").addEventListener("click", () => runAtomicAction("collect_viral_candidates"));
      const peerById = Object.fromEntries((peerObj.items || []).map((p) => [p.ref_id, p]));
      root.querySelectorAll("[data-peer-convert]").forEach((b) =>
        b.addEventListener("click", () => {
          const p = peerById[b.getAttribute("data-peer-convert")];
          if (!p) return;
          openTopicModal(
            {
              title: "",
              kind: "image",
              scene: p.kind === "viral" ? "同行爆款借壳" : "同主题深挖",
              stage: "idea",
              priority: p.likes >= 2000 ? "high" : "normal",
              source_type: "peer_viral",
              source_ref: `同行${p.kind === "viral" ? "爆款" : "同题"} @${p.author}（${p.likes ? fmtNum(p.likes) + "赞" : "已互动"}）`,
              source_url: p.url || "",
              hook: `对标原帖：${p.title}\n拆解切入：保留高共鸣结构，换用我方账号垂类实操清单。`,
            },
            `✨ 借壳转选题 ← @${p.author}`
          );
        })
      );
    } else if (STATE.studioView === "comments") {
      document.getElementById("btnBrainstormFromComments").addEventListener("click", () => {
        triggerBrainstorm("comments", "图文+视频混合", "", "基于评论区真实读者提问批量生成高转化选题");
      });
      const ciById = Object.fromEntries(commentInsights.map((c) => [c.id, c]));
      root.querySelectorAll("[data-ci-convert]").forEach((b) =>
        b.addEventListener("click", () => {
          const c = ciById[b.getAttribute("data-ci-convert")];
          if (!c) return;
          openTopicModal(
            {
              title: "",
              kind: "image",
              scene: "评论区痛点",
              stage: "approved",
              priority: "high",
              source_type: "comment_insight",
              source_ref: `评论提问 @${c.author}`,
              hook: `读者原话：${c.comment}`,
            },
            `💬 评论痛点转选题 ← @${c.author}`
          );
        })
      );
    }
  }

  /* ===== TAB: 每日时间线（06:30 起，左=全部动作及结果，右=账号实时动态） ===== */
  async function loadTimelineDate(dateStr) {
    STATE.timelineDate = dateStr;
    if (STATE.data && dateStr === STATE.data.meta.today) {
      STATE.timelineCache = null;
      renderActiveTab();
      return;
    }
    try {
      const res = await fetch("/api/timeline?date=" + encodeURIComponent(dateStr), { cache: "no-store" });
      const j = await res.json();
      if (!j.ok) throw new Error(j.error || "加载失败");
      STATE.timelineCache = j.data;
      renderActiveTab();
    } catch (err) {
      toast("加载日期时间线失败：" + err.message, "err");
    }
  }

  function renderTimeline(root) {
    const today = STATE.data.meta.today;
    const activeDate = STATE.timelineDate || today;
    const tl = activeDate === today || !STATE.timelineCache ? STATE.data.timeline : STATE.timelineCache;
    if (!tl) {
      root.innerHTML = '<div class="card"><div class="empty-state">暂无时间线数据</div></div>';
      return;
    }

    const sum = tl.summary || {};
    const allEvs = tl.events || [];
    const filterFn = (e) => {
      if (STATE.timelineFilter === "scheduled") return e.side === "action" && e.trigger === "定时";
      if (STATE.timelineFilter === "manual") return e.side === "action" && e.trigger === "手动";
      if (STATE.timelineFilter === "signal") return e.side === "signal";
      if (STATE.timelineFilter === "no_skip") return e.status !== "skipped";
      return true;
    };

    const earlyEvs = allEvs.filter((e) => e.is_early && filterFn(e));
    const mainEvs = allEvs.filter((e) => !e.is_early && filterFn(e));

    const renderActionCard = (e) => {
      const trigCls = e.trigger === "手动" ? "purple" : "info";
      const stMap = {
        success: ["成功", "ok"],
        running: ["执行中", "info"],
        skipped: ["跳过", ""],
        failed: ["失败", "danger"],
        planned: ["待执行", "warn"],
      };
      const [stTxt, stCls] = stMap[e.status] || [e.status || "", ""];
      const resCls = e.status === "failed" ? "err" : e.status === "success" ? "ok" : "";
      return `
        <div class="tl-card action ${e.trigger === "手动" ? "manual" : ""} ${esc(e.status)}">
          <div class="tl-card-head">
            <div style="display:flex;align-items:center;gap:5px;flex-wrap:wrap">
              <span class="tag tl-side-mobile-tag info">我方动作</span>
              ${e.trigger ? `<span class="tag ${trigCls}">${esc(e.trigger)}</span>` : ""}
              <span class="tag ${stCls}">${esc(stTxt)}</span>
              ${(e.badges || []).slice(0, 2).map((b) => `<span class="tag">${esc(b)}</span>`).join("")}
            </div>
          </div>
          <div class="tl-card-title">${esc(e.title)}</div>
          ${e.detail ? `<div class="tl-card-detail">${esc(e.detail)}</div>` : ""}
          ${e.result ? `<div class="tl-card-result ${resCls}">${esc(e.result)}</div>` : ""}
          ${
            e.slug || e.url
              ? `<div class="tl-card-foot">
                  <span></span>
                  <div style="display:flex;gap:6px">
                    ${e.slug ? `<button class="btn btn-sm" data-tl-pkg="${esc(e.slug)}">透视发布包</button>` : ""}
                    ${e.url ? `<a class="btn btn-sm btn-ghost" href="${esc(e.url)}" target="_blank" rel="noopener">原帖↗</a>` : ""}
                  </div>
                </div>`
              : ""
          }
        </div>
      `;
    };

    const renderSignalCard = (e) => {
      const catTagMap = {
        fans: ["🎉 新增粉丝", "brand"],
        faved: ["♥ 点赞/收藏", "warn"],
        comment: ["💬 新留言", "danger"],
        milestone: ["🏆 里程碑", "warn"],
        views: ["👁 浏览/访客", "info"],
      };
      const [cTxt, cCls] = catTagMap[e.category] || ["账号动态", "info"];
      return `
        <div class="tl-card signal ${esc(e.category)}">
          <div class="tl-card-head">
            <div style="display:flex;align-items:center;gap:5px;flex-wrap:wrap">
              <span class="tag tl-side-mobile-tag brand">账号动态</span>
              <span class="tag ${cCls}">${esc(cTxt)}</span>
              ${(e.badges || []).map((b) => `<span class="tag ${e.category === "fans" ? "brand" : ""}">${esc(b)}</span>`).join("")}
            </div>
          </div>
          <div class="tl-card-title">${esc(e.title)}</div>
          ${e.detail ? `<div class="tl-card-detail">${esc(e.detail)}</div>` : ""}
          ${e.result ? `<div class="tl-card-result ${e.status === "alert" ? "err" : ""}">${esc(e.result)}</div>` : ""}
          ${
            e.category === "comment"
              ? `<div class="tl-card-foot">
                  <span></span>
                  <button class="btn btn-sm btn-primary" data-tl-reply="${esc(e.title.replace("新收到有效提问：@", ""))}" data-tl-text="${esc(e.detail)}">⚡ 立即下发回复</button>
                </div>`
              : ""
          }
        </div>
      `;
    };

    const renderRow = (e) => {
      const chipCls =
        e.side === "signal"
          ? e.category === "fans"
            ? "fans"
            : "signal"
          : e.status === "planned"
          ? "planned"
          : "action";
      return `
        <div class="tl-row">
          <div class="tl-col-left">${e.side === "action" ? renderActionCard(e) : ""}</div>
          <div class="tl-mid">
            <span class="tl-time-chip ${chipCls}">${esc(e.time)}</span>
          </div>
          <div class="tl-col-right">${e.side === "signal" ? renderSignalCard(e) : ""}</div>
        </div>
      `;
    };

    // 在今天主时间线里自动插入「当前时刻 NOW」红线
    let mainRowsHtml = "";
    let nowInserted = false;
    const nowMarkerHtml = `
      <div class="tl-marker">
        <span class="tl-marker-pill now"><span class="live-dot" style="background:#fff"></span>当前时刻 ${esc(tl.now_hm)} · 以下为今日后续待执行排期与班次</span>
      </div>
    `;

    for (const e of mainEvs) {
      if (tl.is_today && !nowInserted && e.minute > tl.now_minute) {
        mainRowsHtml += nowMarkerHtml;
        nowInserted = true;
      }
      mainRowsHtml += renderRow(e);
    }
    if (tl.is_today && !nowInserted) {
      mainRowsHtml += `
        <div class="tl-marker">
          <span class="tl-marker-pill now"><span class="live-dot" style="background:#fff"></span>当前时刻 ${esc(tl.now_hm)} · 实时同步中</span>
        </div>
      `;
    }

    const dates = tl.available_dates || [today];

    root.innerHTML = `
      <!-- 当日双侧汇总 KPI -->
      <section class="grid-4">
        <div class="kpi-tile">
          <div class="kpi-label"><span>06:30 起我方动作</span><span class="tag info">左翼</span></div>
          <div class="kpi-value num">${sum.actions_total ?? 0} 项</div>
          <div class="card-sub">定时 ${sum.actions_scheduled ?? 0} · 手动 ${sum.actions_manual ?? 0} · 成功 ${sum.actions_success ?? 0}</div>
        </div>
        <div class="kpi-tile">
          <div class="kpi-label"><span>新增粉丝（06:30起 / 全天）</span><span class="tag brand">右翼</span></div>
          <div class="kpi-value num" style="color:var(--brand)">+${sum.fans_gain_since_0630 ?? 0} <span class="card-sub" style="font-size:13px">/ 全天 +${sum.fans_gain_all_day ?? 0}</span></div>
          <div class="card-sub">来自 30 分钟实时采样差分</div>
        </div>
        <div class="kpi-tile">
          <div class="kpi-label"><span>新增赞藏（06:30起 / 全天）</span><span class="tag warn">右翼</span></div>
          <div class="kpi-value num">+${sum.faved_gain_since_0630 ?? 0} <span class="card-sub" style="font-size:13px">/ 全天 +${sum.faved_gain_all_day ?? 0}</span></div>
          <div class="card-sub">点赞 + 收藏累计实时增量</div>
        </div>
        <div class="kpi-tile">
          <div class="kpi-label"><span>评论互动动态</span></div>
          <div class="kpi-value num">已回 ${sum.replied_today ?? 0} 人</div>
          <div class="card-sub">当日未回新提问：<strong>${sum.new_comments ?? 0}</strong> 条 · 深夜前序 ${sum.early_count ?? 0} 条</div>
        </div>
      </section>

      <!-- 日期切换与筛选工具栏 -->
      <section class="card">
        <div class="toolbar">
          <div class="seg-group">
            ${dates
              .map(
                (dt, idx) => `<button class="seg-btn ${dt === activeDate ? "active" : ""}" data-tl-date="${dt}">${idx === 0 ? "今天 " : idx === 1 ? "昨天 " : ""}${dt.slice(5)}</button>`
              )
              .join("")}
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
            <div class="seg-group">
              <button class="seg-btn ${STATE.timelineFilter === "all" ? "active" : ""}" data-tl-f="all">全部</button>
              <button class="seg-btn ${STATE.timelineFilter === "no_skip" ? "active" : ""}" data-tl-f="no_skip">隐去跳过</button>
              <button class="seg-btn ${STATE.timelineFilter === "scheduled" ? "active" : ""}" data-tl-f="scheduled">只看定时</button>
              <button class="seg-btn ${STATE.timelineFilter === "manual" ? "active" : ""}" data-tl-f="manual">只看手动</button>
              <button class="seg-btn ${STATE.timelineFilter === "signal" ? "active" : ""}" data-tl-f="signal">只看账号动态</button>
            </div>
            ${
              sum.early_count > 0
                ? `<button class="btn btn-sm" id="btnToggleEarly">${STATE.timelineShowEarly ? "收起" : "展开"} 00:00–06:30 深夜段 (${sum.early_count})</button>`
                : ""
            }
          </div>
        </div>

        <!-- 双翼列头 -->
        <div class="tl-header-bar">
          <div class="tl-header-left">◀ 我方全部动作（定时 + 手动 + 执行结果）</div>
          <div class="tl-header-mid">时间轴</div>
          <div class="tl-header-right">账号实时动态（涨粉 · 赞藏 · 留言 · 里程碑）▶</div>
        </div>

        <!-- 纵向时间轴主体 -->
        <div class="tl-wrap">
          <div class="tl-spine"></div>

          ${
            STATE.timelineShowEarly && earlyEvs.length
              ? `
            <div class="tl-marker"><span class="tl-marker-pill">🌙 00:00–06:30 深夜尾峰与静默段（${earlyEvs.length} 条）</span></div>
            ${earlyEvs.map(renderRow).join("")}
          `
              : ""
          }

          <div class="tl-marker">
            <span class="tl-marker-pill start">🌅 06:30 今日开盘（出静默窗 · ${esc(tl.date)}）</span>
          </div>

          ${
            mainRowsHtml ||
            '<div class="tl-marker"><span class="tl-marker-pill">当前筛选条件下 06:30 起暂无事件</span></div>'
          }
        </div>
      </section>
    `;

    root.querySelectorAll("[data-tl-date]").forEach((b) =>
      b.addEventListener("click", () => loadTimelineDate(b.getAttribute("data-tl-date")))
    );
    root.querySelectorAll("[data-tl-f]").forEach((b) =>
      b.addEventListener("click", () => {
        STATE.timelineFilter = b.getAttribute("data-tl-f");
        renderTimeline(root);
      })
    );
    const earlyBtn = document.getElementById("btnToggleEarly");
    if (earlyBtn) {
      earlyBtn.addEventListener("click", () => {
        STATE.timelineShowEarly = !STATE.timelineShowEarly;
        renderTimeline(root);
      });
    }
    root.querySelectorAll("[data-tl-pkg]").forEach((b) =>
      b.addEventListener("click", () => openPackageDrawer(b.getAttribute("data-tl-pkg")))
    );
    root.querySelectorAll("[data-tl-reply]").forEach((b) =>
      b.addEventListener("click", () => {
        runAtomicAction("reply_one_comment", {
          target_name: b.getAttribute("data-tl-reply") || "",
          target_text: b.getAttribute("data-tl-text") || "",
        });
      })
    );
  }

  /* ===== TAB 4: 发布排期 ===== */
  function renderSchedule(root) {
    const d = STATE.data;
    const sch = d.schedule;
    const today = d.meta.today;
    const conflictDates = new Set((sch.conflicts || []).map((c) => c.date));

    const conflictBanner = sch.conflicts.length
      ? `
        <div class="alert-row critical">
          <div style="flex:1">
            <div class="alert-title">⚠️ 检测到 ${sch.conflicts.length} 天排期冲突（双图文 / 可能超单日 2 条上限）</div>
            ${sch.conflicts
              .map(
                (c) => `
              <div class="alert-detail" style="margin-top:4px">
                <strong>${esc(c.date)}</strong>：${esc(c.reasons.join("；"))}
                （${c.items.map((x) => `${x.time} ${x.kind === "video" ? "视频" : "图文"}《${esc(x.title)}》`).join(" / ")}）
              </div>`
              )
              .join("")}
          </div>
        </div>
      `
      : "";

    const pillarHtml = (sch.pillar_summary || [])
      .map((p) => {
        const gapCls = p.gap_pt < -8 ? "danger" : p.gap_pt < -3 ? "warn" : "ok";
        return `
          <div class="kpi-tile" style="padding:11px 13px">
            <div class="kpi-label"><span>${esc(p.name)}</span><span class="tag ${gapCls}">${p.gap_pt >= 0 ? "+" : ""}${p.gap_pt}pt</span></div>
            <div style="display:flex;align-items:baseline;justify-content:space-between">
              <strong style="font-size:18px" class="num">${(p.actual_ratio * 100).toFixed(1)}%</strong>
              <span class="card-sub">目标 ${(p.target_ratio * 100).toFixed(0)}% · ${p.count} 条</span>
            </div>
            <div class="progress-track" style="height:5px"><div class="progress-fill ${gapCls === "ok" ? "ok" : gapCls === "warn" ? "warn" : ""}" style="width:${Math.min(100, p.actual_ratio * 100)}%"></div></div>
          </div>
        `;
      })
      .join("");

    const [yy, mm] = (STATE.scheduleMonth || today.slice(0, 7)).split("-").map(Number);
    const firstDay = new Date(yy, mm - 1, 1);
    const startOffset = (firstDay.getDay() + 6) % 7;
    const startDate = new Date(yy, mm - 1, 1 - startOffset);
    const cells = [];
    for (let i = 0; i < 42; i++) {
      const cur = new Date(startDate.getFullYear(), startDate.getMonth(), startDate.getDate() + i);
      const iso = `${cur.getFullYear()}-${String(cur.getMonth() + 1).padStart(2, "0")}-${String(cur.getDate()).padStart(2, "0")}`;
      const dayItems = sch.by_date[iso] || [];
      const isCurMonth = cur.getMonth() === mm - 1;
      const isToday = iso === today;
      const isConflict = conflictDates.has(iso);
      const isSel = STATE.selectedDate === iso;
      cells.push(`
        <div class="cal-cell ${isCurMonth ? "" : "other-month"} ${isToday ? "is-today" : ""} ${isConflict ? "has-conflict" : ""} ${isSel ? "selected" : ""}" data-cal-date="${iso}">
          <div class="cal-day-num">
            <span>${cur.getDate()}${isToday ? ' <span style="color:var(--brand);font-size:10.5px">今</span>' : ""}</span>
            ${isConflict ? '<span class="tag danger" style="padding:0 5px;font-size:10px">冲突</span>' : ""}
          </div>
          ${dayItems
            .map(
              (it) => `
            <div class="cal-item ${esc(it.status)}" data-item-slug="${esc(it.slug || "")}" data-item-id="${esc(it.id)}" title="${esc(it.time + " " + it.title)}">
              ${it.kind === "video" ? "▶" : "▤"} ${esc(it.time)} ${esc(it.title)}
            </div>
          `
            )
            .join("")}
        </div>
      `);
    }

    let filtered = sch.items.slice();
    if (STATE.selectedDate) filtered = filtered.filter((x) => x.date === STATE.selectedDate);
    else if (STATE.scheduleFilter === "upcoming") filtered = filtered.filter((x) => x.date >= today);
    else if (STATE.scheduleFilter === "scheduled") filtered = filtered.filter((x) => x.status === "scheduled");
    else if (STATE.scheduleFilter === "to_produce") filtered = filtered.filter((x) => x.status === "to_produce");
    else if (STATE.scheduleFilter === "conflict") filtered = filtered.filter((x) => conflictDates.has(x.date));

    const listRows = filtered.length
      ? filtered
          .map((it) => {
            const p = it.package || {};
            const readyBadge = !it.slug
              ? '<span class="tag warn">无包</span>'
              : p.ready
              ? `<span class="tag ok">✓ 过检${p.visual_decision === "pass" ? ` (${p.visual_passed}/${p.visual_total})` : ""}</span>`
              : `<span class="tag danger" title="${esc((p.issues || []).join("；"))}">✗ ${esc((p.issues || [])[0] || "未就绪")}</span>`;
            return `
              <tr>
                <td class="num" style="white-space:nowrap"><strong>${esc(it.date)}</strong><div class="card-sub">${esc(it.time)}</div></td>
                <td><span class="tag ${it.kind === "video" ? "purple" : "brand"}">${it.kind === "video" ? "视频" : "图文"}</span></td>
                <td style="max-width:340px">
                  <div style="font-weight:600">${esc(it.title)}</div>
                  <div class="card-sub">${esc(it.pillar)}${it.note_id ? ` · noteId ${esc(it.note_id.slice(0, 10))}…` : ""}${it.slug ? ` · ${esc(it.slug.replace("publish/", ""))}` : ""}</div>
                </td>
                <td>${statusTag(it.status)}</td>
                <td>${readyBadge}</td>
                <td style="white-space:nowrap">
                  <div style="display:flex;gap:5px">
                    ${
                      it.slug && it.status !== "published" && it.status !== "scheduled"
                        ? `<button class="btn btn-sm btn-primary" data-sch-pub="${esc(it.id)}">📤 上线</button>`
                        : ""
                    }
                    ${it.slug ? `<button class="btn btn-sm" data-inspect-pkg="${esc(it.slug)}" data-item-id="${esc(it.id)}">透视包</button>` : '<span class="card-sub">—</span>'}
                  </div>
                </td>
              </tr>
            `;
          })
          .join("")
      : '<tr><td colspan="6"><div class="empty-state">无排期条目</div></td></tr>';

    root.innerHTML = `
      ${conflictBanner}
      <section class="grid-4">${pillarHtml}</section>
      <section class="card">
        <div class="toolbar">
          <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
            <div class="seg-group">
              <button class="seg-btn ${STATE.scheduleView === "calendar" ? "active" : ""}" data-sv="calendar">月历视图</button>
              <button class="seg-btn ${STATE.scheduleView === "list" ? "active" : ""}" data-sv="list">列表视图</button>
            </div>
            ${
              STATE.scheduleView === "calendar"
                ? `<div style="display:flex;align-items:center;gap:6px">
                    <button class="btn btn-sm" id="btnPrevMonth">‹</button>
                    <strong class="num" style="min-width:74px;text-align:center">${yy}-${String(mm).padStart(2, "0")}</strong>
                    <button class="btn btn-sm" id="btnNextMonth">›</button>
                  </div>`
                : ""
            }
            <button class="btn btn-sm" data-sch-atomic="preflight_today">⚡ 盘前自检</button>
            <button class="btn btn-sm" data-sch-atomic="refresh_profile_notes">↻ 刷前台已发</button>
          </div>
          <div class="seg-group">
            <button class="seg-btn ${!STATE.selectedDate && STATE.scheduleFilter === "upcoming" ? "active" : ""}" data-sf="upcoming">今日及未来 (${sch.upcoming.length})</button>
            <button class="seg-btn ${!STATE.selectedDate && STATE.scheduleFilter === "scheduled" ? "active" : ""}" data-sf="scheduled">已挂定时 (${sch.counts.scheduled})</button>
            <button class="seg-btn ${!STATE.selectedDate && STATE.scheduleFilter === "to_produce" ? "active" : ""}" data-sf="to_produce">待生产 (${sch.counts.to_produce})</button>
            <button class="seg-btn ${!STATE.selectedDate && STATE.scheduleFilter === "conflict" ? "active" : ""}" data-sf="conflict">冲突日 (${sch.counts.conflicts})</button>
            <button class="seg-btn ${!STATE.selectedDate && STATE.scheduleFilter === "all" ? "active" : ""}" data-sf="all">全部 (${sch.counts.total})</button>
          </div>
        </div>
        ${
          STATE.scheduleView === "calendar"
            ? `<div class="cal-grid" style="margin-bottom:14px">${["周一", "周二", "周三", "周四", "周五", "周六", "周日"].map((w) => `<div class="cal-dow">${w}</div>`).join("")}${cells.join("")}</div>`
            : ""
        }
        <div style="display:flex;justify-content:space-between;align-items:center;margin:10px 0 8px">
          <strong style="font-size:13.5px">${STATE.selectedDate ? `已选中：${STATE.selectedDate}（${filtered.length} 条）` : `排期明细（${filtered.length} 条）`}</strong>
          ${STATE.selectedDate ? '<button class="btn btn-sm btn-ghost" id="btnClearDate">清除日期筛选</button>' : ""}
        </div>
        <div class="table-wrap">
          <table>
            <thead><tr><th>日期 / 时间</th><th>形式</th><th>标题 / 支柱 / 发布包</th><th>状态</th><th>发布包门禁</th><th>操作</th></tr></thead>
            <tbody>${listRows}</tbody>
          </table>
        </div>
      </section>
    `;

    root.querySelectorAll("[data-sch-atomic]").forEach((b) => b.addEventListener("click", () => runAtomicAction(b.getAttribute("data-sch-atomic"))));
    root.querySelectorAll("[data-sv]").forEach((b) => b.addEventListener("click", () => { STATE.scheduleView = b.getAttribute("data-sv"); renderSchedule(root); }));
    root.querySelectorAll("[data-sf]").forEach((b) => b.addEventListener("click", () => { STATE.selectedDate = null; STATE.scheduleFilter = b.getAttribute("data-sf"); renderSchedule(root); }));
    const prevBtn = document.getElementById("btnPrevMonth");
    const nextBtn = document.getElementById("btnNextMonth");
    if (prevBtn) prevBtn.addEventListener("click", () => { const dt = new Date(yy, mm - 2, 1); STATE.scheduleMonth = `${dt.getFullYear()}-${String(dt.getMonth() + 1).padStart(2, "0")}`; renderSchedule(root); });
    if (nextBtn) nextBtn.addEventListener("click", () => { const dt = new Date(yy, mm, 1); STATE.scheduleMonth = `${dt.getFullYear()}-${String(dt.getMonth() + 1).padStart(2, "0")}`; renderSchedule(root); });
    const clr = document.getElementById("btnClearDate");
    if (clr) clr.addEventListener("click", () => { STATE.selectedDate = null; renderSchedule(root); });
    root.querySelectorAll("[data-cal-date]").forEach((cell) =>
      cell.addEventListener("click", (ev) => {
        const itemEl = ev.target.closest("[data-item-slug]");
        if (itemEl && itemEl.getAttribute("data-item-slug")) {
          ev.stopPropagation();
          const itemObj = sch.items.find((x) => x.id === itemEl.getAttribute("data-item-id"));
          openPackageDrawer(itemEl.getAttribute("data-item-slug"), itemObj);
          return;
        }
        const dt = cell.getAttribute("data-cal-date");
        STATE.selectedDate = STATE.selectedDate === dt ? null : dt;
        renderSchedule(root);
      })
    );
    root.querySelectorAll("[data-inspect-pkg]").forEach((b) =>
      b.addEventListener("click", () => {
        const itemObj = sch.items.find((x) => x.id === b.getAttribute("data-item-id"));
        openPackageDrawer(b.getAttribute("data-inspect-pkg"), itemObj);
      })
    );
    root.querySelectorAll("[data-sch-pub]").forEach((b) =>
      b.addEventListener("click", () => {
        const it = sch.items.find((x) => x.id === b.getAttribute("data-sch-pub"));
        if (it && it.slug) {
          openPublishModal({
            topic_id: it.topic_id || "",
            package: it.slug,
            kind: it.kind,
            title: it.title,
            scheduled_date: it.date,
            scheduled_time: it.time,
          });
        }
      })
    );
  }

  /* ===== TAB 5: 数据分析 ===== */
  function renderAnalytics(root) {
    const d = STATE.data;
    const acc = d.account;
    const der = acc.derived || {};
    const reviews = d.weekly_reviews || [];
    const curRev = reviews[STATE.reviewIdx] || null;

    const funnelStages = [
      { label: "7日曝光", val: acc.period_exposure || 0, rate: "100%", color: "#64748b" },
      { label: "7日观看", val: acc.period_views || 0, rate: fmtPct(acc.period_cover_ctr, 1) + " CTR", color: "#2563eb" },
      { label: "赞+藏+评+转", val: (acc.period_likes || 0) + (acc.period_collects || 0) + (acc.period_comments || 0) + (acc.period_shares || 0), rate: fmtPct(der.collect_rate, 2) + " 收藏率", color: "#7c3aed" },
      { label: "主页访客", val: acc.period_profile_visits || 0, rate: (der.profile_visits_per_100_views ?? "—") + "% 访客率", color: "#d97706" },
      { label: "净涨粉", val: acc.period_net_follows || 0, rate: (der.follows_per_100_views ?? "—") + "/百观", color: "#e11d48" },
    ];
    const maxF = Math.max(1, funnelStages[0].val);
    const funnelHtml = funnelStages
      .map((s, idx) => {
        const w = idx === 0 ? 100 : Math.max(12, Math.round((Math.log10(Math.max(1, s.val) + 1) / Math.log10(maxF + 1)) * 100));
        return `
          <div class="funnel-row">
            <div style="font-size:12.5px;font-weight:600;color:var(--text-2)">${esc(s.label)}</div>
            <div class="funnel-bar-bg"><div class="funnel-bar-val num" style="width:${w}%;background:${s.color}">${fmtNum(s.val)}</div></div>
            <div class="card-sub num" style="text-align:right">${esc(s.rate)}</div>
          </div>
        `;
      })
      .join("");

    const dims = d.dimensions || [];
    const dimsHtml = dims.length
      ? dims
          .map((dm) => {
            const st = dm.status || "none";
            const stMap = { green: ["达标", "ok"], amber: ["偏低", "warn"], red: ["告急", "danger"], none: ["描述/缺数", ""] };
            const [stLbl, stCls] = stMap[st] || [st, ""];
            return `
              <div class="dim-card ${st}">
                <div style="display:flex;align-items:center;justify-content:space-between;gap:6px">
                  <strong style="font-size:13px">${esc(dm.id || "")}. ${esc(dm.name || "")}</strong>
                  <span class="tag ${stCls}">${esc(stLbl)}</span>
                </div>
                <div style="font-size:12.5px;color:var(--text-2)">${esc(dm.note || dm.summary || "未取到")}</div>
                <div class="card-sub">可用性：${esc(dm.availability || "—")}${dm.n != null ? ` · n=${dm.n}` : ""}</div>
              </div>
            `;
          })
          .join("")
      : '<div class="empty-state">暂无 14 维诊断数据</div>';

    root.innerHTML = `
      <section class="grid-asym">
        <div class="card">
          <div class="card-head">
            <div><h2 class="card-title">21 天核心曲线</h2><div class="card-sub">实时采集点，切换指标查看目标线</div></div>
            <div class="seg-group">
              <button class="seg-btn ${STATE.analyticsMetric === "fans" ? "active" : ""}" data-am="fans">总粉丝</button>
              <button class="seg-btn ${STATE.analyticsMetric === "df" ? "active" : ""}" data-am="df">日净涨粉</button>
              <button class="seg-btn ${STATE.analyticsMetric === "visits_7d" ? "active" : ""}" data-am="visits_7d">7日访客</button>
              <button class="seg-btn ${STATE.analyticsMetric === "dfav" ? "active" : ""}" data-am="dfav">日增赞藏</button>
            </div>
          </div>
          <div id="anMainChart"></div>
        </div>
        <div class="card">
          <div class="card-head"><div><h2 class="card-title">近 7 日转化漏斗</h2><div class="card-sub">${esc(acc.period_start || "—")} ~ ${esc(acc.period_end || "—")}</div></div></div>
          <div>${funnelHtml}</div>
          <div class="card-sub" style="margin-top:10px;padding-top:8px;border-top:1px solid var(--border)">
            点赞 ${fmtNum(acc.period_likes)} · 收藏 ${fmtNum(acc.period_collects)} · 评论 ${fmtNum(acc.period_comments)} · 分享 ${fmtNum(acc.period_shares)}
          </div>
        </div>
      </section>

      <section class="card">
        <div class="card-head">
          <div><h2 class="card-title">周复盘档案直读</h2><div class="card-sub">data/reports/周复盘_*.md</div></div>
          <div class="seg-group">
            ${reviews.map((r, i) => `<button class="seg-btn ${i === STATE.reviewIdx ? "active" : ""}" data-rev-idx="${i}">${esc(r.filename.replace("周复盘_", "").replace(".md", ""))}</button>`).join("")}
          </div>
        </div>
        <div class="md-reader">${curRev ? renderMarkdown(curRev.content) : '<div class="empty-state">暂无周复盘文档</div>'}</div>
      </section>

      <section class="card">
        <div class="card-head"><div><h2 class="card-title">14 维诊断矩阵</h2><div class="card-sub">历史分析基线（单篇精细字段待补采创作者中心表更新）</div></div></div>
        <div class="dim-grid">${dimsHtml}</div>
      </section>
    `;

    root.querySelectorAll("[data-am]").forEach((b) => b.addEventListener("click", () => { STATE.analyticsMetric = b.getAttribute("data-am"); renderAnalytics(root); }));
    root.querySelectorAll("[data-rev-idx]").forEach((b) => b.addEventListener("click", () => { STATE.reviewIdx = Number(b.getAttribute("data-rev-idx")); renderAnalytics(root); }));

    const cfgMap = {
      fans: { color: "#e11d48", target: 500, targetLabel: "目标 500粉", zeroBase: false },
      df: { color: "#059669", target: 8, targetLabel: "日目标 +8粉", zeroBase: true },
      visits_7d: { color: "#2563eb", target: 560, targetLabel: "周目标 560", zeroBase: true },
      dfav: { color: "#7c3aed", target: null, targetLabel: "", zeroBase: true },
    }[STATE.analyticsMetric];

    window.WBCharts.renderLineChart(document.getElementById("anMainChart"), {
      height: 240,
      data: (acc.series || []).map((x) => ({ label: x.label, date: x.date, value: x[STATE.analyticsMetric], raw: x })),
      color: cfgMap.color,
      target: cfgMap.target,
      targetLabel: cfgMap.targetLabel,
      zeroBase: cfgMap.zeroBase,
      formatTip: (pt) => `<strong>${esc(pt.date)}</strong><br/>总粉丝：${fmtNum(pt.raw.fans)}（日增 ${pt.raw.df ?? "—"}）<br/>7日访客：${fmtNum(pt.raw.visits_7d)} · 日增赞藏：${pt.raw.dfav ?? "—"}`,
    });
  }

  /* ===== TAB 6: 内容库 (129 篇) ===== */
  function renderContent(root) {
    const lib = STATE.data.content_library;
    const sum = lib.summary || {};
    let rows = (lib.notes || []).slice();
    const q = STATE.contentSearch.trim().toLowerCase();
    if (q) rows = rows.filter((r) => (r.title || "").toLowerCase().includes(q) || (r.pillar || "").toLowerCase().includes(q) || (r.note_id || "").toLowerCase().includes(q));
    if (STATE.contentTier === "hot") rows = rows.filter((r) => (r.views || 0) >= 1000);
    else if (STATE.contentTier === "mid") rows = rows.filter((r) => (r.views || 0) >= 300 && (r.views || 0) < 1000);
    else if (STATE.contentTier === "low") rows = rows.filter((r) => (r.views || 0) < 100);
    else if (STATE.contentTier === "high_col") rows = rows.filter((r) => (r.collect_rate_pct || 0) >= 3.0);

    const k = STATE.contentSortKey;
    rows.sort((a, b) => {
      const av = a[k] == null ? -1 : a[k];
      const bv = b[k] == null ? -1 : b[k];
      return STATE.contentSortAsc ? av - bv : bv - av;
    });

    const thSort = (key, label) => {
      const arrow = STATE.contentSortKey === key ? (STATE.contentSortAsc ? " ↑" : " ↓") : "";
      return `<th class="sortable td-right" data-sort="${key}">${label}${arrow}</th>`;
    };

    root.innerHTML = `
      <section class="grid-4">
        <div class="kpi-tile"><div class="kpi-label"><span>全量已发布笔记</span><span class="tag ok">129 篇</span></div><div class="kpi-value num">${fmtNum(lib.count)} 篇</div><div class="card-sub">快照：${esc((lib.snapshot_at || "—").slice(0, 16))}</div></div>
        <div class="kpi-tile"><div class="kpi-label"><span>累计浏览 / 中位数</span></div><div class="kpi-value num">${fmtNum(sum.total_views)}</div><div class="card-sub">中位 ${fmtNum(sum.median_views)} · 均值 ${fmtNum(sum.mean_views)}</div></div>
        <div class="kpi-tile"><div class="kpi-label"><span>&lt;100 低流量占比</span><span class="tag ${sum.lt100_pct > 20 ? "danger" : "ok"}">目标 ≤20%</span></div><div class="kpi-value num">${sum.lt100_pct}%</div><div class="card-sub">${sum.lt100_count}/${lib.count} 篇 · ≥1k 爆款 ${sum.ge1000_count} 篇</div></div>
        <div class="kpi-tile"><div class="kpi-label"><span>赞藏与集中度</span><span class="tag warn">Top2 占 ${sum.top2_share_pct}%</span></div><div class="kpi-value num">${fmtNum((sum.total_likes || 0) + (sum.total_collects || 0))} 赞藏</div><div class="card-sub">赞 ${fmtNum(sum.total_likes)} · 藏 ${fmtNum(sum.total_collects)} · 评 ${fmtNum(sum.total_comments)}</div></div>
      </section>

      <section class="card">
        <div class="toolbar">
          <input class="search-input" id="contentSearchInput" placeholder="搜索标题 / 支柱 / noteId…" value="${esc(STATE.contentSearch)}" />
          <div class="seg-group">
            <button class="seg-btn ${STATE.contentTier === "all" ? "active" : ""}" data-tier="all">全部 (${lib.count})</button>
            <button class="seg-btn ${STATE.contentTier === "hot" ? "active" : ""}" data-tier="hot">爆款 ≥1k (${sum.ge1000_count})</button>
            <button class="seg-btn ${STATE.contentTier === "mid" ? "active" : ""}" data-tier="mid">潜力 300–999</button>
            <button class="seg-btn ${STATE.contentTier === "low" ? "active" : ""}" data-tier="low">低流量 &lt;100 (${sum.lt100_count})</button>
            <button class="seg-btn ${STATE.contentTier === "high_col" ? "active" : ""}" data-tier="high_col">高收藏 ≥3%</button>
          </div>
        </div>
        <div class="table-wrap" style="max-height:580px;overflow-y:auto">
          <table>
            <thead>
              <tr><th>#</th><th>标题 / 标签</th>${thSort("views", "浏览")}${thSort("likes", "点赞")}${thSort("collects", "收藏")}${thSort("collect_rate_pct", "收藏率")}${thSort("comments", "评论")}<th>本地包</th></tr>
            </thead>
            <tbody>
              ${
                rows.length
                  ? rows
                      .map(
                        (r, i) => `
                    <tr>
                      <td class="num card-sub">${i + 1}</td>
                      <td style="max-width:420px">
                        <div style="font-weight:600">${esc(r.title)}</div>
                        <div class="card-sub">${r.format ? `<span class="tag" style="padding:0 5px;font-size:10.5px">${r.format === "video" ? "视频" : "图文"}</span> ` : ""}${r.pillar ? `${esc(r.pillar)} · ` : ""}${r.date ? `${esc(r.date)} · ` : ""}${esc(r.note_id.slice(0, 10))}…</div>
                      </td>
                      <td class="td-right num" style="font-weight:700;color:${r.views >= 1000 ? "var(--brand)" : r.views < 100 ? "var(--text-muted)" : "var(--text)"}">${fmtNum(r.views)}</td>
                      <td class="td-right num">${fmtNum(r.likes)}</td>
                      <td class="td-right num">${fmtNum(r.collects)}</td>
                      <td class="td-right num">${r.collect_rate_pct != null ? r.collect_rate_pct.toFixed(2) + "%" : "—"}</td>
                      <td class="td-right num">${fmtNum(r.comments)}</td>
                      <td>${r.slug ? `<button class="btn btn-sm" data-lib-pkg="${esc(r.slug)}">查看</button>` : '<span class="card-sub">—</span>'}</td>
                    </tr>
                  `
                      )
                      .join("")
                  : '<tr><td colspan="8"><div class="empty-state">无匹配笔记</div></td></tr>'
              }
            </tbody>
          </table>
        </div>
      </section>
    `;

    const inp = document.getElementById("contentSearchInput");
    inp.addEventListener("input", (e) => {
      STATE.contentSearch = e.target.value;
      renderContent(root);
      const next = document.getElementById("contentSearchInput");
      next.focus();
      next.setSelectionRange(next.value.length, next.value.length);
    });
    root.querySelectorAll("[data-tier]").forEach((b) => b.addEventListener("click", () => { STATE.contentTier = b.getAttribute("data-tier"); renderContent(root); }));
    root.querySelectorAll("[data-sort]").forEach((th) =>
      th.addEventListener("click", () => {
        const key = th.getAttribute("data-sort");
        if (STATE.contentSortKey === key) STATE.contentSortAsc = !STATE.contentSortAsc;
        else { STATE.contentSortKey = key; STATE.contentSortAsc = false; }
        renderContent(root);
      })
    );
    root.querySelectorAll("[data-lib-pkg]").forEach((b) => b.addEventListener("click", () => openPackageDrawer(b.getAttribute("data-lib-pkg"))));
  }

  /* ===== TAB 7: 执行与系统 ===== */
  function renderSystem(root) {
    const d = STATE.data;
    const runs = d.runs;
    const filteredRuns = STATE.runsFilter === "all" ? runs.recent : runs.recent.filter((r) => r.task === STATE.runsFilter);

    root.innerHTML = `
      <section class="grid-asym">
        <div class="card">
          <div class="card-head">
            <div><h2 class="card-title">后台班次回执流（今日 ${runs.today_count} 条）</h2><div class="card-sub">来自 dashboard/data/runs.jsonl</div></div>
            <div class="seg-group">
              ${["all", "outreach", "reply", "backfill"].map((t) => `<button class="seg-btn ${STATE.runsFilter === t ? "active" : ""}" data-rf="${t}">${t === "all" ? "全部" : t}</button>`).join("")}
            </div>
          </div>
          <div class="table-wrap" style="max-height:520px;overflow-y:auto">
            <table>
              <thead><tr><th>时间</th><th>任务</th><th>状态</th><th>摘要</th></tr></thead>
              <tbody>
                ${
                  filteredRuns.length
                    ? filteredRuns
                        .map(
                          (r) => `
                      <tr>
                        <td class="num" style="white-space:nowrap">${esc((r.at || "").slice(5, 19).replace("T", " "))}</td>
                        <td><span class="tag">${esc(r.task)}</span></td>
                        <td><span class="tag ${r.status === "success" ? "ok" : r.status === "failed" ? "danger" : "warn"}">${esc(r.status)}</span></td>
                        <td style="font-size:12.5px;color:var(--text-2)">${esc(r.summary || "—")}</td>
                      </tr>
                    `
                        )
                        .join("")
                    : '<tr><td colspan="4"><div class="empty-state">无回执记录</div></td></tr>'
                }
              </tbody>
            </table>
          </div>
        </div>

        <div class="card">
          <div class="card-head"><div><h2 class="card-title">数据源新鲜度体检</h2><div class="card-sub">点击对应原子指令即可就地刷新</div></div></div>
          <div class="table-wrap">
            <table>
              <thead><tr><th>数据源</th><th>状态</th><th>年龄</th></tr></thead>
              <tbody>
                ${d.freshness
                  .map(
                    (f) => `
                  <tr>
                    <td>
                      <div style="font-weight:600">${esc(f.name)}</div>
                      <div class="card-sub" style="font-family:var(--font-mono);font-size:11px">${esc(f.relpath)}</div>
                      <div class="card-sub">${esc(f.note)}</div>
                    </td>
                    <td><span class="tag ${f.status === "fresh" ? "ok" : f.status === "warn" ? "warn" : "danger"}">${f.status === "fresh" ? "新鲜" : f.status === "warn" ? "注意" : f.status === "stale" ? "陈旧" : "缺失"}</span></td>
                    <td class="num" style="white-space:nowrap">${fmtAge(f.age_hours)}</td>
                  </tr>
                `
                  )
                  .join("")}
              </tbody>
            </table>
          </div>
        </div>
      </section>
    `;

    root.querySelectorAll("[data-rf]").forEach((b) => b.addEventListener("click", () => { STATE.runsFilter = b.getAttribute("data-rf"); renderSystem(root); }));
  }

  /* ===== Drawers ===== */
  function openDrawer(which) {
    STATE.activeDrawer = which;
    document.getElementById("drawerBackdrop").classList.add("open");
    document.getElementById("pkgDrawer").classList.toggle("open", which === "pkg");
    document.getElementById("inboxDrawer").classList.toggle("open", which === "inbox");
  }

  function closeDrawers() {
    STATE.activeDrawer = null;
    document.getElementById("drawerBackdrop").classList.remove("open");
    document.getElementById("pkgDrawer").classList.remove("open");
    document.getElementById("inboxDrawer").classList.remove("open");
  }

  async function openPackageDrawer(slug, schedItem = null) {
    document.getElementById("pkgDrawerTitle").textContent = schedItem ? schedItem.title : slug.replace("publish/", "");
    document.getElementById("pkgDrawerSub").textContent = slug;
    document.getElementById("pkgDrawerBody").innerHTML = '<div class="empty-state">正在加载发布包…</div>';
    openDrawer("pkg");

    try {
      const res = await fetch("/api/package?slug=" + encodeURIComponent(slug), { cache: "no-store" });
      const pkg = await res.json();
      if (!pkg.ok) throw new Error(pkg.error || "读取失败");

      const br = pkg.brief || {};
      const vr = pkg.visual_review || {};
      const checks = vr.checks || {};
      const checkKeys = Object.keys(checks);

      const lt = pkg.linked_topic || {};
      const effPubStatus = lt.publish_status || (schedItem && schedItem.status) || "";
      const alreadyLive = effPubStatus === "published" || effPubStatus === "scheduled";

      const publishBar = `
        <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;justify-content:space-between;padding:12px;border:1px solid var(--border);border-radius:10px;background:var(--surface-subtle)">
          <div>
            <strong style="font-size:13px">${alreadyLive ? `当前状态：${esc(lt.publish_label || (effPubStatus === "published" ? "已发布" : "已挂平台定时"))}` : "上线操作台"}</strong>
            <div class="card-sub">${alreadyLive ? (lt.note_id ? `noteId: ${esc(lt.note_id)}` : "已在排期队列") : "支持挂创作者中心定时发布或立即发出（自动过门禁与槽位校验）"}</div>
          </div>
          <div style="display:flex;gap:6px;flex-wrap:wrap">
            <button class="btn btn-sm" id="btnDrawerRecheck">✓ 重跑质检</button>
            ${
              !alreadyLive
                ? `<button class="btn btn-sm btn-primary" id="btnDrawerPublish">📤 上线发布 / 挂定时</button>`
                : `<button class="btn btn-sm" id="btnDrawerPublish">↻ 重新挂期</button>`
            }
          </div>
        </div>
      `;

      const schedActions =
        schedItem && schedItem.legacy_id
          ? `
          <div style="display:flex;gap:8px;flex-wrap:wrap;padding:10px 12px;border:1px solid var(--border);border-radius:10px;background:var(--surface-subtle)">
            <button class="btn btn-sm btn-primary" id="btnSchedRun" data-lid="${esc(schedItem.legacy_id)}">▶ 旧排期立刻执行</button>
            ${
              schedItem.raw_status === "cancelled"
                ? `<button class="btn btn-sm" id="btnSchedRestore" data-lid="${esc(schedItem.legacy_id)}">↺ 恢复为待发</button>`
                : `<button class="btn btn-sm btn-danger" id="btnSchedCancel" data-lid="${esc(schedItem.legacy_id)}">✕ 取消排期</button>`
            }
          </div>
        `
          : "";

      const videoHtml =
        pkg.videos && pkg.videos.length
          ? `<div>
              <div style="font-weight:700;font-size:13px;margin-bottom:8px">🎬 视频成片预览（${pkg.videos.map((v) => `${esc(v.name)} · ${v.size_mb}MB`).join(" / ")}）</div>
              <video controls preload="metadata" src="${pkg.videos[0].url}" style="width:100%;max-height:440px;border-radius:10px;background:#0f172a;border:1px solid var(--border)"></video>
            </div>`
          : "";

      document.getElementById("pkgDrawerTitle").textContent = pkg.title || slug;
      document.getElementById("pkgDrawerSub").textContent = `${pkg.slug} · ${pkg.kind === "video" ? "视频包" : "图文包"} · 标题 ${br.title_len || 0} 字 · 正文 ${br.body_len || 0} 字 · ${br.tags_count || 0} 标签`;

      document.getElementById("pkgDrawerBody").innerHTML = `
        <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
          <span class="tag ${br.ready ? "ok" : "danger"}">${br.ready ? "✓ 发布包门禁通过" : "✗ " + (br.issues || []).join(" / ")}</span>
          ${br.visual_decision ? `<span class="tag ${br.visual_decision === "pass" ? "ok" : "danger"}">视觉审核: ${esc(br.visual_decision)} (${br.visual_passed}/${br.visual_total})</span>` : ""}
          ${br.off_platform_hits && br.off_platform_hits.length ? `<span class="tag danger">命中站外词: ${esc(br.off_platform_hits.join(","))}</span>` : '<span class="tag ok">无站外渠道违禁词</span>'}
        </div>
        ${publishBar}
        ${schedActions}
        ${videoHtml}
        ${br.preview_270_url ? `<div><div style="font-weight:700;font-size:13px;margin-bottom:8px">270px 真实手机首图预览</div><div class="phone-preview-frame"><img src="${br.preview_270_url}" data-zoom="${br.preview_270_url}" style="cursor:zoom-in" /></div></div>` : ""}
        ${br.contact_sheet_url ? `<div><div style="font-weight:700;font-size:13px;margin-bottom:8px">整套联系表（点击放大）</div><img src="${br.contact_sheet_url}" data-zoom="${br.contact_sheet_url}" style="width:100%;border-radius:10px;border:1px solid var(--border);cursor:zoom-in" /></div>` : ""}
        ${pkg.cards && pkg.cards.length ? `<div><div style="font-weight:700;font-size:13px;margin-bottom:8px">全部卡片（${pkg.cards.length} 张）</div><div class="cards-strip">${pkg.cards.map((c) => `<img src="${c.url}" alt="${esc(c.name)}" data-zoom="${c.url}" />`).join("")}</div></div>` : ""}
        ${checkKeys.length ? `<div><div style="font-weight:700;font-size:13px;margin-bottom:8px">V01–V10 视觉审核明细</div><div class="vcheck-grid">${checkKeys.map((k) => `<div class="vcheck-pill ${checks[k] ? "ok" : "fail"}"><span>${esc(k)}</span><span>${checks[k] ? "✓" : "✗"}</span></div>`).join("")}</div></div>` : ""}
        <div>
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px">
            <strong style="font-size:13px">标题与发布正文</strong>
            <div style="display:flex;gap:6px"><button class="btn btn-sm" id="btnCopyTitle">复制标题</button><button class="btn btn-sm" id="btnCopyBody">复制正文</button></div>
          </div>
          <div style="font-weight:700;margin-bottom:8px;padding:8px 10px;background:var(--brand-soft);border-radius:8px;border:1px solid var(--brand-border)">${esc(pkg.title)}</div>
          <pre class="copy-pre">${esc(pkg.body || "（无正文）")}</pre>
        </div>
        ${pkg.voice_ledger ? `<div><div style="font-weight:700;font-size:13px;margin-bottom:6px">🎙️ 配音台账（配音铁律核验）</div><pre class="copy-pre">${esc(pkg.voice_ledger)}</pre></div>` : ""}
        ${pkg.video_script ? `<div><div style="font-weight:700;font-size:13px;margin-bottom:6px">📝 口播逐字稿（video_body.txt）</div><pre class="copy-pre">${esc(pkg.video_script)}</pre></div>` : ""}
        ${pkg.sources ? `<div><div style="font-weight:700;font-size:13px;margin-bottom:6px">📚 出处依据</div><pre class="copy-pre">${esc(pkg.sources)}</pre></div>` : ""}
      `;

      document.getElementById("btnCopyTitle").addEventListener("click", () => copyText(pkg.title, "标题"));
      document.getElementById("btnCopyBody").addEventListener("click", () => copyText(pkg.body, "正文"));
      document.querySelectorAll("#pkgDrawerBody [data-zoom]").forEach((img) => img.addEventListener("click", () => openLightbox(img.getAttribute("data-zoom"))));

      const btnDrPub = document.getElementById("btnDrawerPublish");
      if (btnDrPub) {
        btnDrPub.addEventListener("click", () => {
          openPublishModal({
            topic_id: lt.id || (schedItem && (schedItem.topic_id || schedItem.id)) || "",
            package: pkg.slug,
            kind: pkg.kind,
            title: pkg.title,
            scheduled_date: lt.scheduled_date || (schedItem && schedItem.date) || "",
            scheduled_time: lt.scheduled_time || (schedItem && schedItem.time) || "",
          });
        });
      }
      const btnDrChk = document.getElementById("btnDrawerRecheck");
      if (btnDrChk) {
        btnDrChk.addEventListener("click", async () => {
          await triggerCheckTopic({
            id: lt.id || "",
            title: pkg.title || pkg.slug,
            package: pkg.slug,
            kind: pkg.kind,
          });
          setTimeout(() => openPackageDrawer(slug, schedItem), 1800);
        });
      }

      const bindSched = (btnId, endpoint, confirmMsg) => {
        const btn = document.getElementById(btnId);
        if (!btn) return;
        btn.addEventListener("click", async () => {
          if (confirmMsg && !window.confirm(confirmMsg)) return;
          const r = await fetch(endpoint, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id: btn.getAttribute("data-lid") }) });
          const j = await r.json();
          toast(j.ok ? j.note || "操作成功" : j.error || "失败", j.ok ? "ok" : "err");
          if (j.ok) loadWorkbench(true);
        });
      };
      bindSched("btnSchedRun", "/api/schedule/run", "确认立刻下发执行这条发布任务？");
      bindSched("btnSchedCancel", "/api/schedule/cancel", "确认取消本地排期并生成待办？");
      bindSched("btnSchedRestore", "/api/schedule/restore", null);
    } catch (err) {
      document.getElementById("pkgDrawerBody").innerHTML = `<div class="empty-state" style="color:var(--danger)">加载失败：${esc(err.message)}</div>`;
    }
  }

  function renderInboxDrawer() {
    const inbox = (STATE.data && STATE.data.inbox) || { items: [], open: 0, running: 0 };
    const body = document.getElementById("inboxDrawerBody");
    const quickAtomics = [
      { id: "sync_growth_audit", label: "⚡ 重算三池清单" },
      { id: "fetch_account_live", label: "⚡ 采实时账号数" },
      { id: "scan_reply_gaps", label: "🔍 扫未回提问" },
      { id: "check_outreach_plan", label: "⚡ 查配额与回扫" },
      { id: "scan_likers_pool", label: "🔍 扫赞藏新线索" },
      { id: "collect_viral_candidates", label: "🔍 补爆款候选" },
    ];

    body.innerHTML = `
      <div>
        <div style="font-size:12px;font-weight:700;color:var(--text-3);margin-bottom:6px">高频原子动作（一键直达）</div>
        <div class="tpl-chips">
          ${quickAtomics.map((q) => `<button type="button" class="tpl-chip" data-drw-atomic="${q.id}">${esc(q.label)}</button>`).join("")}
        </div>
      </div>

      <form class="form-stack" id="inboxForm">
        <textarea id="inboxText" placeholder="或输入自由指令给后台执行器（建议明确只读/单条边界）…"></textarea>
        <div class="form-row">
          <select id="inboxTag">
            <option value="涨粉">标签：涨粉</option>
            <option value="赞藏池">标签：赞藏池</option>
            <option value="留言池">标签：留言池</option>
            <option value="外联池">标签：外联池</option>
            <option value="发布">标签：发布</option>
            <option value="临时">标签：临时</option>
          </select>
          <select id="inboxPrio">
            <option value="normal">优先级：普通</option>
            <option value="high">优先级：高</option>
          </select>
          <button type="submit" class="btn btn-primary" style="margin-left:auto">下发自由指令</button>
        </div>
      </form>

      <div style="display:flex;justify-content:space-between;align-items:center">
        <strong style="font-size:13.5px">实时执行记录（运行中 ${inbox.running || 0} / 共 ${inbox.items.length}）</strong>
        <button class="btn btn-sm btn-ghost" id="btnGotoAtomicFull">打开大屏指令台 →</button>
      </div>
      <div style="display:flex;flex-direction:column;gap:10px" id="drawerExecList">
        ${renderExecMonitorList(inbox.items, 15)}
      </div>
    `;

    body.querySelectorAll("[data-drw-atomic]").forEach((btn) =>
      btn.addEventListener("click", () => runAtomicAction(btn.getAttribute("data-drw-atomic")))
    );
    document.getElementById("btnGotoAtomicFull").addEventListener("click", () => {
      closeDrawers();
      switchTab("atomic");
    });
    document.getElementById("inboxForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const text = document.getElementById("inboxText").value.trim();
      if (!text) return toast("请输入指令内容", "err");
      const res = await fetch("/api/inbox", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          text,
          tag: document.getElementById("inboxTag").value,
          priority: document.getElementById("inboxPrio").value,
        }),
      });
      const j = await res.json();
      if (!j.ok) return toast(j.error || "下发失败", "err");
      toast("指令已下发，正在后台执行", "ok");
      schedulePolling(3000);
      await loadWorkbench(true);
    });
    bindMonitorButtons(document.getElementById("drawerExecList"));
  }

  function openLightbox(url) {
    document.getElementById("lightboxImg").src = url;
    document.getElementById("lightbox").classList.add("open");
  }

  /* ===== Navigation & Bootstrap ===== */
  function switchTab(tab) {
    if (!TAB_META[tab]) return;
    STATE.tab = tab;
    document.querySelectorAll("#navList .nav-item").forEach((el) => el.classList.toggle("active", el.getAttribute("data-tab") === tab));
    document.getElementById("pageTitle").textContent = TAB_META[tab].title;
    renderActiveTab();
    window.scrollTo({ top: 0, behavior: "instant" });
  }

  function renderActiveTab() {
    if (!STATE.data) return;
    const root = document.getElementById("appMain");
    if (STATE.tab === "overview") renderOverview(root);
    else if (STATE.tab === "timeline") renderTimeline(root);
    else if (STATE.tab === "pools") renderPools(root);
    else if (STATE.tab === "atomic") renderAtomic(root);
    else if (STATE.tab === "studio") renderStudio(root);
    else if (STATE.tab === "schedule") renderSchedule(root);
    else if (STATE.tab === "analytics") renderAnalytics(root);
    else if (STATE.tab === "content") renderContent(root);
    else if (STATE.tab === "system") renderSystem(root);
  }

  function bindGlobalEvents() {
    document.querySelectorAll("#navList .nav-item").forEach((el) => el.addEventListener("click", () => switchTab(el.getAttribute("data-tab"))));
    document.getElementById("btnRefreshBoard").addEventListener("click", () => loadWorkbench(false));
    document.getElementById("btnQuickSyncAudit").addEventListener("click", () => runAtomicAction("sync_growth_audit"));
    document.getElementById("liveRunningPill").addEventListener("click", () => {
      renderInboxDrawer();
      openDrawer("inbox");
    });
    document.getElementById("btnOpenInbox").addEventListener("click", () => {
      renderInboxDrawer();
      openDrawer("inbox");
    });
    document.getElementById("btnClosePkgDrawer").addEventListener("click", closeDrawers);
    document.getElementById("btnCloseInboxDrawer").addEventListener("click", closeDrawers);
    document.getElementById("drawerBackdrop").addEventListener("click", closeDrawers);
    document.getElementById("lightbox").addEventListener("click", () => document.getElementById("lightbox").classList.remove("open"));

    // 选题新建 / 编辑弹窗事件
    const tmForm = document.getElementById("topicModalForm");
    if (tmForm) tmForm.addEventListener("submit", saveTopicModal);
    const tmTitle = document.getElementById("tmTitle");
    if (tmTitle) tmTitle.addEventListener("input", updateTmTitleCount);
    const btnCloseTm = document.getElementById("btnCloseTopicModal");
    if (btnCloseTm) btnCloseTm.addEventListener("click", closeTopicModal);
    const btnCancelTm = document.getElementById("btnCancelTopicModal");
    if (btnCancelTm) btnCancelTm.addEventListener("click", closeTopicModal);
    const btnDelTm = document.getElementById("btnDeleteTopic");
    if (btnDelTm) btnDelTm.addEventListener("click", deleteTopicFromModal);
    const tmBackdrop = document.getElementById("topicModalBackdrop");
    if (tmBackdrop) tmBackdrop.addEventListener("click", (e) => { if (e.target === tmBackdrop) closeTopicModal(); });

    // 上线发布 / 挂定时弹窗事件
    const pubForm = document.getElementById("publishModalForm");
    if (pubForm) pubForm.addEventListener("submit", submitPublishModal);
    const btnClosePm = document.getElementById("btnClosePubModal");
    if (btnClosePm) btnClosePm.addEventListener("click", closePublishModal);
    const btnCancelPm = document.getElementById("btnCancelPubModal");
    if (btnCancelPm) btnCancelPm.addEventListener("click", closePublishModal);
    const pmBackdrop = document.getElementById("publishModalBackdrop");
    if (pmBackdrop) pmBackdrop.addEventListener("click", (e) => { if (e.target === pmBackdrop) closePublishModal(); });
    document.querySelectorAll('input[name="pmMode"]').forEach((r) => r.addEventListener("change", updatePubModalSlotCheck));
    const pmDate = document.getElementById("pmDate");
    const pmTime = document.getElementById("pmTime");
    if (pmDate) pmDate.addEventListener("change", updatePubModalSlotCheck);
    if (pmTime) pmTime.addEventListener("change", updatePubModalSlotCheck);

    document.addEventListener("keydown", (e) => {
      const tag = (e.target && e.target.tagName) || "";
      if (e.key === "Escape") {
        const pubOpen = document.getElementById("publishModalBackdrop") && document.getElementById("publishModalBackdrop").classList.contains("open");
        if (pubOpen) {
          closePublishModal();
          return;
        }
        const modalOpen = document.getElementById("topicModalBackdrop") && document.getElementById("topicModalBackdrop").classList.contains("open");
        if (modalOpen) {
          closeTopicModal();
          return;
        }
      }
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") {
        if (e.key === "Escape") e.target.blur();
        return;
      }
      if (e.key === "Escape") {
        document.getElementById("lightbox").classList.remove("open");
        closeTopicModal();
        closeDrawers();
      } else if (e.key === "r" || e.key === "R") {
        loadWorkbench(false);
      } else if (e.key === "n" || e.key === "N") {
        renderInboxDrawer();
        openDrawer("inbox");
      } else if (["1", "2", "3", "4", "5", "6", "7", "8", "9"].includes(e.key)) {
        const tab = Object.keys(TAB_META)[Number(e.key) - 1];
        if (tab) switchTab(tab);
      }
    });
  }

  bindGlobalEvents();
  loadWorkbench(true);
  schedulePolling(30000);
})();
