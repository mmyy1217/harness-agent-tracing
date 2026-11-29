<h1 align="center">harness-agent-tracing</h1>

<p align="center"><strong>KernelAgent DAG White-Box Tracing, Unified Strategy+Candidate Graph, Swimlane Timeline &amp; Phase Profiling</strong></p>
<p align="center">面向任意算子优化 Agent 与 Operator Harness 的轻量、可插拔白盒链路工具 · Ascend / TileLang / CUDA / Triton 通用 · 纯 Python 3.9+ 标准库零依赖</p>
<p align="center"><a href="#配合-operator-harness-使用">配合 Operator Harness 使用</a> · <a href="#独立使用任意-agent--仓库">独立使用</a> · <a href="INSTALL.md">安装指引</a> · <a href="SKILL.md">Skill 入口</a> · <a href="docs/design.md">架构设计</a> · <a href="references/schema-and-primitives.md">原语与 Schema</a></p>

<p align="center">
  <img src="docs/assets/rmsnorm-dag-preview.png" alt="算子优化白盒探索树预览" width="100%" />
</p>
<p align="center"><sub>真实算子优化白盒轨迹预览：左侧为对称树状 DAG 与正交电路走线，右侧为可拖动宽度的白盒细节抽屉（含执行流、父子代码 Diff、耗时分布与因果血缘）。</sub></p>

`harness-agent-tracing` 帮助算子开发者和审阅者回答五个核心问题：**一次算子优化中，Agent 尝试了什么？依据是什么？结果如何？哪些结果促成了后续分叉或转向？时间花在了哪个阶段？** 既可与 **Operator Harness**（`search@1` / `search@2` / `@4 execution-control`）零侵入联动，也可在任意裸 Agent（Codex / Claude Code / Antigravity）仓库中即插即用。

---

## 配合 Operator Harness 使用

在 Operator Harness 工作区（如 `tilelang-mlir-ascend` 的受管工作区）中，**`.workspace/<project>/`（`project.json`、`search/tree.json`、候选与评测证据）是唯一权威事实源**。

> **双轨隔离铁律**：在已启用 Operator Harness 的项目中，使用 Harness 受管技能 **`$harness-tracing-show`** 与 **`agent-trace sync-harness`** 幂等派生视图；**不要**再在同工作区挂载通用 `$agent-tracing` 或手动运行 `agent-trace init/attempt/run` 向 Harness 托管 trace 双写事件（CLI 内置了冲突保护拦截）。

### 1. 安装 `operator-harness` 分支 CLI（工作区仅需安装一次）

仅依赖 **Python 3.9+ 标准库**，零第三方包：

```bash
# 推荐：可编辑源码安装（后续直接 `agent-trace upgrade` 拉取更新）
git clone -b operator-harness https://github.com/mmyy1217/harness-agent-tracing.git ~/.local/share/harness-agent-tracing
python3 -m pip install -e ~/.local/share/harness-agent-tracing
agent-trace --version
```

如果不需要保留源码目录，也可以直接 `pip` 安装：

```bash
python3 -m pip install "git+https://github.com/mmyy1217/harness-agent-tracing.git@operator-harness"
```

### 2. 按项目开启白盒追踪

安装与启用分离：未启用的 Harness 项目零依赖、零开销；需要可视化的项目按项目粒度独立开启。

- **方式 A（推荐，对话式）**：在 Operator Harness 工作区打开 Codex / Agent，直接输入 **`$harness-tracing-show`**（或在运行 `$harness-automatic` / `$harness-resume` 时说明“开启白盒追踪”），由受管技能自动完成状态检查、启用与存量追平。 要解释某版的优化、父子 Diff 和交付取舍，使用 **`$harness-tracing-explain`**。
- **方式 B（命令行）**：

```bash
# 1) 只读检查 CLI 与当前项目配置
python3 .agents/skills/harness-new-project/scripts/projectctl.py \
  --workspace . --project <project_id> tracing status

# 2) 按项目开启追踪（所有私有产物固定落在 .workspace/<project_id>/tracing/）
python3 .agents/skills/harness-new-project/scripts/projectctl.py \
  --workspace . --project <project_id> --owner <owner> tracing enable
```

开启后，每当 `searchctl.py apply` 成功落盘 `accept` 或 `promote-candidate` 时，Harness 会自动触发一次幂等 `agent-trace sync-harness` 更新事件与离线 `index.html`。**同步异常绝不回滚已提交的 Harness 账本**，后续可随时手动重试追平。

### 3. 查看水位、手动同步、预览与升级

```bash
# 只读查看当前项目追踪状态、同步水位、告警与离线页面路径
python3 .agents/skills/harness-resume/scripts/searchctl.py \
  --workspace . --project <project_id> tracing-status

# 手动同步 / 存量历史追平 / 升级前端后重绘（严格幂等，无需重跑 NPU 作业）
agent-trace --dir .workspace/<project_id>/tracing \
  --trace harness-<project_id> \
  sync-harness --project-dir .workspace/<project_id>

# 打开单文件离线页面（可直接发给同事评审，零外部依赖）
open .workspace/<project_id>/tracing/traces/harness-<project_id>/index.html

# 启动本地实时预览服务（边跑 $harness-automatic 边看 DAG 与时间线刷新）
agent-trace --dir .workspace/<project_id>/tracing \
  --trace harness-<project_id> \
  serve --port 8765

# 升级 CLI 与前端视图（升级后重跑一次 sync-harness 即按 VIEWER_ASSETS_SIG 自动重绘）
agent-trace upgrade

# 关闭项目追踪（保留历史账本与已生成的离线页面）
python3 .agents/skills/harness-new-project/scripts/projectctl.py \
  --workspace . --project <project_id> --owner <owner> tracing disable
```

### 4. Operator Harness 专属视图特性

| 视图模块 | 展示与还原内容 |
| --- | --- |
| **策略 + 候选复合嵌套图** | 彻底消除“策略树 vs 候选谱系”两张图的割裂：**外框 = 策略节点 `N*`**（核心假设、`mechanism_id`、`search-plan@1` 证伪/保留条件、独立 Run、Hot/Cooled 知识与漂移提醒），**内嵌子卡 = 落地候选 `C*`**（0 候选关闭分支清晰留位、1:1 直接一目了然、同策略 `>4` 多候选自动折叠、跨分支借代码显式标注 `↳ 改自 C*` 且悬浮/选中动态高亮 `code_from` 虚线）。点外框看策略与知识，点子卡看 4 页签候选详情与自动父子源码 Diff。 |
| **Run 与控制面执行时间线** | 即使共享卡占满、尚未产出 `validation.json` 回执，也能完整呈现 `tree.json` 的协调者调度窗（`queue-admit` / `run` / `develop-batch` → `accept` / `close-run`）、并行 Run 重叠、独立建模的 **资源预留 `reservations[]`** 与 **控制作业 `jobs[]`**（按 `job-observation@1` 客观区分已用卡执行 / 守卫退出未启 Worker / 环境启动失败 / 未获卡），以及显式标注时钟域（`coordinator_aligned` / `elapsed_only` / `host_local`）的验证回执。点击任意 Run 直接在时间线页打开 **Run & Control Inspector**，并区分三类候选角色（`输入` / `评测` / `产出`）。 |
| **多口径耗时汇总** | 明确分开三个 Run 分母（**总墙钟跨度** / **并发去重活跃墙钟** / **累加 Run 时长**），按资源池（Pool）独立展示控制面预留与作业明细，不与验证回执阶段耗时混算。 |
| **同口径对照矩阵** | 严格按冻结 `evaluation-plan@1` 的 `comparison_identity`（case 集合、统计量 `mean`/`median`、backend/metric、输入摘要）分表隔离，独立标注 **协调者晋升 (`tree.best`)** 与 **组内最快已校验候选**，并给出同组内相对父候选的逐 case 涨跌与抖动范围。 |

---

## 独立使用（任意 Agent / 仓库）

如果不使用 Operator Harness，直接在任意 CUDA / Ascend / Triton / TileLang 算子仓库中配合 Codex / Claude Code / Antigravity 使用：

### 1. 安装 Skill 与 CLI

- **方式 A（Agent 一句话安装）**：在你的算子仓库中向 Agent 发送：

```text
请读取 https://raw.githubusercontent.com/mmyy1217/harness-agent-tracing/operator-harness/INSTALL.md 并按里面的步骤帮我安装 agent-tracing。
```

- **方式 B（手动安装）**：完成上文 `pip install -e` 后运行 `agent-trace doctor` 验证 CLI 与 Skill 挂载。

### 2. 开始追踪与常用 CLI

在算子仓库中向 Agent 发送：

```text
请使用 agent-tracing 全程追踪本次优化过程：优化当前仓库中的 <你的算子或核函数>，在保证精度验证通过的前提下尽可能提升性能，结合性能分析做多轮迭代，最后执行 sync-usage 并渲染出离线 DAG 页面。
```

> 默认以**简体中文**记录节点标题、假设与结论（原语、连边与指标键名保持英文）；如需纯英文叙述，加 `--lang en` 即可。

常用命令速览（创建 `attempt` 后自动绑定当前 actor 的 `current_attempt`，后续命令无需重复传 `--attempt`）：

```bash
# 初始化与创建尝试（--from 默认自动继承代码 code_from；回退分支用 --pivot + --code-from）
agent-trace init "<任务标题>" --operator <算子名> --target "<硬件/后端>" --metric <主指标名>
agent-trace attempt "基线版本" --idea "建立可复现基线并采集首轮性能"
agent-trace attempt "<优化方向 A>" --from A1 --reason "<基于上一轮分析的优化动机>"
agent-trace attempt "<回退后的新方向 B>" --pivot A2 --code-from A1 --reason "<上一分支无收益，回退至 A1 重新探索>"

# 记录源码快照（自动计算父子统一 Diff）与包装编译/精度/测速/Profile 命令
agent-trace action write_kernel "<改动摘要>" --target <kernel_file> --detail "<逐点改动解读>"
agent-trace run -- <你的编译命令>
agent-trace run -- <你的精度验证命令>
agent-trace run --metric-json <指标文件.json> -- <你的测速命令>

# 批量导入远端扫描/多尝试 JSONL spans（支持时钟校准、对照复测隔离与诊断口径标注）
agent-trace ingest-spans spans.jsonl --clock-file clock.json --reference-attempts A0 --perf-evidence-quality diagnostic

# 收尾、同步本地 Token、渲染、体检与实时预览
agent-trace update --status improved --summary "<实测结论与关键指标对比>"
agent-trace sync-usage        # 旁路扫描本地 Codex/Claude 会话日志自动归属 Token
agent-trace render [--all]    # 生成 .agent-tracing/traces/<id>/index.html
agent-trace show              # 终端摘要、阶段耗时与 Token 统计
agent-trace check [--final]   # 语义与收尾质量体检（主指标、精度事件、时间线与渲染新鲜度）
agent-trace serve             # 实时预览 http://127.0.0.1:8765/
agent-trace doctor [--repair] # 检查 Skill 挂载、版本与 events.jsonl 完整性
```

30 秒本地 Demo 体验：

```bash
python3 examples/demo_trace.py
```

---

## 视图与交互设计

底层事件统一追加到带文件锁的 `events.jsonl`，实时物化为结构化 DAG 与阶段耗时模型，由模块化前端 [agent_tracing/viewer/](agent_tracing/viewer/) 打包输出**零外部 CDN 依赖的单文件离线 HTML**：

| 视图层级 | 呈现内容 | 交互与用途 |
| --- | --- | --- |
| **全局 DAG / 复合探索图** | 默认 50/50 分屏；独立 trace 展示对称 Attempt 树 + 正交 PCB 走线（实线 = `code_from`/`absorbed`，虚线 = `motivated_by`/`pivoted_from`）；Operator Harness trace 自动展示 **策略 `N*` + 候选 `C*` 复合嵌套图**。 | 滚轮定点缩放、拖拽平移、双击聚焦；支持高亮最优路径、收起失败/关闭叶分支、按 `actor` 筛选、切换代码继承/思路参考边。 |
| **可拖动白盒抽屉** | 拖动左侧分隔条自由调节宽度，包含 **执行流 / 代码变更（自动父子 Diff）/ 耗时分布 / 因果血缘** 四页签；支持策略契约、Run 控制面作业表与知识漂移告警面板。 | 审阅单次尝试的假设、源码行级改动、循环编译/验证轮次、批量 case 折叠汇总表、证据质量（`exclusive` / `diagnostic` / `insufficient` / `blocked`）与阻塞超时原因。 |
| **NLE 时间线流水图** | 切入时自动全屏展示；独立 trace 按 Attempt 分行，Operator Harness trace 按 **Run** 分行并叠画预留/作业/已对齐回执；支持 **`省略长时段 (...)`**、**红线时间截面 (Playhead) 拖动** 与 **触控板双指捏合 / `Ctrl+滚轮` 围绕截面无级缩放**。 | 直观回放并行任务重叠、设备等锁/占卡重试、多版本交替对测与长耗时阻塞点。 |
| **阶段耗时与 Token 汇总** | 实测阶段耗时与推断 `unattributed` 间隔严格分离展示；自动扣除同 actor 内嵌套重叠与 >5 分钟长暂停；支持 Harness 调度/控制面独立口径统计与各节点 Token 消耗条。 | 精准定位时间究竟花在等待设备、改代码、编译、评测还是性能剖析，并识别高消耗分支。 |

---

## 可扩展原子操作与连边语义

内置 14 个面向 Kernel 优化的原子操作原语，按 6 大视觉分类组织；支持通过 `register-primitive` 或 `ingest` 动态扩展新原语与自定义控制流块。

| 视觉分类 | 内置原子操作 | 默认计时阶段 |
| --- | --- | --- |
| **代码与构建** (`code_build`) | `write_kernel`、`compile` | `edit`、`compile` |
| **验证与诊断** (`verify_diagnose`) | `eval_accuracy`、`eval_perf`、`run_simulator`、`run_profiler`、`wait_device` | `eval`、`simulate`、`profile`、`wait_device` |
| **线索与知识输入** (`knowledge_input`) | `use_skill`、`web_search`、`cite_knowledge`、`analyze` | `analysis` |
| **知识产出与沉淀** (`knowledge_output`) | `produce_hot_knowledge`、`suggest_cool_knowledge` | `analysis` |
| **决策与控制** (`control`) | `decision` | `analysis` |

| 连边类型 | 视觉样式 | 含义与建立依据 |
| --- | --- | --- |
| `code_from` | 蓝色实线（复合图中为跨分支/选中蓝虚线） | 代码直接基于父节点/父候选修改（`--from` / `--code-from` / Git 父提交 / Harness `parent_candidate`）。 |
| `absorbed` | 绿色实线 | 融合/吸收了另一条分支的优化（`--absorb`）。 |
| `motivated_by` | 蓝色虚线（无 `code_from` 时） | 思路/诊断受该节点启发但未复用代码（`--from` + `--no-code-from` 或跨分支参考）。 |
| `pivoted_from` | 红色虚线（无 `code_from` 时） | 因该节点失败/退化触发转向（`--pivot`）；若与 `code_from` 并存则标注 `code_from + pivoted_from`。 |

---

## 外部 Harness 接入与可信度原则

- **零负担 Token 消耗统计**：裸跑本地 Agent 时执行 `agent-trace sync-usage` 即可旁路扫描本地会话日志（JSONL）并幂等归属 Token；自有 Harness 可通过 `agent-trace usage` 或 `ingest` 直接上报精确 Token 与费用。
- **零耦合标准导入**：支持 `agent-trace sync-harness`（原生对接 Operator Harness）、`agent-trace ingest-spans`（批量时间跨度与对照复测导入）与 `agent-trace ingest`（`agent-tracing/ingest@1` 或自定义 `--adapter`，参考 [现场探测指南](references/workspace-onboarding.md) 与 [适配器示例](examples/adapters/harness_adapter_example.py)）。
- **可信度与防篡改原则**：
  - 未解决的精度/编译失败、诊断口径（`diagnostic` / `insufficient`）或受阻结果不会被提升为已验证最优方案；
  - 大型产物仅记录相对路径与 SHA-256 摘要，不复制原始大文件；详见 [原语、结构体与 Schema 规范](references/schema-and-primitives.md)。
