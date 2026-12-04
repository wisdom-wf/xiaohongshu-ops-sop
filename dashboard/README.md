# 小红书涨粉运营工作台 · 架构、API 与数据协议手册

> 对应版本：`xiaohongshu-ops-sop` v1.3.2  
> 定位：零前端构建依赖的本地涨粉作战台（Python 3.10+ 标准库 + PyYAML），仅监听 `127.0.0.1:8770`，实时直读工作区台账，打通「涨粉目标拆解 → 三大转粉目标池 → 06:30 双翼时间线 → 内容生成（脑暴/选题库/同行爆款/一键制作与质检）→ 原子指令执行」。

---

## 1. 三种启动方式

### 方式 A：开箱即用演示模式（推荐首次体验）

```bash
python3 dashboard/server.py --demo
```

- 自动将内置演示工作区（`dashboard/examples/demo-workspace/`）复制到系统临时目录，并把日期占位符动态平移到**今天**。
- 在演示模式下点击「算三池」「新建/编辑选题」「跑质检」均写入临时目录，**不会污染 Git 工作树**；后台浏览器采集线程自动关闭。
- 默认监听 `http://127.0.0.1:8770/`，可用 `--port 9000 --no-open` 自定义端口或禁用自动打开浏览器。

### 方式 B：挂载到任意真实账号工作区

```bash
python3 dashboard/server.py --workspace /path/to/your-xhs-workspace --port 8770
```

或使用环境变量：

```bash
XHS_WORKSPACE=/path/to/your-xhs-workspace python3 dashboard/server.py --no-open
```

### 方式 C：工作区常驻运行与 macOS 开机自启动

把 `dashboard/` 放在账号工作区根目录后，可用配套管理脚本：

```bash
./dashboard/board.sh start           # 后台启动（自动识别 launchd / nohup 模式）
./dashboard/board.sh status          # 查看服务存活与自启动注册状态
./dashboard/board.sh restart         # 平滑重启
./dashboard/board.sh stop            # 停止服务
./dashboard/board.sh autostart on    # 注册 macOS LaunchAgent（com.xiaohongshu-ops.board）
./dashboard/board.sh autostart off   # 停服并卸载自启动项
```

可选环境变量：`BOARD_PORT`（默认 `8770`）、`XHS_WORKSPACE`（默认 `dashboard/` 上级目录）。

---

## 2. 九大核心视图与快捷键

工作台支持全键盘快捷操作：**`1–9` 切换页面**、**`R` 立即刷新磁盘数据**、**`N` 打开指令执行监视器**、**`Esc` 关闭弹窗与抽屉**。

| 快捷键 | 页面 | 核心引擎 | 解决什么运营问题 |
|---|---|---|---|
| `1` | **涨粉驾驶舱** | `workbench.py` | 唯一北极星粉丝目标进度 + 近 7 日漏斗（曝光→浏览→赞藏→评论→访客→净涨粉）+ 三池待办卡 + 活跃/静默窗状态条 |
| `2` | **每日时间线** | `timeline.py` | 从 **06:30** 开始的纵向双翼时间轴：左翼记录定时/手动动作与真实产出，右翼对照各时点新增粉丝/赞藏/留言/访客 |
| `3` | **转粉目标池** | `conversion_pools.py` | 赞藏未关注池（双行为高意向优先）、留言区人员池（2h SLA 回复→回访）、双池外联接触池（24h 关注回扫），逐人推进转粉 |
| `4` | **原子指令台** | `atomic_actions.py` | 19 项原子动作目录（本地直跑秒出结果 + AI 代理写操作二次确认）+ 右侧 3 秒轮询实时执行监视器 |
| `5` | **内容生成** | `content_studio.py` | AI 脑暴 / 结构化立题 + 6 维检索选题库 + 双池同行爆款与评论区痛点参考 + 一键制作、秒级质检与一键上线发布/挂定时 |
| `6` | **发布排期** | `workbench.py` / `schedule.py` | 内容支柱实际 vs 目标配比条 + 月历/列表双视图 + 发布包右侧透视抽屉（270px 首图、联系表、V01–V10） |
| `7` | **数据分析** | `workbench.py` / `collect.py` | 21 天粉丝/访客/赞藏目标曲线 + 近 7 日转化漏斗 + 周复盘 Markdown 直读 + 14 维诊断矩阵（缺失标「未取到」） |
| `8` | **内容库** | `workbench.py` | 历史笔记多维指标排序（观看/CTR/赞/藏/评/涨粉）与分层筛选 |
| `9` | **执行与系统** | `workbench.py` | 今日回执流、各数据源文件新鲜度（正常/陈旧）与规则版本检查 |

---

## 3. 内容生成板块闭环（Content Studio）

```mermaid
flowchart LR
  A["灵感来源<br/>AI脑暴 / 同行爆款 / 评论痛点 / 手工立题"] --> B["选题库 topics.json<br/>灵感待评 idea → 待制作 approved"]
  B -->|"一键 🚀 制作<br/>POST /api/studio/produce"| C["AI 代理按 SOP 制作<br/>制作中 producing (3s 轮询)"]
  C -->|"生成 publish/<slug> +<br/>270px + visual-review.json"| D["一键 ✓ 质检<br/>POST /api/studio/check"]
  D -->|"check_publish_package ok:true"| E["质检通过待发 ready<br/>👁 侧拉透视 270px & V01-V10"]
  E -->|"📤 上线 (POST /api/studio/publish)<br/>双硬门质检 + 槽位冲突校验"| F["已挂定时 scheduled → 已发布 published<br/>自动交叉核对 platform_schedules & profile_notes"]
```

- **实时状态联动**：选题库绝不要求人工反复改状态——绑定 `publish/<slug>` 后，每次刷新自动实时探测目录文件完整度、`visual-review.json`（V01–V10 通过数）、`check_publish_package.py` 缓存结论、平台定时台账以及正在运行的 `inbox.jsonl` 制作任务。
- **严禁自动发布**：一键制作停在「发布包齐备 + 机器质检通过」阶段，真正发布仍须人工二次确认。

---

## 4. 原子指令双引擎与安全边界

| 引擎类型 | 典型动作 | 耗时 | 权限与确认机制 |
|---|---|---|---|
| **⚡ 本地直跑 (`script`)** | 重算三池清单、核查外联配额与关注门禁、运行盘前体检、运行 `check_publish_package` 质检、只读采池 | 2–30 秒 | 纯只读或本地台账计算，点击即跑，后台守护线程执行并实时回写 `inbox.jsonl` |
| **🤖 AI 代理 (`agent`)** | AI 脑暴新选题、从选题库一键制作内容包、单人赞藏回访、单条点赞感谢私信、单轮外联/关注回扫 | 1–6 分钟 | 写操作强制前端二次确认，派发时写入 `authorized_atomic: true` 标记，由 `autoexec.py` 经 `flock` 全局串行锁、90 秒心跳看门狗与 10 分钟超时保护执行，**单次只做一件事** |

---

## 5. HTTP API 接口速查

所有接口均只绑定本机 `127.0.0.1`，返回统一 JSON（`{"ok": true, ...}` 或 `{"ok": false, "error": "..."}`）。

### 只读查询接口（GET）

| 路径 | 参数 | 说明 |
|---|---|---|
| `/api/health` | — | 服务探活与启动时间 |
| `/api/workbench` | — | 全量工作台聚合快照（驾驶舱、三池、今日时间线、内容生成、排期、分析、回执） |
| `/api/timeline` | `?date=YYYY-MM-DD` | 指定日期从 `06:30` 起的纵向双翼时间线 |
| `/api/studio` | — | 内容生成板块全量数据（选题库、质检联动、双池同行爆款参考、评论区痛点、近期任务） |
| `/api/package` | `?slug=publish/xxx` | 发布包详情（标题、正文、卡片图列表、270px、联系表、`visual-review.json`） |
| `/api/media/<rel>` | — | 安全读取 `publish/` 下的图片与 `.mp4` 视频资源（支持 HTTP `Range` 流式拖动预览） |
| `/api/board` | — | 兼容旧版看板数据聚合接口 |
| `/api/inbox` | — | 当前所有指令队列、步骤时间线与执行结果 |

### 状态写入与指令派发接口（POST JSON）

| 路径 | 关键请求体字段 | 说明 |
|---|---|---|
| `/api/studio/topics` | `title, kind, pillar, scene, promise, hook, stage, priority, scheduled_date, package, source_type, source_ref` | 新建选题（支持同行爆款/评论痛点借壳转题） |
| `/api/studio/topics/update` | `id, patch: {...}` | 更新选题任意字段（也支持覆盖自动发现的排期/文档选题） |
| `/api/studio/topics/delete` | `id` | 删除自定义选题；外部自动导入选题则归档为 `archived` |
| `/api/studio/brainstorm` | `source_mode, kind, pillar, keyword` | 派发 AI 脑暴任务（产出 3–5 题自动写入 `topics.json`） |
| `/api/studio/produce` | `topic_id, title, kind, pillar, scene, promise, hook, package` | 从选题库一键发起制作，自动置为 `producing` |
| `/api/studio/check` | `topic_id, package, kind` | 2 秒本地直跑 `check_publish_package.py --json` 并回写质检结果 |
| `/api/studio/publish` | `topic_id, package, kind, title, mode, scheduled_date, scheduled_time` | 同步过硬门质检与单日 2 条槽位防撞校验后，派发 `publish_package` 上线/挂平台定时 |
| `/api/atomic/run` | `action_id, params` | 派发任意原子指令（`ATOMIC_CATALOG` 19 项之一） |
| `/api/pools/stage` | `pool, member_key, stage, note` | 推进三池成员转粉阶段（`pending/replied/contacted/followed/converted/ignored`） |
| `/api/pools/add` | `pool, name, user_id, signal, note` | 手工补录未关注赞藏/留言线索入池 |
| `/api/inbox` | `text, tag, priority` | 下发自由文本指令到 AI 执行器 |

---

## 6. 工作区数据文件与 Schema 映射

工作台本身**不绑定任何特定浏览器插件**，只需你的采集脚本或 AI 助手按以下标准路径落盘即可自动点亮全部模块：

| 文件路径（相对工作区根目录） | 格式 | 用途与核心字段 |
|---|---|---|
| `xiaohongshu-ops.yaml` | YAML | 账号名、默认地域口径、内容支柱配比、发布窗口、静默窗（默认 `02:00-06:30`）、11 项分析目标 |
| `dashboard/data/topics.json` | JSON | 选题库主存储：`{topics: [...], overrides: {...}, qc_cache: {...}}` |
| `dashboard/data/conversion_pools.json` | JSON | 三大转粉目标池覆盖状态与手工/扫描导入线索：`{overrides: {...}, imported: {liker, commenter, outreach}}` |
| `dashboard/data/account_live.json` | JSON | 账号实时快照：`followers_total, faved_total, period_views, period_likes, period_collects, period_comments, period_profile_visits, period_net_follows, period_cover_ctr`（小数如 `0.086`）, `period_completion_rate` |
| `dashboard/data/account_live.jsonl` | JSONL | 账号时序采样点：`{at, fans, faved, visits}`（驱动 21 天曲线与双翼时间线右翼实时增量） |
| `dashboard/data/runs.jsonl` | JSONL | 定时/手动班次执行回执：`{at, date, hour, task, task_name, status, duration_s, summary, metrics}` |
| `dashboard/data/inbox.jsonl` | JSONL | 原子指令与自由任务流水：`{id, at, action_id, display_title, status, steps[], result, topic_id}` |
| `dashboard/data/reply_gaps.json` | JSON | 通知页待回复有效提问：`{checked_at, count, overdue_count, gaps: [{author, comment, note_title, age_hours, at}]}` |
| `dashboard/data/reply_log.jsonl` | JSONL | 已回复评论历史台账：`{at, author, note_id, comment, reply, result}` |
| `dashboard/data/first_comment_gaps.json` | JSON | 新帖作者首评缺口巡检：`{checked_at, count, published_checked, gaps[]}` |
| `dashboard/data/platform_schedules.jsonl` | JSONL | 平台定时挂载记录：`{date, slot, package, note_id, scheduled_at, title}` |
| `dashboard/data/profile_notes.json` | JSON | 前台主页已发布笔记缓存（发布落地的第三路硬证据） |
| `dashboard/data/note_views.jsonl` | JSONL | 逐篇笔记多点浏览快照（驱动内容库与单篇增量对比） |
| `data/exec_schedule.json` | JSON | 发布排期总表（按天列出图文/视频槽位、支柱、发布包与状态） |
| `data/outreach.jsonl` | JSONL | 双池外联台账（由 `scripts/outreach_ledger.py` 维护） |
| `data/outreach_queue.json` | JSON | 双池待外联队列（同时为「内容生成 → 同行爆款参考」提供高赞爆款来源） |
| `data/metrics.json` & `data/reports/analysis-*.json` | JSON | 笔记指标与 14 维诊断报告（由 `scripts/analyze_metrics.py` 生成） |
| `data/reports/周复盘_*.md` | Markdown | 周复盘文档，在「数据分析」页直接渲染阅读 |

---

## 7. 常见排查（FAQ）

1. **启动报端口已被占用（Address already in use）**
   - 用 `./dashboard/board.sh status` 查看是否已有实例运行，或改用 `--port 8771`。
2. **macOS 下 `autostart on` 提示 `Bootstrap failed: 5`**
   - 属于非图形会话（如自动化/SSH 终端）限制，plist 已自动写入 `~/Library/LaunchAgents/com.xiaohongshu-ops.board.plist` 且脚本已用独立进程临时拉起；在系统自带「终端.app」再执行一次 `./dashboard/board.sh autostart on` 即可立刻由 launchd 接管。
3. **如何连接自定义浏览器采集器？**
   - 本工作台不绑定特定浏览器 MCP/插件。若你的工作区存在 `dashboard/fetch_account_live.py`、`dashboard/scan_reply_gaps.py`、`tools/scan_likers_pool.py` 等脚本，工作台会自动调用；不存在时会优雅降级，并允许你改由 AI 代理或手工落盘标准 JSON 文件。
4. **隐私与安全确认**
   - `server.py` 默认只监听 `127.0.0.1`；`.gitignore` 已屏蔽 `/data/`、`/dashboard/data/` 与 `dashboard/*.log`，切勿将真实 Cookie、Token 或私密用户信息提交至公开仓库。
