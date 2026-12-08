"""The status picker is no longer a mandatory step between OCR and confirmation.

It used to be its own conversation state that accepted *nothing but* its own
buttons. Typing a status by hand matched no handler, fell through to the global
fallback, and the operator got "Hãy gửi ảnh để bắt đầu" — with the whole OCR
result thrown away.

The step is gone: the status is defaulted and can still be changed from the
correction loop, which is where the operator reviews the row anyway.
"""

import ast
import inspect
from pathlib import Path

import pytest

from bot import bootstrap, constants, states
from bot.handlers import edit_flow, field_picker_flow, scan_flow


SOURCE = Path(bootstrap.__file__).read_text(encoding="utf-8")


def test_default_status_is_one_of_the_offered_choices():
    """The default must be a value the picker can also produce."""
    values = {value for _label, _cb, value in constants.STATUS_CHOICES}

    assert constants.DEFAULT_STATUS in values


def test_default_status_is_active():
    """The value that needs no follow-up work on the machine."""
    assert constants.DEFAULT_STATUS == "Đang hoạt động"


def test_select_status_state_is_gone():
    """The state itself was removed, not merely left unreachable."""
    assert not hasattr(states, "SELECT_STATUS")


def test_status_choice_handler_is_gone():
    """Dead code would invite someone to wire the broken step back in."""
    assert not hasattr(edit_flow, "handle_status_choice") and not hasattr(scan_flow, "handle_status_choice")


def test_conversation_has_no_status_state():
    """No state in the main conversation answers `status:` callbacks alone."""
    tree = ast.parse(SOURCE)

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = getattr(func, "id", None) or getattr(func, "attr", None)
        if name != "ConversationHandler":
            continue
        for keyword in node.keywords:
            if keyword.arg != "states":
                continue
            keys = [k.id for k in keyword.value.keys if isinstance(k, ast.Name)]
            assert "SELECT_STATUS" not in keys


def test_ocr_flow_returns_confirm_result():
    """`handle_engine_choice` must land on confirmation, not a status prompt."""
    source = inspect.getsource(scan_flow.handle_engine_choice)

    assert "return CONFIRM_RESULT" in source
    assert "return SELECT_STATUS" not in source


def test_ocr_flow_does_not_ask_for_status():
    """The prompt that started the bug must not be sent any more."""
    source = inspect.getsource(scan_flow.handle_engine_choice)

    assert "Chọn trạng thái thiết bị" not in source


def test_ocr_flow_fills_the_default_status():
    """A blank status would print "—" in the summary and write an empty cell."""
    source = inspect.getsource(scan_flow.handle_engine_choice)

    assert "DEFAULT_STATUS" in source


def test_status_picker_still_exists_in_the_correction_loop():
    """Removing the step must not remove the ability to set a status."""
    source = inspect.getsource(field_picker_flow._ask_next_field)

    assert "status_keyboard()" in source


def test_status_picker_still_exists_in_the_field_menu():
    source = inspect.getsource(field_picker_flow._prompt_field)

    assert "status_keyboard()" in source


def test_status_is_still_an_editable_field():
    """The correction loop must still walk over `status`."""
    keys = [key for _label, key in constants.FIELDS]

    assert "status" in keys


def test_status_callback_handler_is_still_registered():
    """The picker's buttons are answered from EDIT_FIELD / EDIT_PICK."""
    assert "handle_status_callback" in SOURCE
    assert 'pattern="^status:"' in SOURCE


@pytest.mark.parametrize("value", [v for _l, _c, v in constants.STATUS_CHOICES])
def test_every_choice_is_reachable_by_callback(value):
    """Each offered value maps back from exactly one button."""
    callbacks = [cb for _l, cb, v in constants.STATUS_CHOICES if v == value]

    assert len(callbacks) == 1
    assert constants.STATUS_BY_CALLBACK[callbacks[0]] == value
