"""General command handlers, menu buttons, guide, equipment list, and fallback text."""

import asyncio
import html
import logging
import re

from telegram import Update
from telegram.ext import ContextTypes, ConversationHandler

from bot.config import LIST_PER_PAGE, PADDLE_ENABLED
from bot.handlers import qr_flow
from bot.runtime import sheet_service
from bot.services import equipment_list_service as _list_service
from bot.services import model_lookup_service as _model_lookup
from bot.services.settings_service import (
    get_user_location,
    load_user_config,
    save_user_location,
)
from bot.states import BotState
from bot.ui.keyboards import (
    _guide_keyboard,
    _list_workshop_keyboard,
    show_main_menu,
)
from bot.ui.messages import GUIDE_SECTIONS
from bot.utils.kv import _normalize


async def ws_redirect_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🏭 Lệnh <code>/ws</code> đã được thay thế. Vui lòng sử dụng lệnh <code>/x</code> để thiết lập cấu hình Xưởng chính, Tổ/Xưởng và Vị trí thông qua màn hình lựa chọn.",
        parse_mode="HTML"
    )

# ─────────────────────────────────────────────
# /col or /l command — set persistent Vị trí
# ─────────────────────────────────────────────
async def set_location_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    match = re.match(r'^/(?:col|l)(?:\s+(.+))?$', text, re.IGNORECASE)

    location_value = match.group(1).strip() if (match and match.group(1)) else ""
    user_id = update.effective_user.id

    if location_value:
        save_user_location(user_id, location_value, context)
        safe_val = html.escape(location_value)
        await update.message.reply_text(
            f"📍 Đã thiết lập vị trí mặc định là: <b>{safe_val}</b>\n"
            "Giá trị này sẽ được tự động áp dụng và ghi đè lên vị trí khi OCR kết thúc.",
            parse_mode="HTML",
        )
        return ConversationHandler.END
    else:
        current_location = get_user_location(user_id)
        if current_location:
            safe_curr = html.escape(current_location)
            await update.message.reply_text(
                f"📍 Vị trí mặc định hiện tại của bạn: <b>{safe_curr}</b>\n\n"
                "Vui lòng nhập vị trí mới muốn thiết lập (hoặc gửi /cancel để huỷ):",
                parse_mode="HTML",
            )
        else:
            await update.message.reply_text(
                "📍 Bạn chưa thiết lập vị trí mặc định.\n\n"
                "Vui lòng nhập vị trí mới muốn thiết lập (hoặc gửi /cancel để huỷ):",
                parse_mode="HTML",
            )
        context.user_data["waiting_for_location"] = True
        return ConversationHandler.END


# ─────────────────────────────────────────────
# Location Adjustment Buttons Helpers & Callback
# ─────────────────────────────────────────────
async def handle_position_adjustment_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    
    chosen_pos = query.data.split(":", 1)[1]
    user_id = query.from_user.id
    
    save_user_location(user_id, chosen_pos, context)
    
    original_text = query.message.text
    
    success_header = "✅ <b>Đã lưu thông tin vào Google Sheets!</b>"
    if "Thông tin đã xác nhận" in original_text:
        success_header = "✅ <b>Thông tin đã xác nhận và lưu vào Google Sheets!</b>"
    elif "Dữ liệu đã sửa" in original_text:
        success_header = "✅ <b>Dữ liệu đã sửa được lưu thành công vào Google Sheets!</b>"
    elif "Đã cập nhật thành công mã MMTB" in original_text:
        match = re.search(r"mã MMTB (\S+)", original_text)
        if match:
            success_header = f"✅ <b>Đã cập nhật thành công mã MMTB <code>{html.escape(match.group(1))}</code> vào Google Sheets!</b>"
        else:
            success_header = "✅ <b>Đã cập nhật thành công mã MMTB vào Google Sheets!</b>"
            
    suffix = "Gửi ảnh mới hoặc dùng /f để tiếp tục." if "/f" in original_text else "Gửi ảnh mới để tiếp tục."
    
    safe_val = html.escape(chosen_pos)
    await query.edit_message_text(
        text=(
            f"{success_header}\n\n"
            f"📍 <b>Đã thiết lập vị trí mặc định mới:</b> <code>{safe_val}</code>\n\n"
            f"{suffix}"
        ),
        parse_mode="HTML"
    )


# ─────────────────────────────────────────────

# ─────────────────────────────────────────────

async def top10_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """`/top10 [reload]` — show or reload the machine-name templates.

    The templates live in their own sheet tab and are cached in RAM, which is
    what makes the suggestion list free to show. The cost of that cache is that
    an edit to the tab is invisible until the bot restarts — this command is
    the escape hatch, so the operator never has to.

    ``/top10`` alone only reads the cache (no network call); ``/top10 reload``
    re-reads the tab.
    """
    from bot.services import top_names_service

    arg = (context.args[0].strip().lower() if context.args else "")

    if arg in ("reload", "nap", "nạp", "tailai", "tải lại"):
        templates = top_names_service.load_cached(force=True)
        await asyncio.to_thread(_model_lookup.load_cached, True)
        header = "🔄 <b>Đã nạp lại danh sách mẫu máy</b>"
    else:
        templates = top_names_service.load_cached()
        header = "📋 <b>Danh sách mẫu máy</b>"

    if not templates:
        await update.message.reply_text(
            f"{header}\n\n"
            "Chưa có mẫu máy nào.\n\n"
            "Mở tab <b>Danh sách các mẫu máy</b> trong Google Sheets và điền:\n"
            "<code>A</code> = TÊN MÁY · <code>B</code> = MODEL · "
            "<code>C</code> = XƯỞNG\n"
            "Dòng 1 là tiêu đề, dữ liệu từ dòng 2.\n\n"
            "Điền xong chạy <code>/top10 reload</code> để bot đọc lại.",
            parse_mode="HTML",
        )
        return ConversationHandler.END

    lines = [header, ""]
    for i, template in enumerate(templates, start=1):
        name = html.escape(template.get("name") or "")
        model = (template.get("model") or "").strip()
        workshop = (template.get("workshop") or "").strip()
        detail = " · ".join(
            part for part in (f"<code>{html.escape(model)}</code>" if model else "",
                              html.escape(workshop) if workshop else "")
            if part
        )
        lines.append(f"{i}. <b>{name}</b>" + (f" — {detail}" if detail else ""))

    lines += [
        "",
        f"<i>{len(templates)} mẫu. Khi thêm máy bằng /n, bấm một mẫu để điền "
        "sẵn tên và model.</i>",
        "",
        "Sửa tab xong, chạy <code>/top10 reload</code> để bot đọc lại.",
    ]

    await update.message.reply_text("\n".join(lines), parse_mode="HTML")
    return ConversationHandler.END


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Read the deep-link payload BEFORE clearing user_data: a QR scan opens
    # https://t.me/<bot>?start=<Mã MMTB> and Telegram hands us the code in
    # context.args.
    deep_link_code = (context.args[0] if context.args else "").strip()

    context.user_data.clear()
    user_id = update.effective_user.id
    load_user_config(user_id, context)
    context.user_data["bot_state"] = BotState.NORMAL

    if deep_link_code:
        return await qr_flow._handle_start_deeplink(update, context, deep_link_code)


    current_factory = html.escape(context.user_data.get("factory") or "Chưa thiết lập ❌")
    current_workshop = html.escape(context.user_data.get("workshop") or "Chưa thiết lập ❌")
    current_position = html.escape(context.user_data.get("current_position") or "Chưa thiết lập ❌")
    
    await show_main_menu(
        update.message,
        "👋 <b>Chào mừng đến với Equipment OCR Bot!</b>\n\n"
        "⚙️ <b>Cấu hình mặc định hiện tại của bạn:</b>\n"
        f"🏭 Xưởng chính: <b>{current_factory}</b>\n"
        f"🏢 Tổ/Xưởng: <b>{current_workshop}</b>\n"
        f"📍 Vị trí cột: <b>{current_position}</b>\n"
        "<i>(Sử dụng lệnh <code>/x</code> để thay đổi xưởng/vị trí hoặc <code>/l [vị_trí]</code> để đổi nhanh vị trí cột)</i>\n\n"
        "📋 <b>Hướng dẫn sử dụng:</b>\n"
        "📷 <b>Đọc 1 hình</b> — Xử lý OCR từng ảnh riêng lẻ\n"
        "📚 <b>Đọc nhiều hình</b> — Thu thập nhiều ảnh rồi đọc cùng lúc\n\n"
        "<i>Sử dụng lệnh <code>/x</code> để thiết lập Xưởng & Vị trí trước khi bắt đầu.</i>",
    )
    return ConversationHandler.END


# ─────────────────────────────────────────────
# /hdsd — hướng dẫn theo từng nhóm chức năng
# ─────────────────────────────────────────────



async def hdsd_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """`/hdsd` (alias `/huongdan`) — the full operator guide, one topic per tap."""
    engine_hint = "Paddle hoặc Gemini" if PADDLE_ENABLED else "Gemini"
    text = (
        "📖 <b>Hướng dẫn sử dụng Equipment OCR Bot</b>\n\n"
        "Bot đọc nhãn máy, lưu vào Google Sheets và in thẻ có mã QR.\n"
        f"Engine OCR đang bật: <b>{engine_hint}</b>\n\n"
        "👇 Chọn nhóm chức năng bên dưới để xem chi tiết.\n\n"
        "<b>Toàn bộ lệnh:</b>\n"
        "/hdsd          — Hướng dẫn này\n"
        "/list [xưởng]  — Danh sách thiết bị theo xưởng\n"
        "/sua &lt;mã&gt;     — Sửa một thiết bị\n"
        "/the &lt;mã&gt;     — In lại thẻ / mã QR\n"
        "/x             — Cấu hình xưởng & vị trí\n"
        "/l &lt;vị_trí&gt;   — Đổi nhanh vị trí cột\n"
        "/n             — Thêm thiết bị thủ công\n"
        "/top10         — Xem danh sách mẫu máy\n"
        "/cancel        — Huỷ thao tác hiện tại"
    )
    await update.message.reply_text(
        text, reply_markup=_guide_keyboard(), parse_mode="HTML"
    )
    return ConversationHandler.END


async def handle_menu_list_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """The 📋 button in the bottom keyboard behaves like ``/list``.

    The reply keyboard sends plain text, not a command, so it needs its own
    entry point. ``context.args`` is empty here (that is populated for commands
    only), so this always shows the workshop overview.
    """
    context.args = []
    return await list_cmd(update, context)


async def handle_menu_guide_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """The 📖 button in the bottom keyboard behaves like ``/hdsd``."""
    return await hdsd_cmd(update, context)


async def handle_guide_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Show one guide section in place, keeping the topic buttons reachable."""
    query = update.callback_query
    await query.answer()

    key = (query.data or "").partition(":")[2]
    section = GUIDE_SECTIONS.get(key)

    if section is None:
        # Section list changed under an old button: reopen the index rather than
        # leaving the operator with a dead message.
        await query.edit_message_text(
            "📖 Chọn nhóm chức năng muốn xem:",
            reply_markup=_guide_keyboard(),
            parse_mode="HTML",
        )
        return ConversationHandler.END

    title, detail = section
    await query.edit_message_text(
        f"📖 <b>{title}</b>\n\n{detail}",
        reply_markup=_guide_keyboard(active=key),
        parse_mode="HTML",
    )
    return ConversationHandler.END


# ─────────────────────────────────────────────
# /list — danh sách thiết bị theo xưởng
# ─────────────────────────────────────────────



async def list_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """`/list [xưởng]` — equipment on the sheet, grouped by workshop."""
    workshop = " ".join(context.args).strip() if context.args else ""

    try:
        records = await sheet_service.list_equipment()
    except Exception as exc:
        logging.exception("[LIST] Could not read the sheet")
        await update.message.reply_text(
            "⚠️ Không đọc được Google Sheets.\n\n"
            f"<code>{html.escape(str(exc))}</code>",
            parse_mode="HTML",
        )
        return ConversationHandler.END

    all_workshops = _list_service.workshop_names(records)

    if not workshop:
        await update.message.reply_text(
            _list_service.format_all_workshops(records),
            reply_markup=_list_workshop_keyboard(all_workshops),
            parse_mode="HTML",
        )
        return ConversationHandler.END

    selected = _list_service.filter_by_workshop(records, workshop)

    if not selected:
        hint = ", ".join(all_workshops[:10]) or "(chưa có xưởng nào)"
        await update.message.reply_text(
            f"🔍 Không tìm thấy thiết bị nào ở xưởng "
            f"<b>{html.escape(workshop)}</b>.\n\n"
            f"Các xưởng đang có: {html.escape(hint)}",
            reply_markup=_list_workshop_keyboard(all_workshops),
            parse_mode="HTML",
        )
        return ConversationHandler.END

    # Use the sheet's own spelling for the heading, so "ah2" prints "AH2".
    label = workshop
    for name in all_workshops:
        if _normalize(name) == _normalize(workshop) or _normalize(workshop) in _normalize(name):
            label = name
            break

    text, page, total_pages = _list_service.format_workshop_list(
        label, selected, per_page=LIST_PER_PAGE
    )
    await update.message.reply_text(
        text,
        reply_markup=_list_workshop_keyboard(
            all_workshops, page=page, total_pages=total_pages, active=label
        ),
        parse_mode="HTML",
    )
    return ConversationHandler.END


async def handle_list_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Workshop buttons and pagination on a /list message."""
    query = update.callback_query
    await query.answer()

    data = query.data or ""

    if data == "list:noop":
        return ConversationHandler.END

    try:
        records = await sheet_service.list_equipment()
    except Exception as exc:
        logging.exception("[LIST] Could not read the sheet")
        await query.edit_message_text(
            "⚠️ Không đọc được Google Sheets.\n\n"
            f"<code>{html.escape(str(exc))}</code>",
            parse_mode="HTML",
        )
        return ConversationHandler.END

    all_workshops = _list_service.workshop_names(records)

    if data == "list:__all__":
        await query.edit_message_text(
            _list_service.format_all_workshops(records),
            reply_markup=_list_workshop_keyboard(all_workshops),
            parse_mode="HTML",
        )
        return ConversationHandler.END

    if data.startswith("listpage:"):
        # listpage:<workshop>:<page> — a workshop may itself contain ':',
        # so split the page number from the right.
        _, payload = data.split(":", 1)
        workshop, _, page_raw = payload.rpartition(":")
        try:
            page = int(page_raw)
        except ValueError:
            page = 0
    else:
        workshop = data.partition(":")[2]
        page = 0

    selected = _list_service.filter_by_workshop(records, workshop)
    total_pages = max(1, (len(selected) + LIST_PER_PAGE - 1) // LIST_PER_PAGE)
    page = max(0, min(page, total_pages - 1))

    text, page, total_pages = _list_service.format_workshop_list(
        workshop, selected, page=page, per_page=LIST_PER_PAGE
    )
    await query.edit_message_text(
        text,
        reply_markup=_list_workshop_keyboard(
            all_workshops, page=page, total_pages=total_pages, active=workshop
        ),
        parse_mode="HTML",
    )
    return ConversationHandler.END


# ─────────────────────────────────────────────
# /help command
# ─────────────────────────────────────────────
async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    engine_hint = "Paddle hoặc Gemini" if PADDLE_ENABLED else "Gemini"
    await update.message.reply_text(
        "📖 <b>Hướng dẫn sử dụng</b>\n\n"
        "1. Gửi ảnh nhãn máy/thiết bị vào chat\n"
        f"2. Chọn engine OCR ({engine_hint})\n"
        "3. Kiểm tra kết quả và xác nhận hoặc sửa\n"
        "4. Dữ liệu được lưu vào Google Sheets\n"
        "5. Bot gửi kèm <b>mã QR</b> của thiết bị để in/dán lên máy\n\n"
        "<b>Lệnh:</b>\n"
        "/start  — Bắt đầu lại\n"
        "/cancel — Huỷ thao tác hiện tại\n"
        "/x      — Màn hình cấu hình Xưởng & Vị trí\n"
        "/l [vị_trí]   — Thiết lập vị trí cột nhanh\n"
        "/sua &lt;mã&gt;  — Sửa một thiết bị đã có (/f cũng được)\n"
        "/list [xưởng] — Danh sách thiết bị theo xưởng\n"
        "/the &lt;mã&gt;   — Gửi lại mã QR của thiết bị (/qr cũng được)\n"
        "/n      — Thêm thiết bị thủ công\n"
        "/hdsd   — Hướng dẫn chi tiết theo từng chức năng\n"
        "/help   — Xem hướng dẫn này\n\n"
        "<b>Về mã QR:</b>\n"
        "📷 Dòng 1 chứa toàn bộ thông tin máy → quét được <b>không cần mạng</b>.\n"
        "🔗 Dòng 2 là link mở bot để tra cứu dữ liệu <b>mới nhất</b> trên Sheet.",

        parse_mode="HTML",
    )
    return ConversationHandler.END


# ─────────────────────────────────────────────
# /cancel command  (available at any state)
# ─────────────────────────────────────────────
async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text(
        "🚫 Đã huỷ thao tác. Gửi ảnh mới để bắt đầu lại."
    )
    return ConversationHandler.END



async def handle_unexpected_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if context.user_data.get("waiting_for_location"):
        location_value = update.message.text.strip()
        if not location_value:
            await update.message.reply_text("⚠️ Vị trí không được để trống. Vui lòng nhập lại:")
            return

        user_id = update.effective_user.id
        save_user_location(user_id, location_value, context)
        context.user_data["waiting_for_location"] = False
        safe_val = html.escape(location_value)
        await update.message.reply_text(
            f"📍 Đã thiết lập vị trí mặc định là: <b>{safe_val}</b>\n"
            "Giá trị này sẽ được tự động áp dụng và ghi đè lên vị trí khi OCR kết thúc.",
            parse_mode="HTML"
        )
        return

    await update.message.reply_text(
        "⚠️ Hãy gửi ảnh để bắt đầu, hoặc dùng /cancel để huỷ thao tác hiện tại."
    )

