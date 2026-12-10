"""Tests for the 5-model dialect registry, stream tag segmenter, and tool repair."""

from harnass.config import ReasoningMode
from harnass.engine.dialects import ModelDialectRegistry
from harnass.engine.parser import StreamSegmenter, parse_model_output, repair_json_args
from harnass.models import ModelDialect


def test_detect_all_five_user_models() -> None:
    assert (
        ModelDialectRegistry.detect("unsloth/inkling-2-mini")
        == ModelDialect.INKLING_LOOP
    )
    assert (
        ModelDialectRegistry.detect("thinkingmachines/inkling-2-mini")
        == ModelDialect.INKLING_LOOP
    )
    assert (
        ModelDialectRegistry.detect("ornith-ai/ornith-1.5-35b-a3b")
        == ModelDialect.QWEN_MOE
    )
    assert (
        ModelDialectRegistry.detect("unsloth/qwen4-35b-a3b")
        == ModelDialect.QWEN4_HYBRID
    )
    assert (
        ModelDialectRegistry.detect("qwen/qwen4-35b-a3b")
        == ModelDialect.QWEN4_HYBRID
    )
    assert (
        ModelDialectRegistry.detect("IFM/k2-horizon-mova-36b-a4b")
        == ModelDialect.K2_HORIZON
    )
    assert (
        ModelDialectRegistry.detect("google/gemma-4-26b-a4b-qat")
        == ModelDialect.GEMMA4
    )


def test_reasoning_kwargs_per_dialect() -> None:
    k2_fast = ModelDialectRegistry.build_reasoning_extra_body(
        "IFM/k2-horizon-mova-36b-a4b", ReasoningMode.FAST
    )
    k2_think = ModelDialectRegistry.build_reasoning_extra_body(
        "IFM/k2-horizon-mova-36b-a4b", ReasoningMode.THINK
    )
    assert k2_fast == {"chat_template_kwargs": {"reasoning_effort": "low"}}
    assert k2_think == {"chat_template_kwargs": {"reasoning_effort": "high"}}

    gemma_fast = ModelDialectRegistry.build_reasoning_extra_body(
        "google/gemma-4-26b-a4b-qat", ReasoningMode.FAST
    )
    assert gemma_fast == {"chat_template_kwargs": {"enable_thinking": False}}


def test_stream_segmenter_handles_split_gemma4_channel_and_tool_tags() -> None:
    seg = StreamSegmenter(dialect=ModelDialect.GEMMA4)
    chunks = [
        "<|chan",
        "nel>thought\nCheck auth.py ",
        "first.<chan",
        "nel|>Read auth.py<|tool_",
        "call>call:fs_read(path='auth.py', start_line=1)<tool_call|>",
        " Done.",
    ]
    vis_parts: list[str] = []
    think_parts: list[str] = []
    for c in chunks:
        v, t = seg.feed(c)
        vis_parts.append(v)
        think_parts.append(t)
    rv, rt = seg.flush()
    vis_parts.append(rv)
    think_parts.append(rt)

    assert "".join(think_parts) == "Check auth.py first."
    assert "".join(vis_parts) == "Read auth.py Done."


def test_stream_segmenter_handles_empty_gemma_thought_and_ifm_think() -> None:
    seg = StreamSegmenter(dialect=ModelDialect.K2_HORIZON)
    v1, t1 = seg.feed("<|channel>thought\n<channel|><ifm|think>plan</ifm|think>Answer")
    v2, t2 = seg.flush()
    assert v1 + v2 == "Answer"
    assert t1 + t2 == "plan"


def test_repair_json_args_handles_fences_trailing_commas_and_bare_keys() -> None:
    raw = "```json\n{path: 'src/app.py', start_line: 10,}\n```"
    args, repaired, reason = repair_json_args(raw)
    assert args == {"path": "src/app.py", "start_line": 10}
    assert repaired is True
    assert reason is not None


def test_parse_gemma4_bare_json_and_kwargs_fallback() -> None:
    raw_gemma_obj = (
        "<|channel>thought\nInspecting lines\n<channel|>"
        "Inspect auth module\n"
        '<|tool_call>call:fs_read{path: "src/auth.py", start_line: 40, end_line: 80}<tool_call|>'
    )
    out1 = parse_model_output(raw_gemma_obj, dialect=ModelDialect.GEMMA4)
    assert out1.thinking == "Inspecting lines"
    assert out1.intent == "Inspect auth module"
    assert len(out1.tool_calls) == 1
    assert out1.tool_calls[0].name == "fs_read"
    assert out1.tool_calls[0].arguments == {
        "path": "src/auth.py",
        "start_line": 40,
        "end_line": 80,
    }

    raw_gemma_kwargs = (
        "Mistake: missed line hash\n"
        "Retry edit with fresh anchor\n"
        '<|tool_call>call:fs_edit(path="src/auth.py", start_anchor="42:a3", new="return True")<tool_call|>'
    )
    out2 = parse_model_output(raw_gemma_kwargs, dialect=ModelDialect.GEMMA4)
    assert out2.mistake_diagnosis == "missed line hash"
    assert out2.intent == "Retry edit with fresh anchor"
    assert len(out2.tool_calls) == 1
    assert out2.tool_calls[0].name == "fs_edit"
    assert out2.tool_calls[0].arguments == {
        "path": "src/auth.py",
        "start_anchor": "42:a3",
        "new": "return True",
    }
    assert out2.tool_calls[0].repair_reason == "gemma4_kwargs_to_json"


def test_parse_qwen_xml_and_ifm_tool_calls() -> None:
    qwen_raw = (
        "<think>need grep</think>\nSearch symbol\n"
        '<tool_call>{"name": "fs_search", "arguments": {"mode": "grep", "pattern": "verify",}}</tool_call>'
    )
    q_out = parse_model_output(qwen_raw, dialect=ModelDialect.QWEN4_HYBRID)
    assert q_out.thinking == "need grep"
    assert q_out.tool_calls[0].name == "fs_search"
    assert q_out.tool_calls[0].arguments == {"mode": "grep", "pattern": "verify"}
    assert q_out.tool_calls[0].repaired is True

    ifm_raw = (
        "<ifm|think>check graph</ifm|think>\n"
        '<ifm|tool_calls>[{"name": "graph_query", "arguments": {"mode": "overview"}}]</ifm|tool_calls>'
    )
    k_out = parse_model_output(ifm_raw, dialect=ModelDialect.K2_HORIZON)
    assert k_out.thinking == "check graph"
    assert k_out.tool_calls[0].name == "graph_query"
    assert k_out.tool_calls[0].arguments == {"mode": "overview"}
