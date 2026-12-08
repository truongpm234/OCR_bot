"""Adapter shims for adapting text updates to CallbackQuery-like interfaces."""


class _MessageShim:
    """Minimal stand-in for a callback query holding only ``.message``.

    The validation/save helpers expect a ``CallbackQuery`` so they can call
    ``query.edit_message_text``, read ``query.message.chat_id`` **and**
    ``query.from_user.id`` (used for per-user location defaults). A note typed
    as plain text has no callback query, so this adapts the message without
    duplicating those helpers.
    """

    def __init__(self, message, from_user=None):
        self.message = message
        # ``_save_ocr_data`` reads ``query.from_user.id`` to look up the
        # operator's default position. Borrow it from the chat when no explicit
        # user was passed, and fall back to a stub so a missing user can never
        # turn a successful save into an AttributeError.
        self.from_user = from_user or getattr(message, "from_user", None) or _AnonymousUser()

    async def edit_message_text(self, *args, **kwargs):
        # The save flow only needs the *chat*; sending a fresh message keeps
        # behaviour identical from the operator's point of view.
        return await self.message.reply_text(*args, **kwargs)


class _AnonymousUser:
    """Placeholder for ``from_user`` when the origin is not a real user.

    Only ``.id`` is ever read (to look up a saved default position). ``0`` means
    "no user", so the lookup returns nothing instead of raising.
    """

    id = 0
