# Agent Tracing 设计文档

## 目标

为任意 KernelAgent（无论是裸 Codex / Claude / Antigravity，还是接入某套算子开发 Harness；无论目标是 Ascend / TileLang / CUDA / Triton）提供一个**轻量、可插拔、零外部依赖**的 DAG 白盒化链路与阶段计时工具。

让人能够清晰回看一次算子优化：
1. **尝试了什么**（全局 DAG 中每个节点是一次 Attempt）
2. **依据是什么**（原语分类的诊断线索、知识库引用、技能调用、网页检索）
3. **结果如何**（编译次数、精度/测速结果、错误日志与指标变化）
4. **哪些结果促成了后续尝试**（分叉、失败转向、吸收融合、独立探索）
5. **时间花在了哪里**（各阶段耗时分布与单次尝试时间线）

## 架构分层

```text
+----------------------------------------------------------------------+
|  SKILL.md + references/  (面向任意 Agent 的即插即用指引与现场探测策略)  |
+----------------------------------+-----------------------------------+
                                   |
        +--------------------------+--------------------------+
        v                          v                          v
  极简 CLI 埋点              命令包装器 (run)         标准接入 (ingest/adapter)
  (attempt/action/phase)    (自动计时/日志/指标)      (复用已有 Harness/JSON)
        |                          |                          |
        +--------------------------+--------------------------+
                                   v
                Append-Only Event Store (events.jsonl)
                [POSIX 文件锁 · 自动时间戳 · 可选 actor · 大产物只存引用]
                                   |
                                   v
                  DAG & Profiling Engine (graph.py)
                  - 全局 Attempt 节点 + 拓扑分层布局
                  - 严格边语义：code_from vs 显式因果边（绝不按先后连边）
                  - 内部结构体：显式 loop/tree + 自动归组连续编译/评测迭代
                  - 阶段计时汇总 + unattributed 空白间隔计算
                                   |
        +--------------------------+--------------------------+
        v                          v                          v
  单文件离线 HTML 视图       本地实时预览服务            CLI 摘要 / Mermaid / JSON
  (全局图 + 细节抽屉 + 耗时)  (stdlib http.server)       (终端与文档复用)
```

## 关键设计决策

### 1. 两层可视化（全局克制，细节白盒）
- **全局图**：一个节点代表一次 Attempt，默认只展示状态、核心指标、编译次数、动作数、总耗时和底部阶段耗时条，避免信息过载。
- **细节图**：点击节点后展开抽屉，按「运作逻辑（`loop`/`tree` 结构体）」、「原语分块」、「阶段耗时」、「因果关联」四个视角白盒检视内部过程。

### 2. 严格因果连边
- 区分 **代码沿用边 (`code_from`)** 与 **决策因果边 (`motivated_by` / `pivoted_from` / `absorbed`)**。
- 因果边仅凭显式引用或外部结构化账本建立；`code_from` 支持显式声明或精确 Git 父提交匹配。
- **绝不按时间先后顺序自动连边**；没有前因关系的独立尝试在图上保持独立。

### 3. 可扩展原语与控制流结构体
- 内置面向 Kernel 优化的原语集合（`write_kernel`、`compile`、`eval_accuracy`、`eval_perf`、`run_simulator`、`run_profiler`、`wait_device`、`use_skill`、`web_search`、`cite_knowledge`、`analyze`、`produce_hot_knowledge`、`suggest_cool_knowledge`、`decision`），按 6 大视觉分类组织卡片。
- 任意 Agent/Harness 可通过 `register-primitive` 或 `ingest` 动态扩展新原语，未知原语自动优雅降级。
- 支持 `loop`（内部反复修改/编译/验证轮次）与 `tree`（局部微分支对比）结构体；未显式声明时，渲染器自动把连续重复的修改/编译/评测归组为可读轮次并标明“自动归组”。

### 4. 融合式阶段计时（Profiling）
- 计时数据与探索事件共用同一条 `events.jsonl`，绝不要求 Agent 手填时间戳。
- 三层采集：`run` 命令包装精确计时 + `phase start` 自动闭合上一阶段 + 导入时复用外部时间戳；未覆盖间隙如实标为 `unattributed`。
