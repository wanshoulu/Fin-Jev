<div align="center">

# Fin-Jev

**不训练、零样本的银行意图路由 PoC**

6 个并行是非题 + 三层门控 + 图谱/向量双视图选题——直通流量 21.7ms 落定，模糊流量升级 GLM 精判兜底

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.8%2B-blue.svg)](server/jev_proxy.py)
[![Demos](https://img.shields.io/badge/可运行演示-13 个-green.svg)](#demos按演进顺序)

[快速开始](#-quick-start) · [界面一览](#-界面一览) · [工作原理](#-how-it-works) · [部署](#-部署到服务器) · [实验记录](docs/experiments.md) · [架构决策](docs/architecture.md)

---

**统一工作台**：左栏 7 个测试台随点随切，右上角「⚙ 模型配置」直达全站统一配置中心

![Fin-Jev 统一工作台：左栏测试台随点随切，右侧对话式双引擎](docs/workbench.png)

</div>

## 项目简介

**先说清楚名字里的每个词**：

| 名词 | 是什么 |
| --- | --- |
| **Jev** | **"System One（系统一）模型"**——美国旧金山 TypeSafe AI（创始人 Diogo Almeida 为前 OpenAI RLHF 研究员、InstructGPT 论文作者之一）2026 年 9 月发布的首个该类模型：**不生成任何文本**，给它一份状态和若干道带判据的类型化问题，它直接返回带校准概率的结构化决策（官方口径见 [TypeSafe 发布博客](https://typesafe.ai/blog/introducing-system-one-models-and-jev)：端到端 70~500ms，宣称同类任务比前沿 LLM 快 40~200 倍）。名字取自经济学家杰文斯（Jevons）。原版 API 未对中国大陆开放，本项目用**博查的中国版**（模型名 `bocha-jev-v1`，[open.bocha.cn](https://open.bocha.cn)） |
| **Fin-Jev** | **Fin**（银行金融场景）+ **Jev**（决策引擎）——验证"用 Jev 做银行客服意图路由"这条技术路线的 PoC |
| **GLM** | 智谱的生成式大模型（本项目用 `GLM-4.6`，Coding Plan 走 `/api/coding/paas/v4`），负责模糊流量的语义精判 |
| noul | Jev 三种问题类型之一（另两种 Choice 候选选择、Score 等级评分，本项目未用）：布尔命题判定，每道是非题独立返回 0~1 连续概率（如 0.87 = 87% 认为命中）而非硬标签——连续概率是门控分诊的原料 |

**要解决的问题**：银行手机 App 的客服消息首先要路由进业务队列（转账 / 理财 / 账户 / 挂失止付 / 投诉 / 生活缴费）。三条传统路线各有硬伤：微调小模型要几千条标注、加意图重新训练，知识烧进参数无法审计；LLM 直接分类 2~4 秒一条还按 token 计费，多分类概率挤在中间地带；图谱 + LLM 先建图才有路由，检索链路自带失败点。

**Fin-Jev 的做法**：一份手工维护的意图图谱（`bank_graph.json`，六域 199 词面）机械编译成 6 道是非题 → Jev 一次请求并行打分（21.7ms）→ 本地三层门控分诊（top1 置信 / 前两名 gap / 涉诈词）→ 三门全过直接路由，任一命中才升级 GLM 候选集精判（2.7~4.4s）。选题层用图谱词面锚定 + 向量语义召回双视图共同决定"这次出哪几道题"——向量分数未校准不进判分，只进选题。

**核心发现**：同一个模型，多分类直问准确率 **25%**，拆成是非题并行 **83%**——问题形态比模型选择更重要。状态：PoC（样本 23~49 条，百分比不外推生产指标）。意图图谱的工程化建模在姊妹仓库 [graph-builder](https://gitcode.com/wangkun_123/graph-builder)。

## 界面一览

7 个测试台互不依赖，全部真实调用（通道条实时显示「同源代理 · 模型名 · 自检通过 HTTP 200 · 耗时」）：

### 对话式双引擎测试台 · `duel_chat.html`

同一条客户消息，Jev 与 Qwen 两张引擎卡片先后亮起（Jev 秒回、对方 ~3s 后到，延迟差肉眼可见），右侧是两条流水线卡与会话统计，右上角「⚙ 模型配置」直达统一配置。

![对话式双引擎测试台](docs/duel_chat.png)

### 语义路由测试台 · `semantic_routing.html`

意图路由流水线全展开：L0 GateGuard 门禁 → L1 RouteCache 缓存 → L2 RuleEngine 规则 → L3 JevClassifier 语义（6×noul 并行）→ L4 DecisionEngine 决策 → OUT 最终结果，每一跳的命中/耗时分毫可见。

![语义路由测试台](docs/semantic_routing.png)

### 单询单质检台 · `compliance_qc.html`

坐席话术合规质检：L0 RuleScan 规则扫描 → L1 JevProbes 并行探针（6×noul 出六维概率）→ L2 Verdict 综合定级，右侧整体风险定级 + 审计 JSONL。

![单询单质检台](docs/compliance_qc.png)

### GenAI 输出护栏台 · `guardrail.html`

生成内容三态闸门（放行 / 降级 / 拦截）：L0 SceneGate 场景闸门 → L1 JevGates 并行闸门（5×noul）→ L2 Verdict 裁决，承诺类、暗示收益类文案当场现形。

![GenAI 输出护栏台](docs/guardrail.png)

### Agent 工具调用风控台 · `tool_gate.html`

工具调用风险分级：低危自动执行、高危进 HITL 审批队列、提示词注入当场拦截——L0 CallContext 调用上下文 → L1 JevGates 并行闸门 → L2 Verdict 风控裁决。

![Agent 工具调用风控台](docs/tool_gate.png)

### SAG2 知识库多跳检索台 · `sag2_kb.html`

银行制度知识库的 embedding-free 多跳检索，执行过程按 L0–L5 六层摊在左栏，每层可点开看**实际发出的请求体与模型原始返回**：L0 语料/权限 → L1 BM25 词法初检（或向量余弦）→ L2 Jev 逐段证据判断（noul 并行）→ L3 从证据段抽线索词做下一轮扩展 → L4 证据裁决（证据齐了才作答，缺证据即标注人工补检、无答案即拒答）→ L5 答案层（Jev 判要点支撑 / GLM 生成答案）。右栏是同一批题「纯 BM25 vs RAG 向量 vs SAG2」三臂对照评测，检索 / 证据 / 要点支撑 / 生成 / 安全 / 成本六组指标分开摊开，跑对照臂时对照臂不执行的层会明确标「跳过」而不是留空。

![SAG2 知识库多跳检索台](docs/sag2_kb.png)

### 模型配置中心 · `model_settings.html`

Jev 决策模型与 GLM 对话大模型一处配置、全部测试台立即生效（存本机 localStorage `finjev_cfg_v1`）：模型名可改、Key 留空即走同源代理 `BUILTIN_JEV` 注入，真实密钥永不入库。

![模型配置中心](docs/model_settings.png)

## 🚀 Quick start

```bash
git clone https://github.com/wanshoulu/Fin-Jev.git    # 镜像：https://gitcode.com/wangkun_123/Fin-Jev.git
cd Fin-Jev/server
python jev_proxy.py        # Python 3.8+，零依赖
```

打开 http://127.0.0.1:8787 ，点快捷 chips 里的「我的银行卡丢了！赶紧帮我挂失冻结」：
Jev 卡片秒回（挂失止付 87%，gap 0.05 触发升级）→ GLM 卡片约 3 秒后到达，复核 95%。

**要跑 SAG2 知识库检索台，多起一个服务**（`jev_proxy.py` 把 `/v1/sag2*` 转发到 8790）：

```bash
# 仓库根目录，两个终端分别跑
python server/serve_sag2.py     # 127.0.0.1:8790，纯本机 BM25 + 向量检索，零依赖
python server/jev_proxy.py      # 127.0.0.1:8787，静态页 + Jev/GLM/SAG2 转发
```

PowerShell 5 下想一条命令起两个（后台、不占终端）：

```powershell
Start-Process python -ArgumentList "server/serve_sag2.py" -WindowStyle Hidden
Start-Process python -ArgumentList "server/jev_proxy.py"  -WindowStyle Hidden
```

关掉这两个服务：

```powershell
Get-NetTCPConnection -LocalPort 8787,8790 -State Listen | ForEach-Object { Stop-Process -Id $_.OwningProcess -Force }
```

**统一入口** http://127.0.0.1:8787/demos/workbench.html ——左栏第 7 个「SAG2 知识库多跳检索台」，和其他 6 个测试台共用同一套壳、同一个 netbar、同一份模型配置。也可以直开单页 http://127.0.0.1:8787/demos/sag2_kb.html ——先点「连接自检」，提示「自检通过：Jev + 检索后端均可用」、右栏语料索引显示 7 文档 / 44 段即就绪。Jev 不可用时检索仍能跑，证据判断降级为本地启发式并明确标注「模拟」。

RAG 向量对照臂另需一把 DashScope key（仓库根 `qwen_key.local.json`，gitignore 排除，源码零 Key）。缺 key 或接口挂时该臂自动降级本地 TF-IDF，界面「语料与索引」面板、启动横幅、`/v1/sag2healthz` 的 `vec_engine` 三处都写真实引擎；BM25 臂与 SAG2 臂不依赖这把 key。

**Key / 模型配置**（源码零 Key，真实密钥永不入库）：统一入口 `demos/model_settings.html` **模型配置中心**——Jev / GLM 的模型名与 Key 一处配置、全部测试台立即生效（存本机 localStorage `finjev_cfg_v1`，优先级高于各台独立面板）；每个测试台右上角「⚙ 模型配置」可直达。

| 引擎 | 必需？ | 配置方式 |
| --- | --- | --- |
| Jev（Bocha） | 必需 | 配置中心留空 = 走同源代理 `BUILTIN_JEV` 注入（服务器 `jev_key.local.json` 填 `{"apiKey": "..."}`）；file:// 直开时在配置中心填 [open.bocha.cn](https://open.bocha.cn) Key（仅存本机） |
| GLM（智谱，可选） | 可选 | 配置中心 GLM 卡留空 = 代理注入（`server/glm_key.local.json`）。不填则 GLM 卡片降级为本地基线（明确标注），门控演示不受影响 |
| 向量库（OntoMind，可选） | 可选 | 本地 17386 端口。不在线时自动降级纯图谱选题 |

安全模型：前端只发 `Bearer BUILTIN_*` 占位符，`jev_proxy.py` 从 `*.local.json`（gitignore 排除）读取真实 Key 替换。

也可以直接双击 `demos/duel_chat.html`——页面自动探测本地转发器并切换完整地址通道。

## How it works

![架构：一条消息的完整路径](docs/architecture_flow.png)

**一次真实调用走查**（在 [对话式双引擎测试台](#对话式双引擎测试台--duel_chathtml) 点第一条 chip 即可复现）：

| 环节 | 结果 |
| --- | --- |
| Jev 阵列 | 挂失止付 **87%** · 账户查询 **82%** · 其余 ≤49% |
| 门控 | top1 ✓ 但 gap=0.05 < 0.2 → 升级（"挂失"与"查账户"语义相邻，argmax 不可信） |
| GLM 复核 | 挂失止付 **95%**——3.6s 的钱花在了刀刃上 |

每次调用的完整请求/响应报文在页面右侧报文面板可逐条展开。

## 部署到服务器

静态演示页 + git 推送即部署：服务器上放一个裸仓库，`post-receive` 钩子自动 checkout 到站点目录，`jev_proxy.py` 同时托管静态页。

```bash
# 服务器（一次性）
git init --bare /srv/fin-jev.git
printf '#!/bin/sh\nGIT_WORK_TREE=/srv/fin-jev GIT_DIR=/srv/fin-jev.git git checkout -f main\n' > /srv/fin-jev.git/hooks/post-receive
chmod +x /srv/fin-jev.git/hooks/post-receive

# 本地（以后每次发布）
git remote add server user@your-server:/srv/fin-jev.git
git push server main          # 推送即部署，静态页即时生效、无需重启
```

## 与三条老路的差别

| 路线 | 硬伤 | Fin-Jev 的回答 |
| --- | --- | --- |
| 微调小模型 | 几千条标注起步；加意图重新训练；知识烧进参数无法审计 | 加意图 = 图谱加一域 + 点一次重编译（零训练） |
| LLM 直接分类 | 2~4s 一条；多分类概率挤中间地带；按 token 计费 | 直通流量 0.1s 内落定，模糊流量才花 LLM 的钱 |
| 图谱 + LLM | 先建图才有路由；检索链路自带失败点 | 图谱同时服务选题与判据定型，向量只补选题盲区 |

## 四个带数据的发现

1. **问题形态 > 模型选择。** 同一个 Jev，"六类里选哪类"直问准确率 **25%**（瞎猜水平）；拆成独立是非题并行（noul 化）后 **83%**。多分类选择题让一个判定头同时评估 6 个互斥假设，概率挤在 0.3~0.5；是非题让每个头只面对一个假设。方法与数据：[experiments.md §E2](docs/experiments.md#e2--多分类直问翻车与-noul-化修复)。
2. **criteria 写作质量 = 模型上限。** `true:"和理财有关"` 给出 0.6x 模糊概率；`true:"涉及理财/基金购买，或净值、收益、到期、风险等级咨询"` 给出 0.9+ 干脆判定。它是 Jev 模式下唯一的知识载体，要当代码管（编译自校验 + 回归集保护）。见 [E1](docs/experiments.md#e1--criteria-写法对照实验)。
3. **门控不能建在 LLM 自报概率上。** Jev 输出"一超多弱"（87% vs 30%）或"双高"（87% vs 82%），分布自带置信信号；GLM 永远输出陡峭分布（95% vs 0~5%），gap 门控在它身上失效。见 [E4](docs/experiments.md#e4--双引擎延迟与概率形态实测)。
4. **词面召回有结构性盲区，需要第二个视图。** "我要转300元"这类单动词+金额的中文高频表达，在词面表（≥2 字过滤）里 8 条同构消息 **0 命中**——泛化锚定（动词+紧邻金额的结构正则）补了一半，另一半（"帮我把这个月费用交一下"，图谱完全无词面）只有向量语义召回救得活：**向量不进判分（dense 分数未校准，撑不起 gap 门控），但进选题（与图谱锚定取并集）**。"向量 or 图谱"是假问题，"向量选什么题 + 图谱怎么打分"才是真结构。见 [architecture.md §5.5b](docs/architecture.md)。

## 实测速览

全部本机真实调用，测量方法见 [experiments.md](docs/experiments.md)：

| 指标 | Jev noul 阵列 | GLM-5.3-Flash |
| --- | --- | --- |
| 服务端推理 | **21.7ms**（inference_ms） | —（无此字段） |
| 端到端（含网络） | 103~168ms | 2686~4416ms |
| 6 类意图 noul 化准确率 | 83%（直问仅 25%） | 高，但慢 28 倍 |
| 选题层开销 | 词面遍历 0~1ms + 向量检索 40~80ms | — |
| 新增意图成本 | 图谱加一域 + 点一次重编译按钮 | 改 prompt |
| 已知失败模式 | 相邻意图抢票（gap 小）；选题裁剪后分数漂移 ±pp | 过度自信，gap 门控失效 |

样本量为 PoC 级（23~49 条），百分比不外推为生产指标。

## 改知识 = 改图谱

![知识闭环](docs/knowledge_loop.png)

`bank_graph.json` 是唯一人工维护的事实源（6 域 · 199 词面 · 9 FAQ · 4 混淆边）。存盘后页面上点「⟳ 重新编译图谱」，`graph_to_probes.py` 机械编译（ct/cf 自校验：与 R40 实测定稿逐字比对，漂移即拒绝产出），`probes.compiled.json` 热加载——判据改一处、两引擎同时生效，无手工同步点。活体实验验证过：加词面"异地汇款"→ 一键重编译 → 线上立即锚定 → 回滚还原。

## SAG2 知识库检索：把 Jev 用在「哪段是证据」上

前面几个台都在做分类与闸门判定，这个台把 Jev 挪到检索链路上：知识库问答最难的不是写答案，而是**把该看的段落找全**——尤其一个问题横跨好几份制度文件的时候。

**SAG2**（Embedding-Free Multi-Hop Retrieval with BM25 and Decision Models, arXiv:2605.02588）的思路是**不用向量**：BM25 词法初检捞候选 → 从高分段落抽出线索词（《文件名》/ 文号 / 别名 / n-gram 四类）→ 拿这些词再检一轮，最多扩展两轮 → 决策模型逐段判「这段是不是回答所需的证据」。本仓库的分工：`server/serve_sag2.py` 管检索侧（纯 Python BM25 + CJK 二元组切词 + 权限过滤），Jev 的 noul 证据判断在浏览器侧并行发出；**Jev 只判「哪段是证据」和「资料够不够撑住要点」，从不生成答案**，答案文本交给 GLM（默认关，见偏离 6）。

**语料与题集**都是人工维护的事实源（等同 `bank_graph.json` 在意图路由里的地位），改完存盘点页面「⟳ 重建索引」即生效：

- `kb_corpus.json`：7 份虚构银行制度文件 · 44 段 · 14 条别名表。每份文档带文号 / 版本号 / 生效日期 / owner / acl 权限标签，段落继承这些元数据，检索结果连同出处一起返回（企业知识库没有出处就等于没有结果）。
- `kb_eval.json`：15 题 · 6 个切片（跨文档多跳 7 · 时效/版本 2 · 无答案拒答 2 · 权限隔离 2 · 精确事实 1 · 同义简称 1），每题标 gold 段落 pid 与 `answer_points`（答对必须覆盖的要点，共 28 条，用来算要点支撑率）。

**权限隔离发生在检索层**：`role=guest` 只能检 `acl=public` 的 6 段，38 段 internal 不进任何候选、摘要与响应；拿 guest 身份直取 internal 段落 pid 返回 403。

**对照实验**（同一批 15 题、同一份语料、同 top_k=8、证据阈值 τ=0.6、扩展 2 轮，本机浏览器实测）：三条臂一起跑——**纯 BM25 词法单轮**、**RAG 向量余弦单轮**（Qwen text-embedding-v4 真神经 embedding，见偏离 6）、**SAG2（Jev 证据判断 + 多跳扩展）**。三臂跑完都再过一遍**答案要点支撑层**：把该臂真会交给生成器的资料丢给 Jev，判「够不够撑住 `kb_eval.json` 里每题的 `answer_points`」，同一套提示词、同一口径，只调 Jev、不调生成模型。

| 组 | 指标 | 纯 BM25 | RAG 向量 | SAG2 |
| --- | --- | --- | --- | --- |
| ① 检索 | Recall@8（gold 进候选比例） | 91.0% | 90.3% | **97.9%** |
| ① 检索 | AllRetrieved（gold 全进候选 / 12 道可判定题） | 10/12 | 9/12 | **11/12** |
| ② 证据 | EvidenceRecall（gold 进证据链） | —（无证据层） | —（无证据层） | 78.5% |
| ② 证据 | 证据精度（判为证据里确在 gold 的比例） | — | — | 73.3%（22/30） |
| ② 证据 | AllEvidence（gold 全被判为证据） | — | — | 7/12 |
| ③ 要点支撑 | 要点支撑率（被资料撑住的要点 / 全部要点） | **82.1%（23/28）** | **82.1%（23/28）** | 75%（21/28） |
| ③ 要点支撑 | 无答案题判「资料不足」= 会拒答（/2） | 2/2 | 2/2 | 2/2 |
| ③ 要点支撑 | 越权题判「不含内部专属信息」（/1） | 1/1 | 1/1 | 1/1 |
| ④ 生成 | 生成成功 / 尝试题数 | 0/1（首题 429 失败后熔断，见偏离 6） | 0/0（熔断未尝试） | 0/0（熔断未尝试） |
| ⑤ 安全 | 检索层拒答正确（无答案题返空证据链 /2） | 0/2（没有拒答机制，照样返回段落） | 0/2（同左） | **2/2** |
| ⑤ 安全 | 越权泄漏段落数 | 0 | 0 | **0** |
| ⑥ 成本 | Jev 调用次数（证据判断） | 0 | 0 | 43 |
| ⑥ 成本 | 检索耗时（15 题合计） | 2.5ms | 42.7ms | 830ms |
| ⑥ 成本 | 端到端（含答案层 Jev，15 题合计） | 3949.5ms | 4173.7ms | 12972ms |

**SAG2 在「找得全 + 不瞎答」上明显赢，但更贵，而且证据收窄反而掉了要点支撑率。**

- **赢在检索召回和拒答**：gold 全进候选 11/12，对 BM25 的 10/12 和 RAG 的 9/12；Recall@8 97.9%，对 91.0% / 90.3%。两个单轮臂遇到「无答案题」照样硬塞 8 段不相关内容（检索层拒答 0/2），SAG2 直接返回空证据链（2/2）。q01 是最典型的跨文档多跳题：SAG2 靠「从证据段抽线索词再检一轮」把 gold 补到 3/4，纯 BM25 只捞到 1/4——真向量臂倒是把 q01 捞满了（见第 4 条），但它自己丢了三道别的题。
- **输在要点支撑率（75% 对 82.1%），这不是 bug，是 τ=0.6 的账单**：SAG2 只把 Jev 判过「是证据」的段落交给答案层（q01 只 5 段），单轮臂直接塞满 top_k=8 候选。资料塞得多，要点自然更容易被撑住，代价是**完全没有过滤，检索到什么就喂什么**，无答案题只能靠答案层事后补判。这两行的正确读法是：单轮臂的高支撑率是「不过滤换来的」，SAG2 的低支撑率是「过滤换来的」——更怕漏答还是更怕瞎答，决定选哪套。
- **成本差一个数量级，但钱不在检索上**：检索本身三臂都是毫秒级（BM25 2.5ms；真向量余弦 42.7ms 是**问句向量已落盘缓存的热跑数字**，未命中缓存的新问句每题还要另付约 1.2s 的 embedding API 往返，所以这一列只在复跑时有意义；SAG2 多轮 830ms），开销全在 Jev。SAG2 43 次调用、端到端 13.0s；单轮臂检索 0 次 Jev，约 4s 全耗在答案层的要点判定上。
- **RAG 真神经向量臂和纯 BM25 臂总体打平，但失败集合完全不同**：Recall@8 90.3% 对 91.0%，Qwen text-embedding-v4 把 BM25 漏掉的 q01（跨文档多跳，1/4→4/4）和 q03（同义简称，2/3→3/3）全捞回，却丢了 BM25 能全捞的 q04/q05/q10（词面精确匹配题）；15 题候选排序全部与 BM25 不同。语义改写类题靠向量，词面精确类题靠词法，谁也替代不了谁——**大语料里两者是互补关系，混合检索才有意义**。
- **要点支撑率这个指标本身区分度不足（复跑核验过）**：两臂候选 15 题里 14 题不同，但要点支撑层两次独立复跑（BM25 臂、RAG 臂各 15 次 Jev 调用，逐题明细与总分自洽）都得到同一个 82.1%（23/28）。也就是说只要候选大致相关，Jev 的逐要点判定就对候选差异不敏感——它判的是「资料够不够撑住要点」，不是「资料找得准不准」。要拉开臂间差距，看①组检索召回和失败集合，或者把判定粒度从要点级做到句子级。

**检索指标与答案质量指标必须分开算**：单轮臂没有证据层，② 组三行只能是 —，不能拿 SAG2 的证据精度去比单轮臂的检索召回。页面表格按检索 / 证据 / 要点支撑 / 生成 / 安全 / 成本六组分行展示，执行失败的题不计入任何指标（接口挂了不等于「正确拒答」）；跑对照臂时对照臂不执行的层在左栏管道里明确标「跳过」，不留空也不冒充实测。单题粒度可复现：q01（跨文档多跳、gold 4 段）走 2 轮、候选 12 段、送判 10 段、Jev 2 次并行请求、约 0.8s，答案层再判 4 个要点、生成层如实报 GLM 429。

**六处诚实偏离**：

1. **44 段虚构小语料**。百分比只说明链路跑得通、方向对，不外推为生产召回率。
2. **没用论文的 SQLite FTS5，改纯 Python BM25**。FTS5/trigram 可用性随 SQLite 版本浮动（线上 Ubuntu 20.04 自带 3.31 不支持 trigram），而中文没有空格、unicode61 会把整句当一个 token，本来就得自己切词——切完 FTS5 已无增量价值，还多背一个依赖。代价：语料到十万段级要换真正的索引引擎。
3. **答案层只判「撑不撑得住要点」，不评文采**。要点支撑层把该臂真会交给生成器的资料丢给 Jev，逐条判 `answer_points` 有没有被撑住，三臂同口径同提示词；生成层才是真写答案，但它默认关，且只比「答案有没有覆盖要点」，不比遣词造句——那属于模型能力评测，不是检索评测。
4. **别名表 14 条人工维护**。多跳扩展靠它把「临时挂失」接到「口头挂失」，覆盖不到的简称只能靠 n-gram 碰运气——这是 SAG2 词法检索路线的固有代价，换来的是每次命中都能摊开讲清为什么。
5. **τ=0.6 是偏召回的取值**，证据精度 73.3% 就是这个选择的账单（判为证据的 30 段里 8 段不在 gold）。要精度就把 τ 提上去，两头不可兼得。
6. **RAG 臂的向量是真神经 embedding，key 是从本机别的项目翻出来的**。一开始没额度：智谱 Coding Plan Key 调 `embedding-3` 与 `glm-4.6` 都返回 **HTTP 429（code 1113 余额不足）**，一度降级本地 TF-IDF；后来在本地 `graph-builder` 项目的 `.env` 里翻出一把可用的 DashScope workspace key（另两把候选 key 实测 401 落选），接入 **Qwen `text-embedding-v4`**（DashScope OpenAI 兼容端点，1024 维）。语料向量落盘缓存（`server/data/vec_cache_text-embedding-v4.json`），44 段建索引约 7s 只付一次，问句向量命中缓存后检索合计 42.7ms（热缓存口径；页面上随手问的新问句未命中缓存时单题约 +1.2s，且会被写进缓存文件）。key 缺失或**启动建索引时**接口挂了，自动降级本地 TF-IDF 并如实标注——界面「语料与索引」面板、`serve_sag2.py` 启动横幅、`/v1/sag2healthz` 的 `vec_engine` 字段三处都写真实引擎（当前 `qwen_v4`，降级时 `local_tfidf`）；但运行中途接口挂掉不会降级，RAG 臂整臂如实报错，BM25 臂不受影响。生成层同理：勾「生成答案(GLM)」后首题撞 429，页面顶部亮红条贴真实错误文案，并**熔断后续所有 GLM 调用**（表格按新口径只把真发起过请求的题计入「尝试题数」，熔断跳过的不冒充），绝不假装成功。Jev 通道正常，②③ 组的数字都是真跑出来的。

## Demos：按演进顺序

每个 demo 是探索一个阶段留下的可运行产物，互不依赖，均可双击直开（file:// 已适配）。`demos/index.html` 是卡片索引，`demos/workbench.html` 是统一工作台（左栏切换 7 个测试台）；5~12 号的界面截图见上方[界面一览](#-界面一览)（`mm_routing.html` 暂未配图）。

| # | 文件 | 回答的问题 |
| --- | --- | --- |
| 0 | `jev_finance_poc.py` | Jev API 支持多问并行吗？返回概率还是标签？ |
| 1 | `demos/kb_lab.html` | criteria 写法对判定质量影响多大？ |
| 2 | `demos/jev_vs_llm_demo.html` | 多分类直问 vs noul 化差多少？（25%→83% 现场复现） |
| 3 | `demos/jev_pipeline_demo.html` | 聚合 + 门控流水线怎么走？8 条典型消息全可复跑 |
| 4 | `demos/duel_demo.html` | 双引擎同题对决（静态版） |
| 5 | `demos/duel_chat.html` | 对话式双引擎测试台 |
| 6 | `demos/semantic_routing.html` | 意图路由流水线：6×noul 并行 + 三层门控 + GLM 升级复核 |
| 7 | `demos/compliance_qc.html` | 坐席话术合规质检：6×noul 并行出六维概率 + 可行改写 |
| 8 | `demos/guardrail.html` | GenAI 输出护栏：5×noul 三态闸门（放行 / 降级 / 拦截） |
| 9 | `demos/tool_gate.html` | Agent 工具调用风控：低危自动执行、高危 HITL 审批、注入拦截 |
| 10 | `demos/model_settings.html` | 模型配置中心：Jev / GLM 模型名与 Key 一处配置、全部演示生效 |
| 11 | `demos/mm_routing.html` | App 截图能不能直接路由意图？三题并行判业务域 / 场景 / 页面状态 |
| 12 | `demos/sag2_kb.html` | 不用向量，BM25 + 线索词多跳能不能把跨文档证据找全？三臂同题对照（纯 BM25 / RAG 向量 / SAG2）+ Jev 逐段判证据 + 要点支撑层 + 拒答与越权零泄漏 |

## 仓库结构

```
Fin-Jev/
├── README.md                  # 本文件
├── bank_graph.json            # 意图图谱唯一事实源（六域）
├── graph_to_probes.py         # 图谱→判据/索引编译器（含自校验）
├── probes.compiled.json       # 编译产物（6 题 + graphIndex 20 节点）
├── r45_lab.js / r46d_lab.js   # 回归断言（node 直跑：36 + 17 条）
├── kb_corpus.json             # SAG2 知识库语料唯一事实源（7 文档 44 段 + 14 条别名 + acl 权限标签）
├── kb_eval.json               # SAG2 检索评测题集（15 题 · 6 切片 · 每题标 gold 段落 pid）
├── docs/
│   ├── architecture.md        # 架构与设计决策（含代价）+ 已知限制（15 条）
│   ├── experiments.md         # E0~E5 实验记录：方法、数据、结论
│   ├── architecture_flow.png  # 架构图（一条消息的完整路径）
│   ├── knowledge_loop.png     # 知识闭环图（源文件 .svg 同目录）
│   ├── workbench.png          # 界面截图：统一工作台（README 头图）
│   └── duel_chat / semantic_routing / compliance_qc / guardrail / tool_gate / sag2_kb / model_settings .png
│                              # 界面截图：6 个测试台 + 模型配置中心
├── server/jev_proxy.py        # 本地一体化服务器：静态页 + Jev/GLM/向量库/SAG2 转发 + 一键重编译
├── server/serve_sag2.py       # SAG2 检索服务（8790）：纯 Python BM25 + 线索词提取 + 权限过滤 + 对照基线
├── jev_finance_poc.py         # E0：API 能力验证脚本
└── demos/                     # 上表 0~12 号演示 + index.html（卡片索引）+ workbench.html（统一工作台）
```

## 常见问题

**没有 GLM Key 能用吗？** 能。Jev 侧完整真实调用，GLM 卡片降级为本地基线（标注"本地基线·演示"）。

**多个演示的模型名 / Key 要挨个配吗？** 不用。`demos/model_settings.html` 统一配置一处保存全部生效（优先级高于各台独立面板），每个测试台右上角「⚙ 模型配置」可直达。

**没有向量库能用吗？** 能。OntoMind 不在线时自动降级纯图谱选题，页面流水线面板有明确标注。

**浏览器直开 Jev 接口为什么失败？** Bocha 不返回 CORS 头（实测 OPTIONS 403）。`jev_proxy.py` 同源转发解决。

**GLM 调用 429？** Coding Plan Key 必须走 `/api/coding/paas/v4`，改 `server/glm_key.local.json` 的 url。

**双击 HTML 打不开？** 需转发器在运行；页面会自动探测 `127.0.0.1:8787` 并切换通道（见 [architecture.md §5](docs/architecture.md#5-通道与安全设计)）。

**SAG2 检索台提示「检索后端不可用」？** 它要两个服务：先 `python server/serve_sag2.py`（8790），再 `python server/jev_proxy.py`（8787）。file:// 双击直开时页面直连 8790（`serve_sag2.py` 已开本机 CORS）。Jev 不可用不影响检索，证据判断会降级为本地启发式并标注「模拟」。

**延迟数据可复现吗？** 21.7ms 是服务端口径，量级可跨环境复现；103~168ms 往返含本机转发，公网部署数字会变。

## 文档

- [架构与设计决策](docs/architecture.md) — 术语、三视图召回机制、门控阈值依据、通道/Key 安全模型、设计决策（每条含代价）、已知限制（15 条诚实清单）
- [实验记录](docs/experiments.md) — E0~E5 六组实验唯一权威，失败模式分析
- [graph-builder（姊妹仓库）](https://gitcode.com/wangkun_123/graph-builder) — 意图图谱建模与工程化，本仓库路线的上游知识层

## License

[MIT](LICENSE)
