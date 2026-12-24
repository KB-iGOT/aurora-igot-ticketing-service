import json
from unittest.mock import patch, MagicMock
from langchain_core.messages import AIMessage
from app.core.graph.nodes.intake_node import intake_node

def test_intake_node_continuation():
    # If is_continuation is True, it should bypass junk detection and classification
    state = {
        "ticket_id": "test_123",
        "email": "user@gov.in",
        "message": "Continuing conversation...",
        "is_continuation": True,
        "category": "certificate",
        "route_to": "certificate_subgraph",
        "quality_reroute_count": 1
    }
    
    with patch("app.core.graph.nodes.intake_node.detect_junk") as mock_detect_junk:
        new_state = intake_node(state)
        
        # Verify that detect_junk was never called
        mock_detect_junk.assert_not_called()
        
        # Verify state preservation
        assert new_state["is_resolved"] is False
        assert new_state["escalated_to_human"] is False
        assert new_state["category"] == "certificate"
        assert new_state["route_to"] == "certificate_subgraph"
        assert len(new_state["graph_plan"]) == 1
        assert new_state["graph_plan"][0]["is_continuation"] is True

def test_intake_node_junk_detection():
    # If a message is classified as junk with high confidence, route it to junk handling
    state = {
        "ticket_id": "test_123",
        "email": "user@gov.in",
        "message": "Hello hello! How are you doing?",
        "is_continuation": False
    }
    
    with patch("app.core.graph.nodes.intake_node.detect_junk", return_value=(True, 0.9, "Irrelevant greeting")) as mock_detect, \
         patch("app.core.graph.nodes.intake_node._llm") as mock_llm:
        
        new_state = intake_node(state)
        
        mock_detect.assert_called_once_with("Hello hello! How are you doing?", ticket_id="test_123", email="user@gov.in")
        mock_llm.invoke.assert_not_called()  # Standard classification should be bypassed
        
        assert new_state["is_junk"] is True
        assert new_state["junk_reason"] == "Irrelevant greeting"
        assert new_state["category"] == "junk"
        assert new_state["main_category"] == "junk"
        assert new_state["confidence"] == 0.9
        assert new_state["is_resolved"] is True
        assert "final_response" in new_state
        assert "graph_plan" in new_state

def test_intake_node_standard_flow():
    # Standard query classification and enrichment
    state = {
        "ticket_id": "test_123",
        "email": "user@gov.in",
        "message": "I completed 'Digital Literacy' but my certificate is missing.",
        "is_continuation": False
    }
    
    mock_llm_response = MagicMock(spec=AIMessage)
    mock_llm_response.content = json.dumps({
        "category": "certificate",
        "main_category": "certificate",
        "confidence": 0.95,
        "reason": "Missing course completion certificate request."
    })
    mock_llm_response.usage_metadata = {}
    
    with patch("app.core.graph.nodes.intake_node.detect_junk", return_value=(False, 0.0, "")) as mock_detect, \
         patch("app.core.graph.nodes.intake_node.fetch_sop_categories", return_value=["certificate", "course"]) as mock_sop, \
         patch("app.core.graph.nodes.intake_node.ENABLED_CATEGORIES", ["*"]), \
         patch("app.core.graph.nodes.intake_node._llm") as mock_llm:
        
        # Mock LLM classifier response
        mock_llm.invoke.return_value = mock_llm_response
        
        new_state = intake_node(state)
        
        # Verifications
        mock_detect.assert_called_once()
        mock_sop.assert_called_once()
        mock_llm.invoke.assert_called_once()
        
        assert new_state["category"] == "certificate"
        assert new_state["main_category"] == "certificate"
        assert new_state["sop_categories"] == ["certificate", "course"]
        assert new_state["confidence"] == 0.95
        assert new_state["is_resolved"] is False
        assert new_state["enriched_context"]["classification_reason"] == "Missing course completion certificate request."


def test_intake_node_disabled_category_skips_flow():
    # If classified category is not in ENABLED_CATEGORIES, gracefully skip execution
    state = {
        "ticket_id": "test_disabled_123",
        "email": "user@gov.in",
        "message": "Enrolled in course but progress not updating.",
        "is_continuation": False
    }

    mock_llm_response = MagicMock(spec=AIMessage)
    mock_llm_response.content = json.dumps({
        "category": "course",
        "main_category": "course",
        "confidence": 0.90,
        "reason": "Course progress issue."
    })
    mock_llm_response.usage_metadata = {}

    with patch("app.core.graph.nodes.intake_node.detect_junk", return_value=(False, 0.0, "")), \
         patch("app.core.graph.nodes.intake_node.fetch_sop_categories", return_value=["certificate", "course"]), \
         patch("app.core.graph.nodes.intake_node.ENABLED_CATEGORIES", ["certificate"]), \
         patch("app.core.graph.nodes.intake_node._llm") as mock_llm:

        mock_llm.invoke.return_value = mock_llm_response

        new_state = intake_node(state)

        # Verification: flow is gracefully skipped and completed without updating Zoho
        assert new_state["category"] == "course"
        assert new_state["is_resolved"] is True
        assert new_state["is_category_disabled"] is True
        assert new_state["graph_plan"][-1]["is_category_disabled"] is True


def test_intake_node_enabled_category_continues_flow():
    # If classified category IS in ENABLED_CATEGORIES, continue normal flow
    state = {
        "ticket_id": "test_enabled_123",
        "email": "user@gov.in",
        "message": "Certificate issue.",
        "is_continuation": False
    }

    mock_llm_response = MagicMock(spec=AIMessage)
    mock_llm_response.content = json.dumps({
        "category": "certificate",
        "main_category": "certificate",
        "confidence": 0.95,
        "reason": "Certificate request."
    })
    mock_llm_response.usage_metadata = {}

    with patch("app.core.graph.nodes.intake_node.detect_junk", return_value=(False, 0.0, "")), \
         patch("app.core.graph.nodes.intake_node.fetch_sop_categories", return_value=["certificate", "course"]), \
         patch("app.core.graph.nodes.intake_node.ENABLED_CATEGORIES", ["certificate"]), \
         patch("app.core.graph.nodes.intake_node._llm") as mock_llm:

        mock_llm.invoke.return_value = mock_llm_response

        new_state = intake_node(state)

        # Verification: flow continues normally to router
        assert new_state["category"] == "certificate"
        assert new_state["is_resolved"] is False


def test_update_zoho_ticket_direct_disabled_flag():
    from app.core.tools.zoho_tools import update_zoho_ticket_direct
    with patch("app.core.tools.zoho_tools.ENABLE_ZOHO_TICKET_UPDATE", False), \
         patch("app.services.zoho_service.create_draft_reply") as mock_draft:
        res = update_zoho_ticket_direct("12345", "Resolution content")
        assert res == ""
        mock_draft.assert_not_called()


def test_intake_node_validate_email_true_checks_registration():
    state = {
        "ticket_id": "test_reg_true",
        "email": "unregistered@gov.in",
        "message": "APAR plan issue",
        "is_continuation": False
    }
    with patch("app.core.graph.nodes.intake_node.VALIDATE_EMAIL", True), \
         patch("app.core.graph.nodes.intake_node.is_domain_allowed", return_value=True), \
         patch("app.core.graph.nodes.intake_node.detect_junk", return_value=(False, 0.0, "")), \
         patch("app.core.graph.nodes.intake_node.fetch_user_info", return_value=(False, "")) as mock_fetch_user:
        new_state = intake_node(state)
        mock_fetch_user.assert_called_once_with("unregistered@gov.in")
        assert new_state["is_resolved"] is True
        assert new_state["final_response"] == ""
        assert new_state["main_category"] == "general"


def test_intake_node_validate_email_false_skips_registration_check():
    state = {
        "ticket_id": "test_reg_false",
        "email": "unregistered@gov.in",
        "message": "APAR plan issue",
        "is_continuation": False
    }
    mock_llm_response = MagicMock(spec=AIMessage)
    mock_llm_response.content = json.dumps({
        "category": "ca_apar_issue",
        "main_category": "ca_apar_issue",
        "confidence": 0.95,
        "reason": "APAR plan issue."
    })
    mock_llm_response.usage_metadata = {}

    with patch("app.core.graph.nodes.intake_node.VALIDATE_EMAIL", False), \
         patch("app.core.graph.nodes.intake_node.detect_junk", return_value=(False, 0.0, "")), \
         patch("app.core.graph.nodes.intake_node.fetch_user_info") as mock_fetch_user, \
         patch("app.core.graph.nodes.intake_node.fetch_sop_categories", return_value=["ca_apar_issue"]), \
         patch("app.core.graph.nodes.intake_node.ENABLED_CATEGORIES", ["*"]), \
         patch("app.core.graph.nodes.intake_node._llm") as mock_llm:
        mock_llm.invoke.return_value = mock_llm_response
        new_state = intake_node(state)
        mock_fetch_user.assert_not_called()
        assert new_state["category"] == "ca_apar_issue"
        assert new_state["is_resolved"] is False





# ── KB-16119: DISABLED_USE_CASES ─────────────────────────────────────────────

_OMIT = object()


def _run_intake_with_use_case(use_case, disabled_use_cases, enabled_categories=("profile_and_user_management",)):
    """Run intake_node with a classifier reply carrying *use_case* (_OMIT = field absent)."""
    payload = {
        "category": "profile_and_user_management",
        "main_category": "profile_and_user_management",
        "sub_category": "Profile Update",
        "confidence": 0.95,
        "reason": "Profile update request.",
    }
    if use_case is not _OMIT:
        payload["use_case"] = use_case

    mock_llm_response = MagicMock(spec=AIMessage)
    mock_llm_response.content = json.dumps(payload)
    mock_llm_response.usage_metadata = {}

    state = {
        "ticket_id": "test_use_case_123",
        "email": "user@gov.in",
        "message": "Please update my designation.",
        "is_continuation": False,
    }
    with patch("app.core.graph.nodes.intake_node.detect_junk", return_value=(False, 0.0, "")), \
         patch("app.core.graph.nodes.intake_node.fetch_sop_categories", return_value=["profile_and_user_management"]), \
         patch("app.core.graph.nodes.intake_node.ENABLED_CATEGORIES", list(enabled_categories)), \
         patch("app.core.graph.nodes.intake_node.DISABLED_USE_CASES", disabled_use_cases), \
         patch("app.core.graph.nodes.intake_node._llm") as mock_llm:
        mock_llm.invoke.return_value = mock_llm_response
        return intake_node(state)


def test_intake_node_disabled_use_case_skips_flow():
    new_state = _run_intake_with_use_case(
        "designation_update_request", ["designation_update_request"]
    )

    assert new_state["is_category_disabled"] is True
    assert new_state["is_resolved"] is True
    assert new_state["final_response"] == ""
    # Category/sub-category are still reported so the skip is traceable.
    assert new_state["category"] == "profile_and_user_management"
    assert new_state["sub_category"] == "profile_update"
    step = new_state["graph_plan"][-1]
    assert step["is_category_disabled"] is True


def test_intake_node_each_configured_use_case_is_skipped():
    disabled = ["designation_update_request", "profile_completion_check", "username_change_request"]
    for tag in disabled:
        assert _run_intake_with_use_case(tag, disabled)["is_category_disabled"] is True


def test_intake_node_use_case_match_is_case_and_whitespace_insensitive():
    new_state = _run_intake_with_use_case(
        "  Username_Change_Request ", ["username_change_request"]
    )
    assert new_state["is_category_disabled"] is True


def test_intake_node_use_case_skips_even_when_all_categories_enabled():
    # ENABLED_CATEGORIES=["*"] disables the category check; the use-case flag is independent.
    new_state = _run_intake_with_use_case(
        "profile_completion_check", ["profile_completion_check"], enabled_categories=("*",)
    )
    assert new_state["is_category_disabled"] is True


def test_intake_node_use_case_not_in_disabled_list_continues():
    new_state = _run_intake_with_use_case("designation_update_request", ["username_change_request"])

    assert new_state.get("is_category_disabled") is not True
    assert new_state["is_resolved"] is False
    assert new_state["sub_category"] == "profile_update"


def test_intake_node_empty_use_case_continues():
    new_state = _run_intake_with_use_case("", ["designation_update_request"])
    assert new_state.get("is_category_disabled") is not True
    assert new_state["is_resolved"] is False


def test_intake_node_missing_use_case_field_continues():
    # Older/other classifier replies omit use_case entirely.
    new_state = _run_intake_with_use_case(_OMIT, ["designation_update_request"])
    assert new_state.get("is_category_disabled") is not True
    assert new_state["is_resolved"] is False


def test_intake_node_null_use_case_continues():
    # JSON null must not crash the .strip() normalisation.
    new_state = _run_intake_with_use_case(None, ["designation_update_request"])
    assert new_state.get("is_category_disabled") is not True
    assert new_state["is_resolved"] is False


def test_intake_node_empty_disabled_list_never_skips():
    new_state = _run_intake_with_use_case("designation_update_request", [])
    assert new_state.get("is_category_disabled") is not True
    assert new_state["is_resolved"] is False


def test_intake_node_disabled_category_still_skips_with_empty_use_case():
    # The original category check must keep working alongside the new flag.
    new_state = _run_intake_with_use_case(
        "", [], enabled_categories=("ca_apar_issue",)
    )
    assert new_state["is_category_disabled"] is True


# ── Classifier prompt + shipped flag defaults ────────────────────────────────

def test_classification_prompt_requests_use_case_field():
    from app.core.utils.prompt_templates import CLASSIFICATION_PROMPT

    rendered = CLASSIFICATION_PROMPT.format(categories="a", subcategory_hint="b", message="c")
    assert '"use_case"' in rendered
    for tag in ("designation_update_request", "profile_completion_check", "username_change_request"):
        assert tag in rendered


def test_classification_prompt_keeps_bare_login_problem_out_of_access_revoked():
    """A login complaint alone must go to `general` (disabled -> out-of-scope comment),
    not to Access Revoked. Also proves the prompt still .format()s (no stray braces)."""
    from app.core.utils.prompt_templates import CLASSIFICATION_PROMPT

    rendered = CLASSIFICATION_PROMPT.format(categories="a", subcategory_hint="b", message="c")
    assert 'A login problem on its own is NOT "Access Revoked"' in rendered
    assert "Do not infer revoked access" in rendered
    # The revoked-access signals that DO keep a ticket in the Access Revoked flow stay documented.
    assert '"Not My User"' in rendered
    assert "Transfer Request" in rendered


_ALL_SOP_CATEGORIES = [
    "ca_apar_issue", "profile_and_user_management", "content_related_issue",
    "recognition_and_engagement", "general",
]
_LOGIN_MESSAGE_HI = "मेरा iGOT कर्मयोगी पोर्टल पर लॉगिन नहीं हो पा रहा है।"


def _run_intake_with_shipped_config(
    classifier_payload, message, sop_categories=None, raw_content=None, llm_error=None,
):
    """Run intake_node with a canned classifier reply and the SHIPPED ENABLED_CATEGORIES /
    DISABLED_USE_CASES (deliberately not patched), so the test follows production config.

    `raw_content` replaces the JSON reply text (e.g. a ```json fenced block); `llm_error`
    makes the classifier call raise; `sop_categories` overrides the discovered category list.
    """
    mock_llm_response = MagicMock(spec=AIMessage)
    mock_llm_response.content = raw_content if raw_content is not None else json.dumps(classifier_payload)
    mock_llm_response.usage_metadata = {}

    state = {
        "ticket_id": "test_login_kb16776",
        "email": "user@gov.in",
        "message": message,
        "is_continuation": False,
    }
    with patch("app.core.graph.nodes.intake_node.VALIDATE_EMAIL", False), \
         patch("app.core.graph.nodes.intake_node.detect_junk", return_value=(False, 0.0, "")), \
         patch("app.core.graph.nodes.intake_node.fetch_sop_categories",
               return_value=sop_categories or _ALL_SOP_CATEGORIES), \
         patch("app.core.graph.nodes.intake_node.ticket_tracker"), \
         patch("app.core.graph.nodes.intake_node._llm") as mock_llm:
        if llm_error is not None:
            mock_llm.invoke.side_effect = llm_error
        else:
            mock_llm.invoke.return_value = mock_llm_response
        return intake_node(state)


def test_login_complaint_classified_as_general_is_skipped_with_shipped_config():
    """KB-16776: a bare login complaint is classified `general`, which is not enabled, so the
    workflow is skipped (out-of-scope comment, no draft) instead of entering Access Revoked."""
    new_state = _run_intake_with_shipped_config(
        {
            "category": "general",
            "main_category": "general",
            "sub_category": "other",
            "use_case": "",
            "confidence": 0.9,
            "reason": "Login problem with no revoked-access wording.",
        },
        _LOGIN_MESSAGE_HI,
    )

    assert new_state["category"] == "general"
    assert new_state["is_category_disabled"] is True
    assert new_state["is_resolved"] is True
    assert new_state["final_response"] == ""


def test_access_revoked_ticket_still_runs_with_shipped_config():
    """KB-16776: a message with the revoked-access wording keeps the Access Revoked flow."""
    new_state = _run_intake_with_shipped_config(
        {
            "category": "profile_and_user_management",
            "main_category": "profile_and_user_management",
            "sub_category": "Access Revoked",
            "use_case": "",
            "confidence": 0.9,
            "reason": "User quotes the revoked-access message.",
        },
        "Your access has been revoked because your organization no longer identifies you as a user.",
    )

    assert new_state["category"] == "profile_and_user_management"
    assert new_state["sub_category"] == "access_revoked"
    assert not new_state.get("is_category_disabled")
    assert new_state["is_resolved"] is False


_LOGIN_ENGLISH = "not able to login to karmayogi portal"


def test_unknown_login_category_from_classifier_falls_back_to_general_and_is_skipped():
    """If the classifier invents a `login_issue` category (the old KB folder name), intake
    normalises it to `general` with capped confidence, so the ticket is still out of scope."""
    new_state = _run_intake_with_shipped_config(
        {"category": "login_issue", "main_category": "login_issue", "sub_category": "",
         "confidence": 0.95, "reason": "Login problem."},
        _LOGIN_ENGLISH,
    )

    assert new_state["category"] == "general"
    assert new_state["main_category"] == "general"
    assert new_state["confidence"] == 0.6
    assert new_state["is_category_disabled"] is True


def test_general_reply_when_general_is_not_a_discovered_category_is_still_skipped():
    new_state = _run_intake_with_shipped_config(
        {"category": "general", "main_category": "something-else", "sub_category": "other",
         "confidence": 0.9, "reason": "No SOP match."},
        _LOGIN_ENGLISH,
        sop_categories=["ca_apar_issue", "profile_and_user_management"],
    )

    assert new_state["category"] == "general"
    assert new_state["main_category"] == "general"
    assert new_state["is_category_disabled"] is True


def test_classifier_failure_defaults_to_general_and_is_skipped():
    """If the classifier call crashes, intake keeps its `general` default (never Access Revoked)."""
    new_state = _run_intake_with_shipped_config(None, _LOGIN_ENGLISH, llm_error=RuntimeError("LLM down"))

    assert new_state["category"] == "general"
    assert new_state["confidence"] == 0.5
    assert new_state["is_category_disabled"] is True


# ── Remaining intake_node branches (kept here so the module is fully covered) ──

def test_classifier_reply_wrapped_in_json_code_fence_is_parsed():
    fenced = (
        "```json\n"
        + json.dumps({"category": "general", "main_category": "general", "sub_category": "other",
                      "confidence": 0.9, "reason": "Login problem."})
        + "\n```"
    )
    new_state = _run_intake_with_shipped_config(None, _LOGIN_ENGLISH, raw_content=fenced)

    assert new_state["category"] == "general"
    assert new_state["confidence"] == 0.9
    assert new_state["is_category_disabled"] is True


def test_sub_category_returned_as_key_instead_of_label_is_resolved():
    new_state = _run_intake_with_shipped_config(
        {"category": "profile_and_user_management", "main_category": "profile_and_user_management",
         "sub_category": "access_revoked", "confidence": 0.9, "reason": "Quotes revoked access."},
        "Your access has been revoked.",
    )

    assert new_state["sub_category"] == "access_revoked"
    assert new_state["sub_category_label"] == "Access Revoked"
    assert not new_state.get("is_category_disabled")


def test_invalid_email_domain_exits_before_classification():
    state = {"ticket_id": "t-domain", "email": "user@not-allowed.example", "message": _LOGIN_ENGLISH,
             "is_continuation": False}
    with patch("app.core.graph.nodes.intake_node.VALIDATE_EMAIL", True), \
         patch("app.core.graph.nodes.intake_node.is_domain_allowed", return_value=False), \
         patch("app.core.graph.nodes.intake_node.ticket_tracker"), \
         patch("app.core.graph.nodes.intake_node._llm") as mock_llm:
        new_state = intake_node(state)

    assert new_state["is_resolved"] is True
    assert new_state["category"] == "general"
    assert new_state["final_response"] == ""
    mock_llm.invoke.assert_not_called()


def test_general_category_is_not_enabled_so_login_tickets_are_skipped():
    """The login rule relies on `general` staying outside ENABLED_CATEGORIES."""
    from app.core.utils.constants import ENABLED_CATEGORIES

    assert "general" not in ENABLED_CATEGORIES
    assert "*" not in ENABLED_CATEGORIES


def test_disabled_use_cases_defaults():
    from app.core.utils.constants import DISABLED_USE_CASES

    assert set(DISABLED_USE_CASES) == {
        "username_change_request",
    }
