# 运营工作台与 AI 协作规范（Workbench & Content Studio）

> 适用场景：当用户通过本地运营工作台（`dashboard/`）下发原子指令、脑暴选题、从选题库一键发起制作，或要求 AI 把运营产出同步回工作台状态时，必须遵循本规范。

---

## 1. 角色分工：工作台管状态与触发，AI 管生产与合规执行

- **工作台（`dashboard/`）**：纯本地只读聚合 + 结构化台账写入（`topics.json`、`conversion_pools.json`、`inbox.jsonl`），不内置平台 Cookie/Token，不绕过人工授权直接执行对外写操作。
- **AI 助手 / 执行器**：接收来自对话或工作台 `inbox.jsonl` 的单条原子指令，按 `SKILL.md` 全套硬规则完成执行，并**把结构化结果与状态回写到对应台账**，让工作台界面实时反映真实进展。

---

## 2. 内容生成板块（Content Studio）的标准协作流

### 2.1 AI 脑暴新选题（`brainstorm_topics`）

触发方式：用户在工作台「内容生成 → 脑暴新选题」点击一键脑暴，或在对话里要求「结合评论痛点/同行爆款脑暴一批新选题入库」。

执行要求：
1. 读取工作区 `xiaohongshu-ops.yaml`（确认内容支柱、目标人群、默认地域口径与禁用标题开头）。
2. 按指定方向读取真实信号源，**严禁编造评论原话或政策数字**：
   - `comments`：读 `dashboard/data/reply_gaps.json` 与 `dashboard/data/reply_log.jsonl` 的真实读者提问。
   - `viral`：读 `data/outreach_queue.json` 与 `data/outreach.jsonl` 的高赞同行爆款，借其结构机制换用己方垂类场景。
   - `pillar`：对比 `data/exec_schedule.json` 实际占比与配置目标占比，定向补足偏科支柱。
3. 产出的每条候选必须满足 `references/content-quality.md`：
   - 标题 ≤20 字、前 6 字放重点、无禁用开头、按 S/A/B 公式。
   - 图文必须先写完整首图承诺句（谁 + 什么情况 + 能做什么 + 数字/结果）；标题含数字必须列清同等数量的独立兑现单元。
4. 逐条调用 `dashboard/content_studio.py` 的 `create_topic(...)` 写入 `dashboard/data/topics.json`（默认 `stage="idea"`），并把新增选题摘要写入 `inbox.py result`。
5. 本动作纯策划，**不得发起发布、评论、关注或任何付费生成**。

### 2.2 从选题库一键开始制作（`produce_topic`）

触发方式：用户在选题库点击「🚀 制作」（前端已强制二次确认并将该选题置为 `producing`）。

执行要求：
1. **图文选题（`kind="image"`）**：
   - 必须完整读取 `references/image-visual-rules.md`。
   - 在 `publish/<slug>/` 产齐 `title.txt`、`body.txt`、全套一卡一点卡片 PNG、`cover-270px.png`、`contact-sheet.png`、`visual-review.json`（逐项如实填写 V01–V10，禁止批量复制打勾）。
   - 运行 `python3 scripts/check_publish_package.py publish/<slug> --config xiaohongshu-ops.yaml --kind image --json`，确认 `"ok": true`。
2. **视频选题（`kind="video"`）**：
   - 产出符合缺口钩子/立场/出处结构的 45–60 秒脚本与本地零成本可看版；**严禁未经 `scripts/gen_guard.py` R1–R8 预算门禁发起任何付费图/视频生成**。
   - 竖屏底部必须叠加深色渐变托底且内嵌字幕 `MarginV ≥ 460`，运行 `python3 scripts/video_bottom_scrim.py check --video publish/<slug>/成片.mp4` 确认手机端原生白色标题/文案区对比度 `≥ 4.5:1`（浅色或受保护模板成片可用 `video_bottom_scrim.py apply` 后置叠底）。
   - 落齐 `publish/<slug>/title.txt`、`body.txt` 与成片文件，运行 `check_publish_package.py --kind video --json`。
3. **回写选题库状态**：
   - 质检通过后，调用 `content_studio.update_topic(topic_id, {"package": "publish/<slug>", "stage": "ready"})` 与 `content_studio.save_qc_cache("publish/<slug>", parsed_json)`。
   - 质检未通过时，保持 `stage="approved"` 或 `producing` 并如实写明阻断项，**绝不伪造通过**。
4. **严格停在质检完成**：`produce_topic` **严禁自动发布或挂载平台定时**；是否发布须由用户在审稿抽屉查看 270px 与联系表后另行授权。

### 2.3 秒级发布包质检（`check_topic_package`）

- 属于本地只读脚本直跑（约 2 秒），直接调用 `scripts/check_publish_package.py --json`。
- 自动把 `{ok, errors, warnings, kind}` 缓存进 `topics.json` 的 `qc_cache`，若 `ok=true` 则把绑定选题晋级为 `ready`。

### 2.4 一键上线与挂平台定时（`publish_package`）

- 触发入口：选题库操作列、右侧发布包透视抽屉（支持 `<video>` 分片流式播放与图文 270px/V01–V10 复核）、以及发布排期列表均提供 **「📤 上线」** 按钮。
- 前置硬门：`POST /api/studio/publish` 先同步运行 `check_publish_package.py`（未过审直接阻断），再自动核验目标日期是否已满 2 条或撞槽并给出空闲槽位建议；二次确认后才派发 `publish_package` 原子指令。
- 落地回写：真实上传并回读 `noteId`（定时模式同时回读 `schedule_post_time`）后，回写 `dashboard/data/platform_schedules.jsonl` 与 `topics.json`，收尾确认浏览器受控标签残留为 0。

---

## 3. 原子指令与实时回执纪律

当通过 `dashboard/inbox.jsonl` 执行任意原子指令（`authorized_atomic: true`）时：

1. **单点范围锁死**：一次只做指令明确指定的 1 个目标（例如只回访指定 1 位赞藏用户、只执行 1 轮外联、只制作指定 1 条选题），严禁顺手扩大范围。
2. **过程可观测**：每推进关键节点通过 `dashboard/inbox.py` 回写：
   ```bash
   python3 dashboard/inbox.py start  <id> "开始执行"
   python3 dashboard/inbox.py step   <id> "已完成步骤说明" --kind info|ok|warn|err
   python3 dashboard/inbox.py result <id> "结构化最终结论与证据"
   python3 dashboard/inbox.py done   <id> "执行完成"
   # 若遇阻断/风控：
   python3 dashboard/inbox.py fail   <id> "明确失败或风控原因"
   ```
3. **定时/手动动作同步进时间线**：任何正式班次或外联/回复/发布动作收尾时，用 `dashboard/record_run.py` 写入 `dashboard/data/runs.jsonl`（零增量也写 `skipped` 并写清原因），确保工作台「每日双翼时间线」左翼账目完整不丢单。
4. **不越权写生产快照**：逐篇浏览增量快照 `dashboard/data/note_views.jsonl` 仅在正式数据采样窗口写入；调试测试统一用 `--dry-run` 或临时文件，防止短窗口样本把增量榜污染为全 0。

---

## 4. 启动与调试速查

```bash
# 体验内置 Demo 工作区（自动日期平移到今天，写入临时目录）
python3 dashboard/server.py --demo

# 挂载真实账号工作区
python3 dashboard/server.py --workspace /path/to/workspace --port 8770

# 运行全部 27 项单元测试（含工作台、内容生成与视频底部托底对比度测试）
python3 -m unittest discover -s tests -v
```
