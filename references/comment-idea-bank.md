# 评论创意库 · 词云洞察 · 自动选题与排期 SOP

> 适用模式：`engage`（日常评论收集）→ `audit`（词云全景洞察）→ `plan`（新选题提取与多日排期）
> 核心理念：**评论区是离真实转化最近的需求金矿**——不要靠拍脑袋想选题，把每一条读者真实追问、踩坑与纠偏沉淀成可持续维护的「评论创意库」，用词云看清粉丝真正关心什么，再按「高频需求 + 损失厌恶」自动推选题、定排期。

---

## 1. 四步闭环总览

```text
日常回复/巡检/全量归档
   │  reply_log.jsonl / reply_gaps.json / raw_comments_archive.json（含顶层 + 楼中楼二级追问）
   ▼
[1] 评论创意库同步（scripts/comment_bank.py sync）
   │  去重清洗 → 意图分类（踩坑/纠偏/追问/提问/经验）→ 痛点聚类 → 输出 comment_bank.jsonl + comment_ideas.md
   ▼
[2] 评论区词云洞察（scripts/build_comment_wordcloud.py）
   │  仅取读者原话 → 按评论出现频次加权 → 语义四色无重叠词云 PNG + Top 30 词频 JSON
   ▼
[3] 新选题提取与排期（scripts/plan_comment_topics.py）
   │  ≥2 位独立读者聚类立项 + 损失厌恶加权 → 图文/视频交替 + 随机窗 + 视频模板轮换 → 排期 Markdown/JSON
   ▼
[4] 制作与状态回写（scripts/comment_bank.py mark）
      raw → candidate → pitched → produced → archived（防止同题反复重做）
```

---

## 2. 第一步：自动收集与维护评论创意库

### 2.1 三路数据源（自动幂等合并，不丢人工标记）

1. **`reply_log.jsonl`**：日常回复评论后的流水记录（自动排除作者首评 `first_comment`、私信 `dm` 与账号本人发言）。
2. **`reply_gaps.json`**：通知页巡检结果（含未回复提问、读者纠偏、陈述与楼中楼二级追问「回复了你的评论」）。
3. **`raw_comments_archive.json`**：历史多评论笔记的全量拉取归档（自动把顶层读者评论、楼中楼二级追问分别与我方答复配对入库）。

### 2.2 聚类与评分规则

- **稳定幂等键**：`entry_id = cb_<sha1(author|note_id|comment[:80])[:12]>`，重复同步不会产生冗余行，且保留人工标注的 `idea_status`、`linked_topic_id`、`curator_note`。
- **六类读者意图**：
  - `correction`（读者纠偏：如「不是这样」「早就改了」「我们这边按学年」）
  - `pitfall`（踩坑/损失：如「白交」「白跑」「被拒」「停发」「重复」「亏了」）
  - `followup`（楼中楼二级追问）
  - `question`（明确提问）
  - `experience`（实测经历分享）
  - `statement`（一般陈述）
- **1–5 分创意分**：纯致谢/小于 5 字打 1 分不进选题池；带具体数字、地域、踩坑或纠偏的打 4–5 分优先浮出。
- **跨垂类配置**：在 `xiaohongshu-ops.yaml` 的 `comment_bank.clusters` 中按你的赛道配置聚类关键词；未配置时自动从 `content.pillars` 与来源笔记标题兜底归组。

### 2.3 常用命令

```bash
# 增量同步三路评论源并刷新 comment_ideas.md 看板
python3 scripts/comment_bank.py sync --config xiaohongshu-ops.yaml

# 提取达到「≥2 位独立读者追问」的可立项新选题线索
python3 scripts/comment_bank.py ideas --config xiaohongshu-ops.yaml --min-count 2

# 按关键词 / 地域 / 聚类 / 状态检索读者原话
python3 scripts/comment_bank.py search "退费" --config xiaohongshu-ops.yaml

# 选题立项或制作完成后回写状态，避免重复排题
python3 scripts/comment_bank.py mark cb_xxxxxxxxxxxx --status pitched --topic-id tp_001
```

---

## 3. 第二步：评论区词云洞察

词云用于直观回答「看过我内容并愿意留言的人，到底在关注什么、卡在哪一步」：

- **只取读者原话**：严格过滤作者答复、纯致谢、`[偷笑R]` 类表情码与 URL。
- **文档频次加权**：同一条评论里重复出现的词只计 1 次，防止单条刷屏扭曲权重。
- **语义四色分级**：
  - 砖红（`#B23A2A`）：核心痛点 / 钱 / 权益 / 价值词
  - 深墨蓝（`#1D3557`）：高频动作 / 条件 / 疑问焦点
  - 青绿（`#1B6B63`）：地域 / 渠道 / 场景 / 人群词
  - 暖赭（`#8C5E1A`）：其他高频关注词
- **零依赖降级**：已安装 `jieba` 与 `Pillow` 时输出 2000×1260 高清零重叠词云 PNG；未安装时自动回退内置切词并正常输出 `comment_wordcloud_stats.json`。

```bash
python3 scripts/build_comment_wordcloud.py \
  --config xiaohongshu-ops.yaml \
  --out-png data/reports/comment_wordcloud.png \
  --out-json data/comment_wordcloud_stats.json
```

---

## 4. 第三步：新选题推荐与多日排期

`scripts/plan_comment_topics.py` 把「评论创意库 + 词云高频词 + 账号发布窗口」串联成可直接执行的排期表：

1. **需求门槛**：默认只把 `unique_authors ≥ 2` 的聚类送入主排期池（可在 `xiaohongshu-ops.yaml` 调整 `comment_bank.min_readers_to_pitch`）。
2. **损失厌恶加权**：`pitfall`（踩坑）与 `correction`（纠偏）占比越高的聚类排序越靠前——「做错直接亏钱/白跑」比泛泛科普点击率更高。
3. **形态自动匹配**：痛点复杂、易踩坑或高热追问 → 优先排 **视频**（晚间黄金窗）；核对清单、退费步骤、单点疑问 → 优先排 **图文**（早间通勤窗）；同时避免连续 3 天同一形态。
4. **视频模板防同质化轮换**：连续 3 条视频自动轮换不同视觉模板（默认 T1–T4，可在配置自定义 `comment_bank.video_templates`）。
5. **证据可追溯**：每条排期均附带 1–3 条真实读者原话与 `entry_id`，直接作为开头 3 秒 Hook 或封面承诺句素材。

```bash
python3 scripts/plan_comment_topics.py \
  --config xiaohongshu-ops.yaml \
  --start-date 2026-12-12 \
  --days 7 \
  --markdown data/reports/comment_schedule.md \
  --json-out data/reports/comment_schedule.json
```

---

## 5. 隐私与安全红线

- 公开仓库与分享文档中**严禁提交**原始 `comment_bank.jsonl`、`raw_comments_archive.json` 或含读者真实昵称/私密留言的数据文件（仅保留脚本、配置模板与脱敏聚合词云图）。
- 生成的排期计划默认为草稿，**不会自动发布或挂定时**；实际制作与挂载仍须经用户逐条拍板。
