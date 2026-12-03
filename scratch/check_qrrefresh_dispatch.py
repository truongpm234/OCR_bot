"""Drive the real `Application` handler chain for `/qrrefresh` -> "Má»™t mÃ¡y".

The previous fix declared `QRREFRESH_ENTER_CODE` in `conv_handler`, which made
`check_update` succeed *if* the state were stored. It never was: the scope
callback is answered by the **global** `CallbackQueryHandler` registered after
the conversation, and a plain handler's return value is discarded â€” only
`ConversationHandler.handle_update` calls `_update_state`. So the conversation
stayed at its entry-point state, the typed code matched no handler, and the
global `handle_unexpected_text` fallback answered "HÃ£y gá»­i áº£nh Ä‘á»ƒ báº¯t Ä‘áº§u".

This script builds the same handler list `__main__` builds and pushes updates
through `Application.process_update`, so it exercises the real dispatch order.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "123456:TEST-TOKEN")

import initbot  # noqa: E402
from telegram import Chat, Message, Update, User  # noqa: E402
from telegram.ext import Application, ConversationHandler  # noqa: E402

# `Message.reply_text` copies the incoming message, which needs fields a
# hand-built `Message` does not carry. Stub it: the dispatch logic under test
# only cares about the state a handler returns, not the text it sends.
SENT = []


async def _fake_reply_text(self, text, **kwargs):
    SENT.append(text)
    return self


Message.reply_text = _fake_reply_text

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


USER = User(id=1, first_name="T", is_bot=False)
CHAT = Chat(id=1, type="private")
KEY = (1, 1)


def text_update(text, bot=None):
    msg = Message(message_id=1, date=None, chat=CHAT, from_user=USER, text=text)
    if bot is not None:
        msg.set_bot(bot)
    return Update(update_id=1, message=msg)


def callback_update(data, bot=None):
    from telegram import CallbackQuery

    msg = Message(message_id=1, date=None, chat=CHAT, from_user=USER, text="x")
    if bot is not None:
        msg.set_bot(bot)
    return Update(
        update_id=1,
        callback_query=CallbackQuery(
            id="1", from_user=USER, chat_instance="ci", data=data, message=msg
        ),
    )


def build_app():
    """The handler list `__main__` registers, in the same order."""
    app = Application.builder().token("123456:TEST-TOKEN").build()

    # The handlers call `query.answer()` / `query.edit_message_text()` /
    # `message.reply_text()`, which would hit the real Telegram API. Stub the
    # transport so the dispatch logic is exercised without a network round-trip.
    # The stub must return a real `Message`: PTB parses the response body.
    async def _noop(*args, **kwargs):
        return Message(message_id=1, date=None, chat=CHAT, from_user=USER, text="ok")

    app.bot._unfreeze()
    app.bot._post = _noop
    app.bot._do_post = _noop
    # `CommandHandler.check_update` reads `bot.username` to strip `/cmd@botname`.
    app.bot._bot_user = User(id=123456, first_name="TestBot", is_bot=True, username="testbot")
    app.bot._freeze()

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
        allow_reentry=True,
        name="qrrefresh_conversation",
    )
    app.add_handler(qr_conv)
    app.add_handler(initbot.conv_handler)
    app.add_handler(
        initbot.MessageHandler(
            initbot.filters.TEXT & ~initbot.filters.COMMAND,
            initbot.handle_unexpected_text,
        )
    )
    return app, qr_conv


def run(app, update):
    """`process_update` needs an initialised Application."""

    async def _go():
        # `initialize()` would call `getMe`; the dispatch logic under test does
        # not need it, so mark the app ready by hand.
        app._initialized = True
        try:
            await app.process_update(update)
        finally:
            app._initialized = False

    asyncio.run(_go())


def run_debug(app, update, label):
    """Same as `run`, but reports what the handler chain decided."""
    async def _go():
        app._initialized = True
        try:
            for group, handlers in app.handlers.items():
                for handler in handlers:
                    result = handler.check_update(update)
                    print(f"    [{label}] group {group} {type(handler).__name__} -> {result!r}")
            await app.process_update(update)
        finally:
            app._initialized = False

    asyncio.run(_go())


def run_traced(app, update, label):
    """Run one update and surface any exception the error handler swallowed."""
    import traceback

    async def _go():
        app._initialized = True
        try:
            for group, handlers in app.handlers.items():
                for handler in handlers:
                    check = handler.check_update(update)
                    if check is None or check is False:
                        continue
                    print(f"    [{label}] {type(handler).__name__} handles it")
                    context = app.context_types.context.from_update(update, app)
                    await context.refresh_data()
                    try:
                        new_state = await handler.handle_update(update, app, check, context)
                        print(f"    [{label}] returned state {new_state!r}")
                    except Exception:
                        print(f"    [{label}] RAISED:")
                        traceback.print_exc()
                    break
        finally:
            app._initialized = False

    asyncio.run(_go())


def command_update(text, bot=None):
    """A real `/command` message â€” `CommandHandler` reads `message.entities`."""
    from telegram import MessageEntity

    command = text.split()[0]
    msg = Message(
        message_id=1,
        date=None,
        chat=CHAT,
        from_user=USER,
        text=text,
        entities=[MessageEntity(type="bot_command", offset=0, length=len(command))],
    )
    if bot is not None:
        msg.set_bot(bot)
    return Update(update_id=1, message=msg)


def main():
    app, qr_conv = build_app()

    print("=== 1. `/qrrefresh` must leave the conversation waiting ===")
    run_traced(app, command_update("/qrrefresh", app.bot), "cmd")
    stored = qr_conv._conversations.get(KEY)
    check(
        "state stored after /qrrefresh",
        stored == initbot.QRREFRESH_ENTER_CODE,
        f"stored={stored!r} (None means the command returned no state, so the "
        f"conversation ended and the buttons belong to nobody)",
    )

    print("\n=== 2. Tapping 'Má»™t mÃ¡y' must keep the state ===")
    run(app, callback_update(initbot.CB_QRREFRESH_ONE, app.bot))
    stored = qr_conv._conversations.get(KEY)
    check(
        "state still QRREFRESH_ENTER_CODE after the button",
        stored == initbot.QRREFRESH_ENTER_CODE,
        f"stored={stored!r} (None means a plain handler answered the callback "
        f"and its return value was discarded)",
    )

    print("\n=== 3. The typed code must reach the refresh handler ===")
    reached = []
    original = initbot.handle_qrrefresh_code_input

    async def spy(update, context):
        reached.append((update.message.text or "").strip())
        return ConversationHandler.END

    initbot.handle_qrrefresh_code_input = spy
    try:
        app2, qr_conv2 = build_app()
        run(app2, command_update("/qrrefresh", app2.bot))
        run(app2, callback_update(initbot.CB_QRREFRESH_ONE, app2.bot))
        run(app2, text_update("B22402359", app2.bot))
    finally:
        initbot.handle_qrrefresh_code_input = original

    check(
        "handle_qrrefresh_code_input received the code",
        reached == ["B22402359"],
        f"reached={reached} (empty means the text fell through to the fallback)",
    )

    print("\n=== 4. The fallback must NOT answer a code in this state ===")
    replies = []
    original_unexpected = initbot.handle_unexpected_text

    async def spy_unexpected(update, context):
        replies.append(update.message.text)
        return await original_unexpected(update, context)

    initbot.handle_unexpected_text = spy_unexpected
    try:
        app3, qr_conv3 = build_app()
        run(app3, command_update("/qrrefresh", app3.bot))
        run(app3, callback_update(initbot.CB_QRREFRESH_ONE, app3.bot))
        run(app3, text_update("B22402359", app3.bot))
    finally:
        initbot.handle_unexpected_text = original_unexpected

    check(
        "fallback did not fire",
        replies == [],
        f"fallback saw {replies}",
    )

    print("\n=== 5. `/qrrefresh <mÃ£>` still skips the picker ===")
    reached2 = []
    original2 = initbot.handle_qrrefresh_code_input

    async def spy2(update, context):
        reached2.append((update.message.text or "").strip())
        return ConversationHandler.END

    initbot.handle_qrrefresh_code_input = spy2
    try:
        app4, qr_conv4 = build_app()
        run(app4, command_update("/qrrefresh B22402359", app4.bot))
    finally:
        initbot.handle_qrrefresh_code_input = original2

    check(
        "the code in the command is not treated as a chat message",
        reached2 == [],
        f"reached={reached2}",
    )
    check(
        "conversation ended after the direct run",
        qr_conv4._conversations.get(KEY) is None,
        qr_conv4._conversations,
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
