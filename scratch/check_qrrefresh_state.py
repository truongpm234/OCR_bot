"""Reproduce the `/qrrefresh` -> "Một máy" -> type code dead end.

The operator picks "🔍 Một máy theo mã MMTB", the bot asks for the code, they
type it — and get "⚠️ Hãy gửi ảnh để bắt đầu" instead of a refresh.

Cause: `handle_qrrefresh_scope_callback` returns `QRREFRESH_ENTER_CODE`, but
that state is only declared inside the `/qrrefresh` ConversationHandler. The
main `conv_handler` (photo / `/f` / `/n`) is registered *after* it and has no
entry for that state, so PTB's `check_update` returns `None` for the text
message and the global `handle_unexpected_text` fallback answers instead.

This script drives the real handler objects, so it fails on the current code
and passes once the state is reachable.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "123456:TEST-TOKEN")

import initbot  # noqa: E402
from telegram.ext import ConversationHandler  # noqa: E402

PASSED = 0
FAILED = []


def check(label, condition, detail=""):
    global PASSED
    if condition:
        PASSED += 1
        print(f"  [OK  ] {label}")
    else:
        FAILED.append(label)
        print(f"  [FAIL] {label}" + (f"  -> {detail}" if detail else ""))


class FakeMessage:
    def __init__(self, text=""):
        self.text = text
        self.replies = []
        self.chat_id = 1

    async def reply_text(self, text, **kwargs):
        self.replies.append(text)
        return self


class FakeQuery:
    def __init__(self, data):
        self.data = data
        self.message = FakeMessage()
        self.answered = False
        self.edits = []

    async def answer(self):
        self.answered = True

    async def edit_message_text(self, text, **kwargs):
        self.edits.append(text)
        self.message.replies.append(text)
        return self


def _real_update(text="", query_data=None):
    """A genuine `telegram.Update` — `check_update` rejects duck-typed fakes."""
    from telegram import Chat, Message, Update, User

    user = User(id=1, first_name="T", is_bot=False)
    chat = Chat(id=1, type="private")
    if query_data is not None:
        from telegram import CallbackQuery

        msg = Message(message_id=1, date=None, chat=chat, from_user=user, text="x")
        return Update(
            update_id=1,
            callback_query=CallbackQuery(
                id="1", from_user=user, chat_instance="ci", data=query_data, message=msg
            ),
        )
    msg = Message(message_id=1, date=None, chat=chat, from_user=user, text=text)
    return Update(update_id=1, message=msg)


class FakeUpdate:
    def __init__(self, message=None, query=None):
        self.message = message
        self.callback_query = query
        self.effective_user = type("U", (), {"id": 1})()
        self.effective_chat = type("C", (), {"id": 1})()
        self.channel_post = None
        self.edited_channel_post = None


class FakeContext:
    def __init__(self, args=None):
        self.args = args or []
        self.user_data = {}
        self.chat_data = {}


def _build_handlers():
    """The same ConversationHandlers `__main__` registers, in the same order."""
    qr_conv = ConversationHandler(
        entry_points=[
            initbot.CommandHandler(
                ["qrrefresh", "taoqrcode", "refreshqr"], initbot.qrrefresh_cmd
            ),
        ],
        states={
            initbot.QRREFRESH_ENTER_CODE: [
                initbot.CallbackQueryHandler(
                    initbot.handle_qrrefresh_scope_callback, pattern="^qrrefresh:"
                ),
                initbot.MessageHandler(
                    initbot.filters.TEXT & ~initbot.filters.COMMAND,
                    initbot.handle_qrrefresh_code_input,
                ),
            ],
        },
        fallbacks=[initbot.CommandHandler("cancel", initbot.cancel)],
        per_message=False,
        name="qrrefresh_conversation",
    )
    return qr_conv


def main():
    print("=== 1. The picker asks for a code ===")
    qr_conv = _build_handlers()

    query = FakeQuery(initbot.CB_QRREFRESH_ONE)
    update = FakeUpdate(query=query)
    ctx = FakeContext()

    state = asyncio.run(
        initbot.handle_qrrefresh_scope_callback(update, ctx)
    )
    check("callback returns QRREFRESH_ENTER_CODE", state == initbot.QRREFRESH_ENTER_CODE, state)
    check("bot asks for Mã MMTB", any("Mã MMTB" in r for r in query.edits), query.edits)

    print("\n=== 2. The typed code must reach a conversation that knows the state ===")
    # This is what PTB does on the next update: ask every registered handler
    # whether it wants the message, in registration order.
    text_update = _real_update("B22402359")

    # PTB keeps the state in the handler's own `_conversations` dict, keyed by
    # (chat_id, user_id). The picker returned QRREFRESH_ENTER_CODE, so that is
    # what is stored now.
    key = (1, 1)
    qr_conv._conversations[key] = initbot.QRREFRESH_ENTER_CODE

    wanted = qr_conv.check_update(text_update)
    check(
        "qrrefresh conversation accepts the typed code",
        wanted is not None,
        "check_update returned None -> the text falls through to the global fallback",
    )

    print("\n=== 3. The main conv_handler must also accept it ===")
    # The picker's state is stored under the qrrefresh conversation name, but
    # `conv_handler` is the one that owns the photo/`/f`/`/n` flow and is
    # registered after it. If it does not declare QRREFRESH_ENTER_CODE, the
    # text is dropped here and the global fallback answers instead.
    main_conv = initbot.conv_handler
    main_conv._conversations[key] = initbot.QRREFRESH_ENTER_CODE
    main_wants = main_conv.check_update(text_update)
    check(
        "main conv_handler routes the code to handle_qrrefresh_code_input",
        main_wants is not None,
        "check_update returned None -> 'Hãy gửi ảnh để bắt đầu'",
    )
    if main_wants is not None:
        handler = main_wants[2]
        check(
            "the handler is handle_qrrefresh_code_input",
            handler.callback is initbot.handle_qrrefresh_code_input,
            getattr(handler.callback, "__name__", handler.callback),
        )

    print("\n=== 4. The global fallback is what answers today ===")
    msg = FakeMessage("B22402359")
    asyncio.run(initbot.handle_unexpected_text(FakeUpdate(message=msg), FakeContext()))
    check(
        "fallback says 'Hãy gửi ảnh' (the reported symptom)",
        any("Hãy gửi ảnh" in r for r in msg.replies),
        msg.replies,
    )

    print("\n=== 5. Registration order in __main__ ===")
    import inspect

    src = inspect.getsource(initbot)
    qr_pos = src.find('name="qrrefresh_conversation"')
    main_pos = src.find("app.add_handler(conv_handler)")
    check(
        "qrrefresh conversation is registered before conv_handler",
        qr_pos != -1 and main_pos != -1 and qr_pos < main_pos,
        f"qrrefresh at {qr_pos}, conv_handler at {main_pos}",
    )

    print(f"\nRESULT: {PASSED} passed, {len(FAILED)} failed")
    if FAILED:
        for name in FAILED:
            print(f"  FAILED: {name}")
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
