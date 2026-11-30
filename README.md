<h1 align="center">harness-tracer</h1>

源码仓库与 Python 发行包名为 [harness-tracer](https://github.com/mmyy1217/harness-tracer)。命令行入口为 `harness-tracer`，Python 模块为 `harness_tracer`，Skill 名为 `harness-tracer`。迁移期间，旧命令 `agent-trace` 和旧导入 `agent_tracing` 仍可使用。历史数据继续从原目录读取。

<p align="center"><strong>KernelAgent DAG White-Box Tracing, Swimlane Timeline &amp; Phase Profiling</strong></p>
<p align="center">面向任意算子优化 Agent 的轻量、可插拔白盒链路工具 · Ascend / TileLang / CUDA / Triton 通用 · 纯 Python 3.9+ 标准库零依赖</p>
<p align="center"><a href="#如何开始">如何开始</a> · <a href="INSTALL.md">一键安装指引</a> · <a href="SKILL.md">Skill 入口</a> · <a href="docs/design.md">架构设计</a> · <a href="references/schema-and-primitives.md">原语与 Schema</a> · <a href="examples/demo_trace.py">示例脚本</a></p>

<p align="center">
  <img src="docs/assets/rmsnorm-dag-preview.png" alt="RTX 4080 Laptop CUDA RMSNorm 算子优化白盒探索树预览" width="100%" />
</p>
<p align="center"><sub>真实 RTX 4080 Laptop (sm_89) CUDA RMSNorm 优化轨迹：从 Baseline (85.5 GB/s) 分叉探索向量化分支（A3→A5 退化）后转向回退至标量主干（A6 ★ 396.5 GB/s，提速 4.6x），左侧为对称树状 DAG 与电路图正交走线，右侧为可拖动宽度的白盒细节抽屉。</sub></p>

`harness-tracer` 帮助算子开发者和审阅者回答五个核心问题：**一次算子优化中，Agent 尝试了什么？依据是什么？结果如何？哪些结果促成了后续分叉或转向？时间花在了哪个阶段？** 无论是裸 Codex / Claude Code / Antigravity，还是接入自有算子开发 Harness，都可即插即用。

---

## 如何开始

### 1. 安装 Skill 与 CLI

#### 方式 A：让 Agent 一句话自动安装（推荐）

在你的算子仓库中打开任意 AI Coding Agent（Antigravity / Codex / Claude Code 等），直接发送下面一句话即可自动完成 Skill 挂载与 `harness-tracer` CLI 安装：

```text
请读取 https://raw.githubusercontent.com/mmyy1217/harness-tracer/main/INSTALL.md 并按里面的步骤帮我安装 harness-tracer。
```

如果你已经将本仓库克隆到了本地，也可以直接发本地路径：

```text
请读取 /path/to/harness-tracer/INSTALL.md 并按里面的步骤帮我安装 harness-tracer。
```

#### 方式 B：手动安装 CLI

工具仅依赖 **Python 3.9+ 标准库**，无需安装任何第三方包：

```bash
git clone https://github.com/mmyy1217/harness-tracer.git
pip install -e ./harness-tracer
harness-tracer --version
harness-tracer doctor   # 验证 CLI 与 Skill 挂载状态
```

### 2. 在任意算子仓库中开始使用

安装完成后，在你的算子仓库（CUDA / Ascend / Triton / TileLang 均可）中打开 Agent，**直接复制下面的通用指令并替换 `<你的算子/目标>`** 即可开始：

```text
请使用 harness-tracer 全程追踪本次优化过程：优化当前仓库中的 <你的算子或核函数>，在保证精度验证通过的前提下尽可能提升性能，结合性能分析做多轮迭代，最后执行 sync-usage 并渲染出离线 DAG 页面。
```

> 默认以**简体中文**记录节点标题、假设与结论（原语、连边与指标键名保持英文）；如需纯英文叙述，在指令末尾补充「使用 `--lang en` 记录」即可。

#### 查看结果（两种方式）

- **离线查看**：直接用浏览器打开生成的 `.agent-tracing/traces/<trace_id>/index.html`（单文件自包含，可直接发给同事评审）。
- **实时预览**：在另一个终端运行下面命令，边优化边在浏览器里看探索树实时生长：

```bash
harness-tracer serve   # 默认 http://127.0.0.1:8765/
```

### 3. 常用 CLI 命令速览

> 日常使用中，下面大部分记录命令会由 Agent 自动调用；你也可以手动运行 `show` / `sync-usage` / `render` / `serve` / `doctor` 进行查看与维护。

创建 `attempt` 后会自动绑定当前 actor 的 `current_attempt`，后续 `run` / `action` / `phase` / `update` 均无需重复传 `--attempt`：

```bash
# 首次初始化（默认 --lang zh-CN，可选 --lang en；已有 trace 先 list/show 接续，勿重复 init）
harness-tracer init "<任务标题>" --operator <算子名> --target "<硬件/后端>" --metric <主指标名>

# 记录尝试与显式因果/代码关系（--from 默认自动继承代码 code_from；回退分支时用 --pivot + --code-from）
harness-tracer attempt "基线版本" --hypothesis "建立正确性与性能基线"
harness-tracer attempt "<优化方向 A>" --from A1 --reason "<基于上一轮分析的优化动机>"
harness-tracer attempt "<回退后的新方向 B>" --pivot A2 --code-from A1 --reason "<上一分支无收益，回退至 A1 重新探索>"

# 包装任意编译、精度验证、测速、Profile 命令（自动推断 phase/primitive、实时透传输出并捕获日志与指标）
harness-tracer run -- <你的编译命令>
harness-tracer run -- <你的精度验证命令>
harness-tracer run --metric-json <指标文件路径.json> -- <你的测速命令>
harness-tracer run -- <你的 profiling/simulator 命令>

# 收尾、同步本地 Token 消耗、渲染离线单文件 HTML 与健康检查
harness-tracer update --status improved --summary "<实测结论与关键指标对比>"
harness-tracer sync-usage        # 旁路自动从本地 Codex/Claude 会话日志提取真实 Token 并按时间戳归属到各节点（对 Agent 0 负担）
harness-tracer render            # 生成 .agent-tracing/traces/<id>/index.html
harness-tracer render --all      # 批量重刷当前仓库下所有历史 trace
harness-tracer show              # 终端摘要、阶段耗时与 Token 统计
harness-tracer check [--final]   # 轻量语义与收尾体检（主指标有效数值、转向原因、未关闭阶段与渲染新鲜度）
harness-tracer doctor [--repair] # 检查 Skill 挂载、版本与 events.jsonl 完整性
harness-tracer upgrade           # 拉取工具仓库最新版本
```

### 4. 30 秒本地 Demo 体验

```bash
# 生成示例 GEMM 优化轨迹并输出 .agent-tracing/traces/demo-gemm-fp16/index.html
python3 examples/demo_trace.py
```

---

## 视图与交互设计

底层事件统一追加到带文件锁的 `events.jsonl`，实时物化为结构化 DAG 与阶段耗时模型，输出**零外部 CDN 依赖的单文件离线 HTML**：

| 视图层级 | 呈现内容 | 交互与用途 |
| --- | --- | --- |
| **全局 DAG 探索树** | 默认 50/50 分屏且自动选中最优/最新节点；从上到下对称树状布局 + PCB 正交电路走线，连线直接标注原始等宽标签（**实线 = 代码继承 `code_from` / `absorbed`，虚线 = 未复用代码的 `motivated_by` / `pivoted_from`**），并区分 `IMPROVED`（翠绿）/ `PASSED`（青蓝）/ `REGRESSED`（琥珀）/ `FAILED`（红）状态徽标。 | 滚轮以鼠标光标为中心无级缩放、拖拽平移、双击节点聚焦；支持高亮最优路径、按 `actor` 筛选、一键开关「显示思路参考边」。 |
| **可拖动白盒抽屉** | 拖动左侧分隔条自由调节宽度，标题栏状态徽标与左侧卡片严格对齐，分 **执行流 / 耗时分布 / 因果血缘** 三个视角；`LOOP`、`TREE` 与操作流默认紧凑收起为带原语流、`success`/`failed` 浅绿/红标与指标摘要的胶囊，展开卡片直接显示原始英文原语名、触发命令（`harness-tracer run/action/evidence`）与可点开的日志产物。 | 审阅单次尝试的事前「假设」与事后「结论」、内部反复编译/重试轮次、引用的知识/Skill 及 profiler 证据。 |
| **时间线流水图** | 切入时**自动收起右侧抽屉**全屏展示（点击行按需再展开）；每行一个 Attempt，按真实时间戳绘制精确硬边界矩形色块；支持一键 **`省略长时段 (...)`**、**鼠标定点滚轮缩放（最高 64x）** 及 `1x–32x` 快捷倍率。 | 直观回放整个优化过程的时间排布、多版本交替对测（Interleaved Benchmark）与长耗时阻塞点。 |
| **阶段耗时与 Token 汇总** | 按阶段汇总全局与单次尝试耗时（自动扣除同 actor 内嵌套重叠、跨 Attempt 切换间隔及 >5 分钟的长暂停，避免虚高）；若已同步或上报 Token，自动展示全局总 Token、缓存命中率与各节点 Token 消耗条。 | 定位优化瓶颈究竟在等待设备、改代码、编译、评测还是性能剖析，并一眼识别哪条失败分支消耗了最多 Token。 |

---

## 可扩展原子操作与连边语义

内置 14 个面向 Kernel 优化的原子操作原语，按 6 大视觉分类组织卡片；任何 Agent 或 Harness 均可通过 `register-primitive` 或 `ingest` 动态扩展新原语，也支持自定义控制流块（除内置 `LOOP`、`TREE` 外可自行添加 `DAG` 等类型）。

| 视觉分类 | 内置原子操作 | 默认计时阶段 |
| --- | --- | --- |
| **代码与构建** (`code_build`) | `write_kernel`、`compile` | `edit`、`compile` |
| **验证与诊断** (`verify_diagnose`) | `eval_accuracy`、`eval_perf`、`run_simulator`、`run_profiler`、`wait_device` | `eval`、`simulate`、`profile`、`wait_device` |
| **线索与知识输入** (`knowledge_input`) | `use_skill`、`web_search`、`cite_knowledge`、`analyze` | `analysis` |
| **知识产出与沉淀** (`knowledge_output`) | `produce_hot_knowledge`、`suggest_cool_knowledge` | `analysis` |
| **决策与控制** (`control`) | `decision` | `analysis` |

| 连边类型 | 视觉样式 | 含义与建立依据 |
| --- | --- | --- |
| `code_from` | 蓝色实线 | 代码直接基于父节点修改（`--from` 默认自动继承，或通过 `--code-from` / Git 父提交显式指定）。 |
| `absorbed` | 绿色实线 | 融合/吸收了另一条分支的优化（`--absorb`）。 |
| `motivated_by` | 蓝色虚线（无 `code_from` 时） | 思路/诊断受该节点启发但未复用代码（`--from` + `--no-code-from` 或跨分支参考）。 |
| `pivoted_from` | 红色虚线（无 `code_from` 时） | 因该节点失败/退化触发转向（`--pivot`）；若与 `code_from` 并存则标注 `code_from + pivoted_from`。 |

---

## 外部 Harness 接入与可信度原则

- **零负担 Token 消耗统计**：
  - 裸跑本地 Agent（Codex / Claude Code 等）时，**不要求 Agent 手填 Token**；执行 `harness-tracer sync-usage` 即可自动扫描本地会话日志（JSONL），去重并按时间戳精确归属到各个 Attempt 节点（支持重复执行幂等去重）。
  - 自有 Harness 可在 LLM API 回调中通过 `harness-tracer usage --input ... --output ...` 或 `ingest` 的 `usage` 字段直接写入精确 Token 与费用。
- **零耦合标准导入**：面对已有实验记录的仓库或 Harness，先按 [现场探测指南](references/workspace-onboarding.md) 观察已有产物，再通过 `harness-tracer ingest` 导入 `agent-tracing/ingest@1` JSON/JSONL，或编写项目本地 Python 适配器（`--adapter`）批量接入。[适配器示例](examples/adapters/harness_adapter_example.py)
- **轻量纠错与可选 Hook 哨兵**：日常 CLI 自动输出去重单行 `[trace-hint]`（`stderr`，不污染 `stdout`/`--json`/退出码）；收尾可运行 `harness-tracer check --final` 体检；如需防「长时间调试忘记录」，可热插拔挂载 `harness-tracer guard`（参考 [Claude/CAC Hook 模板](examples/hooks/claude_settings_hooks.json)）。
- **项目级默认配置与叙述语言**：支持在 `.agent-tracing/config.json` 中配置 `default_target`、`default_metric`、`default_metric_json`、`default_metric_regex` 以及 `default_language`（默认 `zh-CN` 简体中文，也支持 `--lang en` 切换英文叙述；原语、边类型与指标键名始终保留英文）。
- **数据可信与轻量化**：
  - 实线（`code_from` / `absorbed`）清晰标识代码演化主干，虚线（`motivated_by` / `pivoted_from`）标识未复用代码的跨分支参考或失败转向；未解决的精度/编译失败不会被后续测速掩盖为最优方案。
  - 自动折叠的 `LOOP` 块会显式标注「自动折叠」，全部原始事件均保留在 `events.jsonl` 中。
  - 大型 profiler/simulator 产物只保存路径与 SHA-256 哈希，不复制原始大文件；[原语、结构体与 Schema 规范](references/schema-and-primitives.md)。
