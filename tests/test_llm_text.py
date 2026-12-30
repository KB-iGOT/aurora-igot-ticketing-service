"""
Tests for the Gemini connector upgrade:
  * newer models/connectors return `response.content` as a list of blocks instead
    of a str, so every place that reads a reply must accept that shape;
  * a tool call's `thought_signature` must be sent back on the next turn.
"""
import json
from unittest.mock import patch

from google.genai import types
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from langchain_google_genai import ChatGoogleGenerativeAI

from app.core.graph.main_graph import quality_gate_node
from app.core.graph.nodes.intake_node import intake_node
from app.core.graph.subgraphs.content_related_subgraph import ContentRelatedSubgraph
from app.core.graph.ticket_store import ticket_store
from app.core.utils.constants import MODEL_NO_THINKING
from app.core.utils.helpers import detect_junk, llm_text

BASE = "app.core.graph.subgraphs.base_subgraph"
CONTENT = "app.core.graph.subgraphs.content_related_subgraph"


def _list_reply(text: str) -> AIMessage:
    return AIMessage(content=[{"type": "text", "text": text, "extras": {"signature": "abc"}}])


def _subgraph_state() -> dict:
    return {
        "ticket_id": "test_123",
        "email": "user@gov.in",
        "message": "My course progress is stuck at 90%.",
        "main_category": "content_related_issue",
        "sub_category": "course_program_progress_issue",
        "retry_count": 0,
    }


def test_llm_text_returns_plain_string_unchanged():
    assert llm_text(AIMessage(content="hello")) == "hello"


def test_llm_text_joins_text_blocks_and_skips_others():
    reply = AIMessage(content=[
        {"type": "thinking", "thinking": "internal reasoning"},
        {"type": "text", "text": "Hello ", "extras": {"signature": "abc"}},
        "world",
    ])
    assert llm_text(reply) == "Hello world"


def test_junk_detection_reads_list_reply():
    reply = _list_reply(json.dumps({"is_junk": True, "confidence": 0.9, "reason": "Spam"}))

    with patch("app.core.utils.helpers._llm") as mock_llm:
        mock_llm.invoke.return_value = reply

        assert detect_junk("Win a free prize now") == (True, 0.9, "Spam")


def test_classification_reads_list_reply():
    reply = _list_reply(json.dumps({
        "category": "content_related_issue",
        "main_category": "content_related_issue",
        "confidence": 0.95,
        "reason": "Certificate not received.",
    }))
    state = {
        "ticket_id": "test_123",
        "email": "user@gov.in",
        "message": "I completed the course but my certificate is missing.",
        "is_continuation": False,
    }

    with patch("app.core.graph.nodes.intake_node.VALIDATE_EMAIL", False), \
         patch("app.core.graph.nodes.intake_node.detect_junk", return_value=(False, 0.0, "")), \
         patch("app.core.graph.nodes.intake_node.ticket_tracker"), \
         patch("app.core.graph.nodes.intake_node.token_tracker"), \
         patch("app.core.graph.nodes.intake_node._llm") as mock_llm:
        mock_llm.invoke.return_value = reply

        new_state = intake_node(state)

    assert new_state["category"] == "content_related_issue"
    assert new_state["confidence"] == 0.95
    assert not new_state.get("is_category_disabled")


def test_plan_reads_list_reply():
    with patch(f"{BASE}._llm") as mock_llm, \
         patch(f"{BASE}.ticket_tracker"), \
         patch(f"{BASE}.token_tracker"):
        mock_llm.invoke.return_value = _list_reply("1. Check the enrolment.")

        new_state = ContentRelatedSubgraph().plan_node(_subgraph_state())

    assert new_state["plan"] == "1. Check the enrolment."


def test_decide_reads_list_reply():
    reply = _list_reply(json.dumps({"resolved": True, "draft": "Your progress is updated."}))

    with patch(f"{BASE}._llm") as mock_llm, \
         patch(f"{BASE}.ticket_tracker"), \
         patch(f"{BASE}.token_tracker"):
        mock_llm.invoke.return_value = reply

        new_state = ContentRelatedSubgraph().decide_node(_subgraph_state())

    assert new_state["is_resolved"] is True
    assert new_state["resolution_draft"] == "Your progress is updated."


def test_course_name_check_reads_list_reply():
    reply = _list_reply(json.dumps({"name_mentioned": False}))

    with patch(f"{CONTENT}._llm") as mock_llm, \
         patch(f"{CONTENT}.token_tracker"):
        mock_llm.invoke.return_value = reply

        # A failed read answers False, so True proves the reply was parsed.
        assert ContentRelatedSubgraph()._item_name_missing(_subgraph_state()) is True


def test_quality_gate_reads_list_reply():
    reply = _list_reply(json.dumps({"has_repetition": True, "reason": "Two greetings."}))
    state = {
        "ticket_id": "test_123",
        "final_response": "Hi there, Hi there, your progress is updated.",
        "is_resolved": True,
        "needs_clarification": False,
    }

    with patch("app.core.graph.main_graph._llm_quality") as mock_llm, \
         patch("app.core.graph.main_graph.ticket_tracker"):
        mock_llm.invoke.return_value = reply

        new_state = quality_gate_node(state)

    # A failed read lets the gate pass, so a failed gate proves the reply was parsed.
    assert new_state["quality_passed"] is False


def test_follow_up_check_reads_list_reply():
    reply = _list_reply(json.dumps({"reply": True, "reason": "Answers the question."}))
    open_ticket = {"clarification_question": "Which course is it?", "messages": []}

    with patch("app.core.graph.ticket_store._llm") as mock_llm:
        mock_llm.invoke.return_value = reply

        # A failed read answers False, so True proves the reply was parsed.
        assert ticket_store.is_continuation_reply(open_ticket, "Cyber Security Basics") is True


@tool
def get_colour(item: str) -> str:
    """Return the colour of an item."""
    return "blue"


def _gemini_response(part: types.Part) -> types.GenerateContentResponse:
    content = types.Content(role="model", parts=[part])
    return types.GenerateContentResponse(
        candidates=[types.Candidate(content=content, finish_reason=types.FinishReason.STOP)]
    )


def test_tool_call_signature_is_sent_back_on_the_next_turn():
    """Gemini rejects the second turn with a 400 if the connector drops the signature."""
    llm = ChatGoogleGenerativeAI(model=MODEL_NO_THINKING, google_api_key="dummy")
    tool_call = types.Part(
        function_call=types.FunctionCall(name="get_colour", args={"item": "pen"}),
        thought_signature=b"sig",
    )
    replies = [_gemini_response(tool_call), _gemini_response(types.Part(text="Blue."))]

    with patch.object(llm.client.models, "generate_content", side_effect=replies) as api:
        bound = llm.bind_tools([get_colour])
        messages = [HumanMessage(content="What colour is the pen?")]
        first = bound.invoke(messages)
        messages += [first, ToolMessage(content="blue", tool_call_id=first.tool_calls[0]["id"])]
        bound.invoke(messages)

    sent = api.call_args.kwargs["contents"]
    signatures = [part.thought_signature for c in sent for part in c.parts if part.function_call]
    assert signatures == [b"sig"]
