"""Gemini adapter, key-free: history mapping and stream parsing against a fake client."""

import base64
from types import SimpleNamespace

from google.genai import types

from servicing.runtime.gemini_llm import GeminiLLM, declaration, to_contents
from servicing.runtime.llm import TextDelta, ToolCallsRequested
from servicing.runtime.messages import AssistantMsg, ToolCall, ToolResultMsg, UserMsg
from servicing.tools.base import Card, Proposal, ToolResult, ToolStatus
from servicing.tools.loans import LOAN_TOOLS


def result(name: str) -> ToolResultMsg:
    r = ToolResult(
        status=ToolStatus.OK,
        data={"emi": 25575.0},
        card=Card(kind="kv", title="t", rows=[["a", "b"]]),
        proposal=Proposal(action="x", account_id="A", params={}, title="t", rows=[], prompt="p", requires_otp=False),
    )
    return ToolResultMsg(call_id="c", name=name, args={}, result=r)


def test_history_maps_to_gemini_contents():
    sig = base64.b64encode(b"opaque").decode()
    history = [
        UserMsg(text="Why did my EMI go up?"),
        AssistantMsg(
            text="",
            tool_calls=[
                ToolCall(id="1", name="get_rate_history", args={}, signature=sig),
                ToolCall(id="2", name="get_loan_summary", args={}),
            ],
        ),
        result("get_rate_history"),
        result("get_loan_summary"),
        AssistantMsg(text=""),  # an empty turn (e.g. everything dropped) is skipped
        AssistantMsg(text="Your EMI is ₹25,575."),
    ]
    contents = to_contents(history)
    assert [c.role for c in contents] == ["user", "model", "user", "model"]
    calls = contents[1].parts
    assert [p.function_call.name for p in calls] == ["get_rate_history", "get_loan_summary"]
    assert calls[0].thought_signature == b"opaque" and calls[1].thought_signature is None
    responses = contents[2].parts  # both results of the parallel step, together
    assert [p.function_response.name for p in responses] == ["get_rate_history", "get_loan_summary"]
    sent = responses[0].function_response.response
    assert sent["data"] == {"emi": 25575.0} and "card" not in sent and "proposal" not in sent


def test_tool_schemas_are_plain_json_schema():
    d = declaration(next(t for t in LOAN_TOOLS if t.name == "simulate_prepayment"))
    assert d.parameters_json_schema["properties"]["mode"]["enum"] == ["reduce_tenure", "reduce_emi"]
    assert "title" not in d.parameters_json_schema


class FakeClient:
    def __init__(self, chunks):
        async def generate_content_stream(**kwargs):
            self.request = kwargs

            async def gen():
                for c in chunks:
                    yield c

            return gen()

        self.aio = SimpleNamespace(models=SimpleNamespace(generate_content_stream=generate_content_stream))


def chunk(*parts: types.Part) -> types.GenerateContentResponse:
    return types.GenerateContentResponse(
        candidates=[types.Candidate(content=types.Content(role="model", parts=list(parts)))]
    )


async def test_stream_yields_text_then_one_batch_of_tool_calls():
    client = FakeClient(
        [
            chunk(types.Part(text="Let me "), types.Part(text="(thinking)", thought=True)),
            chunk(types.Part(text="check.")),
            chunk(
                types.Part(function_call=types.FunctionCall(name="get_rate_history", args={}), thought_signature=b"s"),
                types.Part(function_call=types.FunctionCall(name="simulate_prepayment", args={"amount": 50000})),
            ),
        ]
    )
    llm = GeminiLLM("unused", "gemini-test", client=client)
    events = [e async for e in llm.stream("system", [UserMsg(text="hi")], LOAN_TOOLS)]
    assert [e.text for e in events if isinstance(e, TextDelta)] == ["Let me ", "check."]  # thoughts aren't said
    [batch] = [e for e in events if isinstance(e, ToolCallsRequested)]
    assert [(c.name, c.args) for c in batch.calls] == [
        ("get_rate_history", {}),
        ("simulate_prepayment", {"amount": 50000}),
    ]
    assert batch.calls[0].signature == base64.b64encode(b"s").decode()
    config = client.request["config"]
    assert config.automatic_function_calling.disable and config.system_instruction == "system"
    assert llm.label == "gemini:gemini-test"
