"""Tests for the 5-model dialect registry, stream tag segmenter, and tool repair."""

from dataclasses import replace

import pytest

from harnass.config import HarnessConfig, ProviderType, ReasoningMode
from harnass.engine.dialects import SHORT_THOUGHT, ModelDialectRegistry
from harnass.engine.parser import StreamSegmenter, parse_model_output, repair_json_args
from harnass.engine.prompt import PromptAssembler
from harnass.models import ChatMessage, LoadedModelInfo, ModelDialect
from harnass.providers._streaming import build_anthropic_payload, build_openai_payload
from harnass.providers.base import ProviderRequest
from harnass.server import create_app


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
    for body, effort in ((k2_fast, "low"), (k2_think, "high")):
        assert body == {
            "reasoning_effort": effort,
            "chat_template_kwargs": {"enable_thinking": True, "reasoning_effort": effort},
        }

    gemma_fast = ModelDialectRegistry.build_reasoning_extra_body(
        "google/gemma-4-26b-a4b-qat", ReasoningMode.FAST
    )
    assert gemma_fast == {"chat_template_kwargs": {"enable_thinking": False}, "thinking_budget_tokens": SHORT_THOUGHT}


def test_off_also_ends_the_thinking_of_a_model_that_does_not_listen() -> None:
    """Inkling 2 Mini thought through the whole answer although it was told not to, and then had no room left for it."""

    def body(level: str) -> dict:
        return ModelDialectRegistry.build_reasoning_extra_body("inkling-2-mini", ReasoningMode.FAST, reasoning_level=level)

    assert body("off")["thinking_budget_tokens"] == SHORT_THOUGHT and body("off")["reasoning_effort"] == "none"
    assert "thinking_budget_tokens" not in body("high") and "thinking_budget_tokens" not in body("low")
    asked = ProviderRequest(model_id="inkling-2-mini", messages=[], max_tokens=20, extra_body=body("off"))
    assert build_openai_payload(asked)["max_tokens"] == 20 + SHORT_THOUGHT  # a short answer still has its room
    assert build_openai_payload(replace(asked, extra_body=body("high")))["max_tokens"] == 20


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


def test_per_model_reasoning_slider_toggle_and_preserve_thinking(tmp_path) -> None:
    # Inkling 2 Mini supports effort slider up to `max`
    ink_prof = ModelDialectRegistry.get_profile("unsloth/inkling-2-mini")
    assert ink_prof.reasoning_ui_mode == "slider"
    assert ink_prof.reasoning_levels == ["off", "low", "medium", "high", "xhigh", "max"]
    ink_body = ModelDialectRegistry.build_reasoning_extra_body(
        "unsloth/inkling-2-mini",
        ReasoningMode.THINK,
        reasoning_level="max",
        preserve_thinking=True,
    )
    assert ink_body == {
        "reasoning_effort": "max",
        "chat_template_kwargs": {
            "enable_thinking": True,
            "reasoning_effort": "max",
            "preserve_thinking": True,
        },
    }

    # Qwen4 goes up to `xhigh`; its chat template refuses `medium`
    q4_prof = ModelDialectRegistry.get_profile("qwen/qwen4-35b-a3b")
    assert q4_prof.reasoning_ui_mode == "slider"
    assert q4_prof.reasoning_levels == ["off", "low", "high", "xhigh"]
    q4_body = ModelDialectRegistry.build_reasoning_extra_body(
        "qwen/qwen4-35b-a3b",
        ReasoningMode.THINK,
        reasoning_level="xhigh",
        preserve_thinking=True,
    )
    assert q4_body == {
        "reasoning_effort": "xhigh",
        "chat_template_kwargs": {
            "enable_thinking": True,
            "reasoning_effort": "xhigh",
            "preserve_thinking": True,
        },
    }

    # Switching from Inkling `max` to Qwen4 cleanly clamps `max` -> `xhigh`
    assert (
        ModelDialectRegistry.resolve_reasoning_level(
            "qwen/qwen4-35b-a3b", ReasoningMode.THINK, "max"
        )
        == "xhigh"
    )

    # K2-Horizon uses low..high only and clamps off -> low, xhigh -> high
    k2_prof = ModelDialectRegistry.get_profile("IFM/k2-horizon-mova-36b-a4b")
    assert k2_prof.reasoning_levels == ["low", "medium", "high"]
    assert (
        ModelDialectRegistry.resolve_reasoning_level(
            "IFM/k2-horizon-mova-36b-a4b", ReasoningMode.FAST, "off"
        )
        == "low"
    )
    assert (
        ModelDialectRegistry.resolve_reasoning_level(
            "IFM/k2-horizon-mova-36b-a4b", ReasoningMode.THINK, "xhigh"
        )
        == "high"
    )

    # Gemma 4 uses binary thinking toggle (`off`/`on`) + preserve_thinking
    gem_prof = ModelDialectRegistry.get_profile("google/gemma-4-26b-a4b-qat")
    assert gem_prof.reasoning_ui_mode == "toggle"
    assert gem_prof.reasoning_levels == ["off", "on"]
    gem_body = ModelDialectRegistry.build_reasoning_extra_body(
        "google/gemma-4-26b-a4b-qat",
        ReasoningMode.THINK,
        reasoning_level="on",
        preserve_thinking=True,
    )
    assert gem_body == {
        "chat_template_kwargs": {
            "enable_thinking": True,
            "preserve_thinking": True,
        }
    }

    # PromptAssembler + build_anthropic_payload preserve thinking when enabled
    msgs = [
        ChatMessage(role="user", content="Check billing"),
        ChatMessage(role="assistant", content="Checked", thinking="Verify line 10 tax rate"),
    ]
    no_preserve = PromptAssembler.assemble(
        workspace_root=tmp_path, active_messages=msgs, preserve_thinking=False
    )
    assert "reasoning_content" not in no_preserve.messages[-1]

    with_preserve = PromptAssembler.assemble(
        workspace_root=tmp_path, active_messages=msgs, preserve_thinking=True
    )
    assert with_preserve.messages[-1]["reasoning_content"] == "Verify line 10 tax rate"
    ant = build_anthropic_payload(
        ProviderRequest(model_id="qwen/qwen4-35b-a3b", messages=with_preserve.messages)
    )
    assert ant["messages"][-1]["content"][0] == {
        "type": "thinking",
        "thinking": "Verify line 10 tax rate",
    }


def test_levels_reported_by_the_server_are_sent_unchanged() -> None:
    model_id = "test/reports-its-own-levels"
    ModelDialectRegistry.enrich_loaded_model(
        LoadedModelInfo(
            model_id=model_id,
            provider=ProviderType.LM_STUDIO,
            capability_source="api",
            reasoning_levels=["low", "high", "max"],
            default_reasoning_level="high",
        )
    )

    def sent(level: str) -> str:
        body = ModelDialectRegistry.build_reasoning_extra_body(
            model_id, ReasoningMode.FAST, reasoning_level=level
        )
        assert body["chat_template_kwargs"]["reasoning_effort"] == body["reasoning_effort"]
        return body["reasoning_effort"]

    assert sent("max") == "max"
    assert sent("low") == "low"
    # Left over from another model: use the closest level this one has
    assert sent("off") == "low"
    assert sent("medium") == "high"


@pytest.mark.parametrize("size", [1, 3, 7, 500])
def test_thinking_without_an_opening_tag_is_not_shown_as_the_answer(size: int) -> None:
    raw = "The user says hi.\nI will greet them.\n</think>\n\nHello `</think>` there"
    seg = StreamSegmenter(dialect=ModelDialect.QWEN_MOE)
    visible = thinking = ""
    for start in range(0, len(raw), size):
        shown, thought = seg.feed(raw[start : start + size])
        if recalled := seg.take_recalled():
            assert visible.endswith(recalled)
            visible = visible.removesuffix(recalled)
        visible += shown
        thinking += thought
    shown, thought = seg.flush()
    assert (visible + shown).strip() == "Hello `</think>` there"
    assert thinking + thought == "The user says hi.\nI will greet them.\n"
    parsed = parse_model_output(raw, dialect=ModelDialect.QWEN_MOE)
    assert parsed.content == "Hello `</think>` there"
    assert "I will greet them." in parsed.thinking


def test_an_answer_that_mentions_the_closing_tag_is_kept() -> None:
    for text in ("Close it with `</think>` please", "```html\n</think>\n```\nDone", "a </think> b"):
        assert parse_model_output(text).content == text


async def test_session_patch_clamps_reasoning_level_and_preserve_thinking(tmp_path) -> None:
    import httpx
    from harnass.models import LoadedModelInfo
    from harnass.providers.base import BaseProviderAdapter, ProviderStreamChunk

    class _MockAdapter(BaseProviderAdapter):
        async def list_models(self):
            return [LoadedModelInfo(model_id="unsloth/inkling-2-mini", provider=ProviderType.LM_STUDIO)]

        async def health_check(self):
            return True

        async def stream_chat(self, request, cancel_event=None):
            yield ProviderStreamChunk(content_delta="ok")

    cfg = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / ".g", auto_index_graph=False)
    app = create_app(cfg, adapter_overrides={ProviderType.LM_STUDIO: _MockAdapter()})
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            models_resp = (await client.get("/models", params={"provider": "lmstudio"})).json()
            assert models_resp[0]["reasoning_ui_mode"] == "slider"
            assert "max" in models_resp[0]["reasoning_levels"]

            sess = (
                await client.post(
                    "/sessions",
                    json={
                        "workspace_root": str(tmp_path),
                        "provider": "lmstudio",
                        "active_model_id": "unsloth/inkling-2-mini",
                        "reasoning_level": "max",
                        "preserve_thinking": True,
                    },
                )
            ).json()
            assert sess["reasoning_level"] == "max"
            assert sess["preserve_thinking"] is True

            # Switching model to qwen4 automatically clamps `max` -> `xhigh`
            switched = (
                await client.patch(
                    f"/sessions/{sess['id']}",
                    json={"active_model_id": "qwen/qwen4-35b-a3b"},
                )
            ).json()
            assert switched["reasoning_level"] == "xhigh"
            assert switched["preserve_thinking"] is True


def test_stream_segmenter_and_parser_extract_thought_prefix_paragraphs() -> None:
    seg = StreamSegmenter(dialect=ModelDialect.INKLING_LOOP)
    v_parts: list[str] = []
    t_parts: list[str] = []
    chunks = [
        "THO",
        "UGHT: Start by inspecting PLAN.md",
        " first.\n\n",
        "The project root looks ready.",
    ]
    for ch in chunks:
        vis, th = seg.feed(ch)
        if vis:
            v_parts.append(vis)
        if th:
            t_parts.append(th)
    rv, rt = seg.flush()
    if rv:
        v_parts.append(rv)
    if rt:
        t_parts.append(rt)

    assert "".join(v_parts) == "The project root looks ready."
    assert "".join(t_parts) == "Start by inspecting PLAN.md first."

    parsed = parse_model_output(
        raw_content='THOUGHT: Check starter files.\n<|tool_call>call:fs_read{path:"PLAN.md"}<tool_call|>',
        dialect=ModelDialect.INKLING_LOOP,
    )
    assert parsed.thinking == "Check starter files."
    assert parsed.content == ""
    assert len(parsed.tool_calls) == 1
    assert parsed.tool_calls[0].name == "fs_read"
    assert parsed.tool_calls[0].arguments == {"path": "PLAN.md"}


def test_text_in_xml_calls_arrives_exactly_as_written() -> None:
    """A JSON file must not turn into a Python dict, and code keeps its indentation."""
    raw = (
        "<tool_call>\n<function=edit>\n<parameter=path>\na.json\n</parameter>\n"
        '<parameter=old>\n    "port": 1,\n</parameter>\n<parameter=new>\n{\n  "a": 1\n}\n</parameter>\n'
        "<parameter=all>\ntrue\n</parameter>\n</function>\n</tool_call>"
    )
    [call] = parse_model_output(raw).tool_calls
    assert call.arguments == {"path": "a.json", "old": '    "port": 1,', "new": '{\n  "a": 1\n}', "all": True}


_FIX = 'edit("cart.py", "total = price", "total += price")'


@pytest.mark.parametrize(
    ("block", "calls"),
    [
        (_FIX, [("edit", {"path": "cart.py", "old": "total = price", "new": "total += price"})]),
        ("# Create it\nedit('a.py', 'x = 1\\n')", [("edit", {"path": "a.py", "new": "x = 1\n"})]),
        ('edit(path="a.py", new="")', [("edit", {"path": "a.py", "new": ""})]),
        ("read('a.py', 1, 20)\nrun('ls')", [("read", {"path": "a.py", "start": 1, "end": 20}), ("run", {"command": "ls"})]),
        ("fs_read('a.py')", [("read", {"path": "a.py"})]),
    ],
)
def test_calls_written_as_code_are_read(block: str, calls: list[tuple[str, dict]]) -> None:
    """Small models write the call into their answer and believe that it was made."""
    answer = f"I will fix it.\n\n```python\n{block}\n```\n\nDone."
    parsed = parse_model_output(answer, calls_as_code=True)
    assert [(tc.name, tc.arguments) for tc in parsed.tool_calls] == calls
    assert parsed.content == "I will fix it.\n\n\n\nDone."
    assert parse_model_output(answer).tool_calls == []


@pytest.mark.parametrize(
    "answer",
    [
        f"```python\nname = 'a'\n{_FIX}\n```",  # a program
        "```python\nsearch(query)\n```",
        "```python\nopen('a.py')\n```",
        "```python\nshop.edit('a', 'b', 'c')\n```",
        "```python\nread()\n```",
        "```python\nread('a.py', depth=3)\n```",
        "```python\nread('a.py', 1, 2, 3)\n```",
        "```python\nedit('a.py', 'half of it\n```",
        f"```python\n{_FIX}",  # not finished yet
        f"Use {_FIX} for that.",
        "```\n```",
    ],
)
def test_everything_else_in_an_answer_stays_text(answer: str) -> None:
    parsed = parse_model_output(answer, calls_as_code=True)
    assert parsed.tool_calls == []
    assert parsed.content == answer.strip()
