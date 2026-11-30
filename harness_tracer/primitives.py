"""Extensible primitive vocabulary, visual categories, and edge semantics."""

from copy import deepcopy
from typing import Any, Dict, Optional

VISUAL_CATEGORIES: Dict[str, Dict[str, str]] = {
    "code_build": {
        "label": "代码与构建",
        "en_label": "Code & Build",
        "color": "#2563eb",
        "bg": "#eff6ff",
        "border": "#93c5fd",
    },
    "verify_diagnose": {
        "label": "验证与诊断",
        "en_label": "Verify & Diagnose",
        "color": "#059669",
        "bg": "#ecfdf5",
        "border": "#6ee7b7",
    },
    "knowledge_input": {
        "label": "线索与知识输入",
        "en_label": "Knowledge & Skills",
        "color": "#7c3aed",
        "bg": "#f5f3ff",
        "border": "#c4b5fd",
    },
    "knowledge_output": {
        "label": "知识产出与沉淀",
        "en_label": "Knowledge Output",
        "color": "#d97706",
        "bg": "#fffbeb",
        "border": "#fcd34d",
    },
    "control": {
        "label": "决策与控制",
        "en_label": "Control & Decisions",
        "color": "#475569",
        "bg": "#f8fafc",
        "border": "#cbd5e1",
    },
    "custom": {
        "label": "自定义原语",
        "en_label": "Custom",
        "color": "#db2777",
        "bg": "#fdf2f8",
        "border": "#f9a8d4",
    },
}

DEFAULT_PRIMITIVES: Dict[str, Dict[str, Any]] = {
    "write_kernel": {
        "name": "write_kernel",
        "category": "code_build",
        "label": "编写 Kernel",
        "icon": "code",
        "default_phase": "edit",
        "description": "Write or modify kernel implementation",
    },
    "compile": {
        "name": "compile",
        "category": "code_build",
        "label": "编译构建",
        "icon": "build",
        "default_phase": "compile",
        "description": "Compile kernel or build artifacts",
    },
    "eval_accuracy": {
        "name": "eval_accuracy",
        "category": "verify_diagnose",
        "label": "精度验证",
        "icon": "check",
        "default_phase": "eval",
        "description": "Validate numerical correctness against reference",
    },
    "eval_perf": {
        "name": "eval_perf",
        "category": "verify_diagnose",
        "label": "性能测速",
        "icon": "speed",
        "default_phase": "eval",
        "description": "Measure kernel latency, throughput, or speedup",
    },
    "run_simulator": {
        "name": "run_simulator",
        "category": "verify_diagnose",
        "label": "运行 Simulator",
        "icon": "sim",
        "default_phase": "simulate",
        "description": "Run hardware or cycle-accurate simulator",
    },
    "run_profiler": {
        "name": "run_profiler",
        "category": "verify_diagnose",
        "label": "运行 Profiler",
        "icon": "profile",
        "default_phase": "profile",
        "description": "Collect hardware profiling / roofline / trace metrics",
    },
    "wait_device": {
        "name": "wait_device",
        "category": "verify_diagnose",
        "label": "等待设备",
        "icon": "clock",
        "default_phase": "wait_device",
        "description": "Wait for shared GPU/NPU device or remote queue",
    },
    "use_skill": {
        "name": "use_skill",
        "category": "knowledge_input",
        "label": "使用 Skill",
        "icon": "skill",
        "default_phase": "analysis",
        "description": "Invoke a domain skill or playbook",
    },
    "web_search": {
        "name": "web_search",
        "category": "knowledge_input",
        "label": "网页检索",
        "icon": "globe",
        "default_phase": "analysis",
        "description": "Search web documentation, issues, or papers",
    },
    "cite_knowledge": {
        "name": "cite_knowledge",
        "category": "knowledge_input",
        "label": "引用知识库",
        "icon": "book",
        "default_phase": "analysis",
        "description": "Cite a local knowledge base file or cooled knowledge entry",
    },
    "analyze": {
        "name": "analyze",
        "category": "knowledge_input",
        "label": "诊断分析",
        "icon": "search",
        "default_phase": "analysis",
        "description": "Analyze bottleneck, failure, or profile evidence",
    },
    "produce_hot_knowledge": {
        "name": "produce_hot_knowledge",
        "category": "knowledge_output",
        "label": "生成 Hot 知识",
        "icon": "flame",
        "default_phase": "analysis",
        "description": "Record newly discovered hot optimization knowledge",
    },
    "suggest_cool_knowledge": {
        "name": "suggest_cool_knowledge",
        "category": "knowledge_output",
        "label": "建议沉淀 Hot",
        "icon": "archive",
        "default_phase": "analysis",
        "description": "Propose promoting verified hot knowledge to cooled store",
    },
    "decision": {
        "name": "decision",
        "category": "control",
        "label": "探索决策",
        "icon": "branch",
        "default_phase": "analysis",
        "description": "Explicit optimization pivot, branch, or stop decision",
    },
}

EDGE_TYPES: Dict[str, Dict[str, str]] = {
    "code_from": {
        "kind": "code",
        "label": "code_from",
        "color": "#3b82f6",
        "style": "solid",
    },
    "motivated_by": {
        "kind": "causal",
        "label": "motivated_by",
        "color": "#60a5fa",
        "style": "dashed",
    },
    "pivoted_from": {
        "kind": "causal",
        "label": "pivoted_from",
        "color": "#ef4444",
        "style": "dashed",
    },
    "absorbed": {
        "kind": "causal",
        "label": "absorbed",
        "color": "#10b981",
        "style": "solid",
    },
}

PHASE_COLORS: Dict[str, str] = {
    "analysis": "#7c3aed",
    "edit": "#2563eb",
    "compile": "#0284c7",
    "wait_device": "#f59e0b",
    "eval": "#059669",
    "eval_accuracy": "#10b981",
    "eval_perf": "#0891b2",
    "simulate": "#0d9488",
    "profile": "#ea580c",
    "preflight": "#6366f1",
    "unattributed": "#cbd5e1",
}

_CUSTOM_PHASE_PALETTE = (
    "#ec4899",
    "#8b5cf6",
    "#14b8a6",
    "#f97316",
    "#06b6d4",
    "#84cc16",
    "#e11d48",
    "#6366f1",
)


def phase_color(phase: str) -> str:
    """Return a consistent color for canonical or custom phase names."""
    if phase in PHASE_COLORS:
        return PHASE_COLORS[phase]
    idx = sum(ord(ch) * (i + 1) for i, ch in enumerate(phase or "")) % len(_CUSTOM_PHASE_PALETTE)
    return _CUSTOM_PHASE_PALETTE[idx]


class PrimitiveRegistry:
    """Extensible registry of tracing primitives."""

    def __init__(self, custom: Optional[Dict[str, Dict[str, Any]]] = None):
        self._items: Dict[str, Dict[str, Any]] = deepcopy(DEFAULT_PRIMITIVES)
        if custom:
            for name, spec in custom.items():
                self.register(name, **spec)

    def register(
        self,
        name: str,
        category: str = "custom",
        label: Optional[str] = None,
        icon: str = "tag",
        default_phase: Optional[str] = None,
        description: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not name or not isinstance(name, str):
            raise ValueError("primitive name must be a non-empty string")
        cat = category if category in VISUAL_CATEGORIES else "custom"
        spec = {
            "name": name,
            "category": cat,
            "label": label or name,
            "icon": icon or "tag",
            "default_phase": default_phase,
            "description": description or "",
        }
        self._items[name] = spec
        return spec

    def resolve(self, name: Optional[str]) -> Dict[str, Any]:
        if not name:
            return {
                "name": "custom",
                "category": "custom",
                "label": "自定义动作",
                "icon": "tag",
                "default_phase": None,
                "description": "",
            }
        if name in self._items:
            return self._items[name]
        return {
            "name": name,
            "category": "custom",
            "label": name,
            "icon": "tag",
            "default_phase": None,
            "description": "",
        }

    def all(self) -> Dict[str, Dict[str, Any]]:
        return deepcopy(self._items)


def edge_meta(edge_type: str) -> Dict[str, str]:
    normalized = "motivated_by" if edge_type == "derived_from" else edge_type
    if normalized in EDGE_TYPES:
        return EDGE_TYPES[normalized]
    return {
        "kind": "causal",
        "label": edge_type,
        "color": "#a78bfa",
        "style": "dashed",
    }
