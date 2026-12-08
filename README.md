# Equipment OCR Telegram Bot (`eqparsing`)

An industrial nameplate digitisation assistant for Telegram. The bot captures photographs of machine nameplates, serial tags, and asset labels sent by factory operators, runs them through Optical Character Recognition (OCR — technology that converts text printed on physical objects into machine-readable digital text), cleans and validates the parsed specifications, and synchronises the inventory records directly into Google Sheets.

Designed for manufacturing engineers, maintenance teams, and equipment auditors (e.g., at industrial fabrication plants such as Đại Dũng, An Hạ, Long An, Miền Trung, Nghi Sơn, and Vũng Tàu), this service eliminates manual spreadsheet entry, enforces asset tag naming standards (`B########`), and guards against duplicate records.

---

## Table of Contents

- [1. Introduction](#1-introduction)
- [2. Features](#2-features)
- [3. Demo / Example Interaction](#3-demo--example-interaction)
- [4. Tech Stack](#4-tech-stack)
- [5. Project Structure](#5-project-structure)
- [6. Prerequisites](#6-prerequisites)
- [7. Step-by-Step Setup](#7-step-by-step-setup)
- [8. Running with Docker](#8-running-with-docker)
- [9. Full Logic Flow](#9-full-logic-flow)
- [10. OCR Pipeline Details](#10-ocr-pipeline-details)
- [11. Bot Commands and Handlers](#11-bot-commands-and-handlers)
- [12. Configuration Reference](#12-configuration-reference)
- [13. Testing and Diagnostics](#13-testing-and-diagnostics)
- [14. Troubleshooting / FAQ](#14-troubleshooting--faq)
- [15. Deployment Notes](#15-deployment-notes)
- [16. Contributing and Code Style](#16-contributing-and-code-style)
- [17. License and Maintainers](#17-license-and-maintainers)

---

## 1. Introduction

Industrial equipment management requires logging hundreds of physical asset tags attached to welding machines, lathes, milling centres, and cutting equipment. Manual data entry is prone to typos, slow, and frequently produces duplicate equipment entries or inconsistent naming conventions.

This project delivers a dual-service architecture:
1. **FastAPI OCR API Service (`app/`)**: A high-performance async REST backend that handles image preprocessing, communicates with Baidu AI Studio's PaddleOCR Cloud API or Google Gemini Multimodal APIs, and transforms unstructured text and bounding boxes into structured key-value maps.
2. **Telegram Bot Service (`initbot.py`)**: An interactive bot that lets shop-floor operators submit single photos or batches, configure workshop and column coordinates, review/edit field values, choose equipment operational states, check duplicates against Google Sheets, and update records in real time.

---

## 2. Features

### Core Capabilities Today
- **Single-Image OCR Mode ("📷 Đọc 1 hình")**: Send an individual tag photo, choose the OCR engine (PaddleOCR or Gemini 1–5), preview the structured card and raw JSON, pick operational status, review or correct fields interactively, and commit to Google Sheets.
- **Batch / Multi-Image OCR Mode ("📚 Đọc nhiều hình")**: Accumulate a queue of multiple label photos, trigger concurrent OCR (`asyncio.gather`), automatically evaluate validity, detect within-batch and sheet duplicates, and batch-save all valid items in a single click.
- **Auto-Engine Album Mode (send 2+ photos at once)**: Just send the photos — no menu, no engine question. The bot groups them by debounce (`PhotoBatcher`), picks an engine itself (Paddle first, then Gemini 1–5), and only asks the operator when every engine is out of quota (HTTP 503). Results are shown, then written to the **`Nháp`** draft tab instead of the register. A single photo still takes the original one-photo flow.
- **Factory & Workshop Hierarchy Selection (`/x`)**: An inline interactive wizard to configure factory facilities (e.g. An Hạ, Long An, Miền Trung, Nghi Sơn, Vũng Tàu), sub-workshops, and plant column coordinates (`A`–`F`, `1`–`25`).
- **Quick Location Adjustment (`/l [vị_trí]`)**: Set or update user default plant column coordinates instantly. After saving any record, the bot displays inline stepper buttons (`⬅️ dec`, `🆗 keep`, `➡️ inc`) to update location without typing.
- **Equipment Sheet Lookup & In-Place Editing (`/sua <mã_mmtb>`, alias `/f` / `/edit`)**: Look up existing machines in Google Sheets by ID code, display current parameters, and trigger field-by-field updates back into the existing sheet row.
- **Equipment List by Workshop (`/list [xưởng]`)**: Read the sheet and show equipment grouped by workshop — an overview with per-workshop counts, then a detail page per workshop with name, code, position and status. Workshop shortcuts and ‹ › pagination are inline buttons; matching ignores case and accents.
- **Operator Guide (`/hdsd`)**: Topic-per-button help (OCR, editing, listing, labels, config) so the guide is readable on a phone instead of one long wall of text.
- **Manual Equipment Addition (`/n`)**: Enter asset tags manually without a photo — one field at a time, or jump straight to a field from the picker menu. A machine with no label can be saved with **⛔ Máy không có tem** (or by sending `-` at the **Mã MMTB** step); the bot then writes the literal text `CHƯA CÓ MÃ` into column B instead of inventing a code. That phrase is exempt from duplicate detection, so any number of untagged machines can coexist, and `/sua` still finds them once the real plate turns up. **On the printed card and inside the QR the code field is left blank** — the sentinel is bookkeeping, not a code, so printing it would look like a real Mã MMTB and leave no room to write the real one in by hand. The stored value is unchanged, and the Telegram caption says `chưa có mã`. Advertised in Telegram's command menu at startup.
- **Equipment Code Validation**: Validates all asset IDs against the factory code standard (`^B\d{8}$` — capital letter `B` followed by exactly 8 digits). Warnings let users correct mistakes or intentionally force-save non-standard tags.
- **Sheet Duplicate Prevention**: Queries Google Sheets before persisting any record to prevent duplicate entries, warning the operator if a record with the same `Mã MMTB` already exists.
- **Machine-Name Templates (`/n`, `/top10`)**: When the manual-add flow asks for **Tên thiết bị**, it offers the machine templates declared in the **`Danh sách các mẫu máy`** tab as one-tap buttons. Two machines of the same model are usually entered back to back and the second one has often lost its plate — retyping a long Vietnamese name on a phone is slow and a typo splits one machine type into two rows. Picking a template fills the **name** (always) and the **Model** (only when that field is still empty); **Mã MMTB, Xưởng and Vị trí are never filled**, because they differ per physical machine. The tab is read **once and cached in RAM**, so showing the list costs no network call — `/top10` prints the cached list and `/top10 reload` re-reads the tab after an edit, with no bot restart. When the tab does not exist yet the bot falls back to ranking the names already in the equipment sheet, so nothing breaks. Run `scratch/setup_template_tab.py` to create the tab with its header and a few starter rows.
- **"Không có thông tin" — clear a field on purpose**: OCR reads what is printed, not what is true: a reflection can look like a model number and a smudged line like a workshop. Every field prompt (sequential review and the field menu) offers **🚫 Không có thông tin**, which writes an **empty cell** over the wrong value so it can be filled in by hand later. **Mã MMTB is clearable too, but it is not blanked**: the button is labelled **⛔ Máy không có tem (CHƯA CÓ MÃ)** and saves that phrase, because an empty column B cannot be told apart from a half-finished row, and the phrase is already exempt from the duplicate check and from the QR deep link. It is offered in **every** flow — including the `/n` field menu, where there is no other way to turn a misread code into `CHƯA CÓ MÃ` without walking to the end of the flow.
- **QR Refresh (`/qrrefresh`)**: Rebuilds the **QRCODE** cell from the row's current data, for one machine or the whole sheet. The QR payload embeds the machine's fields, so it goes stale on any edit — including edits typed directly into Google Sheets, which the bot never sees and which previously could not be refreshed at all. It rewrites a row whose cell is **empty** or holds the old `MMTB|...` text, and leaves a row that already holds an image alone. Telling those apart needs the cell's *grid data*, not its text: Google reports an image cell and an empty cell identically through `get_all_values()` (both `""`), so a text-only check called every row "unchanged" and the command answered "✅ Đã tạo lại QR … Không đổi: N dòng" no matter what had been edited.
- **Printable Equipment Labels (NEW)**: Every successful save returns a **printable label PNG** for that machine — the six data fields plus the inspection date, and a QR code emitted at **exactly 3x3 cm** at 300 DPI (print at 100% scale). Tape it on the machine: **scanning the QR with any phone camera shows all 7 fields immediately** (6 data fields + inspection date). The code is *self-contained plain text*, so it works **offline, with no app, no bot account and no Telegram round-trip**. Re-issue any time with `/the [mã_mmtb]` (alias `/qr`). The QR stays scannable when printed small: error correction level **Q** (~25% recovery) and the full 4-module quiet zone. Vietnamese diacritics are rendered with a bundled Open Sans font (Apache-2.0, see `assets/fonts/`), so the label looks identical on Windows and on the Linux container. Set `LABEL_ENABLED=false` to go back to the plain QR photo. Batch saves still get one combined grid image.
- **Company logo on the label (NEW)**: the label prints the logo small in the **top-left corner**, beside the `THẺ THIẾT BỊ` header. Drop a PNG at `assets/logo/logo.png` (or point `LABEL_LOGO_PATH` at one); it is scaled to ~16% of the QR height and its aspect ratio is preserved. A missing or unreadable file is **not** an error — the label simply renders without a logo, because a save must never fail over decoration. Tune the size with `LABEL_LOGO_HEIGHT_RATIO` (default `0.16`). See `assets/logo/README.md`.
- **Label image stored in the sheet (NEW)**: the generated PNG is placed **inside** the record's own row, so the sheet shows a thumbnail of each machine's card next to its data. It goes into the main tab (`Trang tính 1`) and the `QRCODE` column by default. The image is created by a small Apps Script web app (`apps_script/`, one-time 5-minute setup) because a service account **cannot upload to Drive at all** — `storageQuota.limit = "0"`, even for a folder shared with it as Editor. Toggle the whole feature with `LABEL_EMBED_IN_SHEET=false`. Best-effort: a failure is logged and never rolls back a save that already succeeded. The image is embedded **before** the label is uploaded to Telegram, and the target row is captured immediately after the append — doing either step later let a second save steal the row, which is why the sheet used to show a plain link until the *next* machine was saved. The target cell is also marked `hyperlinkDisplayType = LINKED` **before** the script runs: `Range.setValue(CellImage)` only creates the image in a cell that is already a hyperlink cell, and on a plain empty cell it stores nothing while still answering `ok: true` — the reason a refresh could report success and leave the cell empty. See § *Label images in Google Sheets* and [`apps_script/README.md`](apps_script/README.md).


### Extracted Machine Tag Fields

| Field Name | Normalized Key | Example Values | Description |
|---|---|---|---|
| **Tên thiết bị** | `machine_name` | `MÁY HÀN CO2 TÂN THÀNH`, `MÁY TIỆN CNC` | Full equipment name, filtered from company branding |
| **Mã MMTB** | `Mã MMTB` | `B22401469`, `B21600137`, `CHƯA CÓ MÃ` | Unique equipment identifier code (`B########`). A machine with no plate is saved as the literal `CHƯA CÓ MÃ`, which is exempt from duplicate detection. |
| **Model** | `Model` | `TTC-500T`, `MZ-1000`, `HAAS ST-10` | Model number or machinery specification |
| **Xưởng** | `Xưởng` | `AH6`, `Xưởng AH2`, `Phân xưởng 1` | Production workshop or department |
| **Vị trí** | `Vị trí` | `RHT1`, `B16`, `C12 (AH2)` | Plant column, grid coordinate, or line position |
| **Trạng thái** | `status` | `Đang hoạt động`, `Ngưng hoạt động`, `Đã thanh lý`, `Chưa dán tem`, `Không xác định` | Operational status. Defaults to `Đang hoạt động` on save; change it from the correction loop (`✏️ Sai, sửa lại` → `⚡ Trạng thái`) or the field menu. Choose `Không xác định` when it is not known or not legible |

### Output Format
- **Telegram Preview**: Clean Markdown card with emoji badges, execution timing, and expandable raw JSON inspection block.
- **Telegram Label**: A printable PNG (single) or a 3-column grid (batch), sent only **after** the row is confirmed written.
- **Google Sheets Tabular Columns** (9 columns, A–I):
  `[TÊN MMTB, Mã MMTB, MODEL, XƯỞNG, VỊ TRÍ, TRẠNG THÁI, NOTE, QRCODE, NGÀY KIỂM TRA]`

### Sheets Write Contract
The save path distinguishes exactly three outcomes, and every call site handles all of them:

| Outcome | Meaning | User sees |
|---|---|---|
| non-empty `list` | rows were **really** written | `✅ Đã lưu n thiết bị` + QR |
| `[]` | nothing written — every record was a duplicate / had no code | `⚠️ Không có dòng nào được ghi` |
| `SheetsUnavailableError` / `SheetsWriteError` | integration off, no credentials, or the write API failed | `❌ Lưu vào Google Sheets thất bại` |

Guarantees enforced by `tests/test_sheet_write_contract.py`:
- Duplicate detection scans the **whole** sheet (not a 100-row window) and also the current batch.
- The header is upgraded to 9 columns **in place** and is **never shrunk**.
- `NOTE` (G) is a normal entry in the field menu, so an operator can write or clear it on demand. Pressing "Lưu" **never** stops to ask for one; an untouched note keeps whatever the row already had. The `/f` edit flow writes A–F only, so column G is reached exclusively through that menu entry.
- `QRCODE` (H) holds `https://t.me/<bot>?start=<Mã MMTB>`, so scanning the sheet itself also works.
- `NGÀY KIỂM TRA` (I) defaults to today (`dd/mm/yyyy`, factory timezone) on insert and is printed on the label. It is **not** overwritten by the `/f` edit flow, so the operator can back-date it.
- A label is **only** issued for rows that were actually written.
- Column A (`TÊN MMTB`) holds whatever was read or typed; the bot **never reorders columns**. Values are written exactly as they arrive, so OCR output and operator edits are preserved. If a scan genuinely puts a coordinate in the name column, fix it with `/f` — the sheet is where the mistake is visible. (`looks_like_position()` still logs a warning so the case is traceable.)

### Machine-Name Templates (`Danh sách các mẫu máy`)
A second tab in the same spreadsheet holds the machine types the operator enters most often. It is maintained **by hand** — the bot only reads it.

| Column | Content | Read by the bot |
|---|---|---|
| `A` | `TÊN MÁY` — the machine name | yes |
| `B` | `MODEL` | yes |
| `C` | `XƯỞNG` | yes (shown by `/top10`, **not** prefilled) |
| `D` onwards | free-form notes | **no** — ignored entirely |

Row 1 is the header; data starts at row 2. Blank rows and rows without a name are skipped, duplicate names (ignoring case and accents) keep the first row, and at most **10** templates are offered.

**Why a separate tab.** Ranking the names already in the equipment sheet works, but it costs a **full read of that sheet** every time the suggestion list is built, and the cost grows with the sheet. Ten hand-picked rows are cheap, and the result is cached in RAM, so showing the list costs no network call at all.

**What picking a template fills.** The **name** always; the **Model** only when that field is still empty. **Mã MMTB, Xưởng and Vị trí are never filled** — they differ per physical machine, so a template value would be wrong more often than right. A value the operator already typed is never overwritten.

**Refreshing.** The cache is read on first use. After editing the tab, run `/top10 reload` — no bot restart needed. `/top10` alone prints the cached list without touching the network.

**Setting the tab up.** Run `scratch/setup_template_tab.py` (add `--dry-run` to preview). It creates the tab if missing, writes the header, and fills a few starter rows taken from the equipment sheet. It is safe to re-run: an existing header and existing data rows are left untouched. Override the tab name with `GOOGLE_SHEETS_TOP_TAB_NAME`, or set it to an empty string to disable the feature and fall back to ranking the equipment sheet.

### Editing Contract
- Editing one field changes **that field only**. Every other value in the record — including `Trạng thái` and the OCR fields — is carried through untouched.
- The sheet write follows the same rule: `handle_find_save_confirmation` sends the set of columns the operator actually touched (`user_data["edited_keys"]`, filled by `_mark_edited()`), and `update_row_in_sheet_sync(changed_keys=...)` writes those cells one at a time. Editing `Vị trí` therefore touches **E only**, leaving `TÊN MMTB` byte-identical. (Previously the whole A–F block was rewritten from `kv` on every save, so a column could be re-derived — and appear to change — even though the operator never edited it.) An empty `changed_keys` means nothing was edited and **nothing is written**.
- Choosing a status in the field menu stores it in the working record **immediately**, so it survives until the "save" button is pressed; no re-choosing is needed.
- Only `Mã MMTB` and `Vị trí` are upper-cased on input. Machine names, models and notes keep the capitalisation the operator typed.
- The field menu's own index decides which field a callback writes to. (Previously a stale sequential cursor was used, so choosing a status from the menu could overwrite `Vị trí`.)
- A note typed as plain text has no `CallbackQuery`, so the save resumes through `_MessageShim`, which exposes `message`, `from_user` and `edit_message_text`. `from_user` is borrowed from the update (or the message) and falls back to an `id = 0` stub, so a successful write is never reported as an `AttributeError`.

### QR Payload
```
MMTB|MÁY HÀN EHAVE, CM500|B22402081|CM-500|Xưởng AH2|A23|Đang hoạt động|12/11/2026
```
Eight pipe-separated parts: the `MMTB` prefix followed by the **seven fields**. The code is pure text, so a phone camera displays the data with **no network, no bot and no app** — nothing is fetched from Telegram or the sheet. Positions are normalised (`b11-12` → `B11-12`) so the label and the sheet agree. A missing field becomes `—` and a missing inspection date falls back to today, keeping the field count stable.

The `QRCODE` column (H) still stores `https://t.me/<bot>?start=<Mã MMTB>` for opening a record from the spreadsheet itself; that link is **not** embedded in the printed label.

### Shared Text Normalisation (`bot/services/text_utils.py`)
Both `app/helpers.py` (Sheet writes / `/f` lookup) and `bot/services/qr_service.py` (QR payload) compare messy OCR text, so the logic lives in **one leaf module** — it imports nothing from `app`/`bot`, which keeps `qr_service` dependency-free.

It fixes two bugs that existed while the logic was duplicated:
- **NFD input**: an NFD-encoded `"Xưởng"` (what macOS/iOS send) previously normalised to `"xuo ng"` and never matched. Now both NFC and NFD resolve to `"xuong"`.
- **`None` input**: previously raised `TypeError`; now returns `""`.

> Side effect: because NFD codes now match correctly, duplicate detection is **stricter** for records entered from Apple devices. Run `python scratch/verify_sheet_write.py --dry-run` first to review existing codes.



---

## 3. Demo / Example Interaction

```text
User: [Sends image of welding machine nameplate]

Bot: 🖼️ Ảnh đã nhận! Chọn engine OCR để xử lý:
     [ 🔵 Paddle OCR ]
     [ ✨ Gemini gemini-3.5-flash-lite ]
     [ ✨ Gemini gemini-3.5-flash-lite (key 2) ]
     [ ✨ Gemini gemini-3.5-flash-lite ]

User clicks: [ 🔵 Paddle OCR ]

Bot: ⏳ Đang xử lý với Paddle OCR...

Bot: 📋 Kết quả OCR — Paddle OCR
     ⏱ Thời gian xử lý: 2.145s

     🏷️ Tên thiết bị: MÁY HÀN CO2 TÂN THÀNH
     🔢 Mã MMTB: B22401469
     📦 Model: TTC-500T
     🏭 Xưởng: Xưởng AH6
     📍 Vị trí: B16
     ⚡ Trạng thái: Đang hoạt động

Bot: 🗂️ Raw JSON:
     {
       "markdown": "MÁY HÀN CO2...",
       "key_value": { "machine_name": "...", "Mã MMTB": "B22401469", ... }
     }

Bot: ❓ Thông tin trên có chính xác không?

     ⚡ Trạng thái mặc định: Đang hoạt động — bấm Sai, sửa lại nếu cần đổi.
     [ ✅ Đúng, lưu lại ]  [ ✏️ Sai, sửa lại ]

User clicks: [ ✅ Đúng, lưu lại ]

Bot: ⏳ Xin vui lòng đợi, để mình kiểm tra xem thông tin có bị trùng lặp không nhé!
     💾 Đang lưu dữ liệu vào Google Sheets...

Bot: ✅ Đã lưu thông tin thiết bị thành công.
     💡 Nhắc nhở: Đừng quên kiểm tra và cập nhật vị trí mặc định...
     [ ⬅️ B15 ]  [ 🆗 Giữ B16 ]  [ ➡️ B17 ]
```

---

## 4. Tech Stack

- **Language & Runtime**: Python 3.11 (tested on Python 3.11.9).
- **Web API Framework**: [FastAPI](https://fastapi.tiangolo.com/) (`>=0.100.0`) served by [Uvicorn](https://www.uvicorn.org/) (`>=0.22.0`).
- **Telegram Bot Framework**: [python-telegram-bot](https://github.com/python-telegram-bot/python-telegram-bot) (v20+ async architecture using `ApplicationBuilder`, `ConversationHandler`, `CallbackQueryHandler`, and persistent `ReplyKeyboardMarkup`).
- **OCR Engines**:
  - **PaddleOCR (Baidu AI Studio Cloud API)**: Invokes Baidu's managed PaddleOCR job endpoints (`https://paddleocr.aistudio-app.com/api/v2/ocr/jobs`) running `PaddleOCR-VL-1.6` / `PaddleOCR-VL-1.5`.
    > [!NOTE]
    > This codebase does **not** run local PaddlePaddle/CUDA binaries. All PaddleOCR inference is executed remotely in the cloud via HTTP polling, meaning no local GPU or CUDA setup is needed.
  - **Google Gemini API**: Multimodal inference via Google's `google-genai` SDK (`gemini-3.5-flash-lite`, `gemini-3.5-flash-lite`, `gemini-3.5-flash-lite`) with structured Pydantic schema validation (`EquipmentOCRResult`) and [tenacity](https://github.com/jd/tenacity) rate-limit retry policies. Supports up to 5 load-balanced / fallback client configurations.
- **Image Processing**: [Pillow](https://python-pillow.org/) (`PIL`) for MIME/format validation, image downsampling via `LANCZOS` (caps maximum dimension at 1600px), and JPEG re-encoding.
- **Data Storage & Persistence**:
  - **Google Sheets API**: Primary tabular storage managed via [gspread](https://github.com/burnash/gspread) and [google-auth](https://github.com/googleapis/google-auth-library-python) service accounts.
  - **Local State (`workshops.json`)**: JSON storage preserving per-user defaults for plant, workshop, and column grid location.
- **HTTP Client**: [HTTPX](https://www.python-httpx.org/) with persistent connection pooling (`max_keepalive_connections=20`, `max_connections=50`) and async pooling hooks.

---

## 5. Project Structure

```text
eqparsing/
├── app/                                 # FastAPI application package
│   ├── __init__.py                      # Package initialization
│   ├── config/                          # Configuration management
│   │   ├── __init__.py                  # Environment variable validation & global settings
│   │   └── factory_structure.py         # Factory and workshop organizational hierarchy
│   ├── helpers.py                       # Core image optimization, Baidu/Gemini API calls, Google Sheets sync
│   ├── http_client.py                   # Shared persistent HTTPX connection pool
│   ├── main.py                          # FastAPI ASGI entrypoint and exception handlers
│   ├── paddle_transformer.py           # Multi-stage spatial & anchor-walk PaddleOCR parser
│   ├── routes.py                        # REST endpoints (/health, /parse-text, /parse-text-gemini)
│   ├── schemas.py                       # Pydantic data schemas for API requests and responses
│   └── utils/                           # Shared utility routines
│       ├── __init__.py                  # Utils package init
│       └── validators.py                # Regex validator for equipment code (validate_mmtb)
├── bot/                                 # Modular Telegram bot package
│   ├── __init__.py                      # Bot package init
│   ├── bootstrap.py                     # ApplicationBuilder, handler wiring, lifecycle hooks
│   ├── config.py                        # Environment loading & endpoint/proxy/path config
│   ├── constants.py                     # Callback data, field defs, status choices, BOT_COMMANDS
│   ├── keepalive.py                     # Telegram reachability probe & ASGI /health server
│   ├── logging_config.py                # Root logging setup
│   ├── runtime.py                       # Shared sheet_service & duplicate_service singletons
│   ├── states.py                        # Conversation state constants & BotState enum
│   ├── handlers/                        # Telegram command, callback, and conversation flows
│   │   ├── commands.py                  # /start, /help, /hdsd, /list, /top10, /cancel, /ws, /l
│   │   ├── config_flow.py               # /x structured factory/workshop/location flow
│   │   ├── edit_flow.py                 # Field-edit callbacks, text input & MMTB warnings
│   │   ├── errors.py                    # Global Telegram error handler
│   │   ├── field_picker_flow.py         # Field-picker menu & sequential correction prompts
│   │   ├── find_flow.py                 # /f, /sua, /edit find-and-update flow
│   │   ├── manual_flow.py               # /n manual equipment add & model lookup flow
│   │   ├── multi_image_flow.py          # Multi-image batch OCR collection, review & save
│   │   ├── note_flow.py                 # Optional NOTE (column G) prompt & input handlers
│   │   ├── qr_flow.py                   # QR deep-link, /qr (/the), and /qrrefresh flows
│   │   ├── save_core.py                 # MMTB validation, dedup check & sheet save core
│   │   └── scan_flow.py                 # Single-image OCR scan & confirmation handlers
│   ├── services/                        # Service layer
│   │   ├── __init__.py                  # Services package init
│   │   ├── duplicate_service.py         # Google Sheets duplicate equipment code check
│   │   ├── equipment_list_service.py    # /list grouping & pagination formatter
│   │   ├── label_service.py             # Printable equipment label renderer
│   │   ├── model_lookup_service.py      # /n model lookup & master list cache
│   │   ├── name_suggestion_service.py   # Machine-name suggestion ranking & keyboard
│   │   ├── ocr_client.py                # Async HTTP OCR client & context overrides
│   │   ├── persistence.py               # Sheet append, label embedding & QR delivery
│   │   ├── qr_refresh_service.py        # /qrrefresh sheet cell refresh service
│   │   ├── qr_service.py                # Pure QR label builder (payload, PNG, caption)
│   │   ├── settings_service.py          # Persistent per-user settings (workshops.json)
│   │   ├── sheet_image_service.py       # Drive upload & =IMAGE() cell embedding
│   │   ├── sheet_service.py             # Async wrapper for gspread row lookup and append
│   │   ├── template_ranking_service.py  # Template usage ranking
│   │   ├── text_utils.py                # Shared text normalisation (single source of truth)
│   │   └── top_names_service.py         # Cached machine-name templates tab reader
│   ├── ui/                              # Keyboards & Vietnamese message templates
│   │   ├── __init__.py
│   │   ├── field_picker.py              # Pure field-picker layout & callback parser
│   │   ├── keyboards.py                 # ReplyKeyboard & InlineKeyboardMarkup builders
│   │   └── messages.py                  # GUIDE_SECTIONS help content
│   └── utils/                           # Bot-local utilities
│       ├── __init__.py
│       ├── formatting.py                # OCR result, equipment card & batch formatters
│       ├── kv.py                        # KV lookup, diacritic normalization & position math
│       └── shims.py                     # _MessageShim adapter for text-based save resume
├── failed-test/                         # Benchmark dataset of difficult nameplates
│   ├── raw.json                         # Ground-truth raw OCR inputs from real factory tags
│   └── *.jpg                            # Test photo samples
├── images/                              # Local reference nameplate images for testing
│   └── *.jpg                            # Reference sample tags (img2.jpg, img3.jpg, img4.jpg, etc.)
├── output/                              # Artifact folder containing parsed doc markdown
├── scratch/                             # Benchmarking and development scratchpad scripts
│   └── benchmark_ocr.py                 # Pipeline latency and OCR accuracy benchmark runner
├── tests/                               # Automated test suite (pytest)
│   ├── __init__.py                      # Test package init
│   ├── test_duplicate_service.py        # MMTB duplicate detection logic unit tests
│   ├── test_gemini_clients.py           # Gemini 1-5 client dispatch and fallback unit tests
│   ├── test_paddle_transformer.py       # PaddleOCR multi-stage parsing & anchor-walk unit tests
│   └── test_validators.py               # Equipment code regex validator unit tests
├── .env.example                         # Environment variable template
├── .gitignore                           # Git ignore rules
├── diag_sheet.py                        # Diagnostic script to test Google Sheets connectivity & write
├── diagnose_failed_cases.py             # Script comparing old vs new machine name extraction
├── diagnose_pipeline.py                 # In-depth diagnostic script isolating pipeline drop-off points
├── initbot.py                           # Thin Telegram bot entrypoint (calls bot.bootstrap.run_bot)
├── Procfile                             # Deployment command definition for PaaS runtimes
├── render.yaml                          # Render.com Blueprint infrastructure specification
├── requirements.txt                     # Production Python package requirements
├── run_local.bat                        # Dual-service Windows launcher (FastAPI + Telegram Bot)
├── test16.py                            # Standalone Baidu PaddleOCR API testing script
├── testmenu.py                          # Minimal prototype of persistent Telegram reply keyboards
├── testsheet.py                         # Standalone Google Sheets insert test script
└── workshops.json                       # User settings database (factory, workshop, location)
```

---

## 6. Prerequisites

- **Python Version**: Python `3.10` or `3.11` (Python `3.11.9` recommended).
- **Operating System**: Windows 10/11, Ubuntu 20.04/22.04 LTS, or macOS.
- **System Libraries**:
  - No CUDA, GPU driver, or C++ compilation toolchain is required on the host system because OCR models execute in the cloud.
  - Standard `curl` or a web browser to inspect API health.
- **Telegram Bot Token**:
  1. Open Telegram and search for `@BotFather`.
  2. Send `/newbot` and follow the prompts to choose a bot name and username.
  3. Copy the HTTP API token generated (e.g. `123456789:ABCdefGhIJKlmNoPQRsTUVwxyZ`).
- **Google Cloud Service Account** (for Google Sheets persistence):
  1. Go to the [Google Cloud Console](https://console.cloud.google.com/).
  2. Create a project and enable both the **Google Sheets API** and the **Google Drive API**.
  3. Create a **Service Account**, generate a JSON key, and save it locally as `credentials.json` in the project root.
  4. Create a Google Sheet named `OCR_EQ_PARSER` (or the name set in `GOOGLE_SHEETS_NAME`).
  5. Share the Google Sheet with the service account email (found inside `credentials.json` under `client_email`) with **Editor** permissions.
- **OCR Provider Credentials** (at least one is required):
  - **Baidu AI Studio Token**: An API token for PaddleOCR cloud jobs.
  - **Google Gemini API Key**: An API key from [Google AI Studio](https://aistudio.google.com/).

---

## 7. Step-by-Step Setup

Follow these numbered, copy-pasteable commands to set up the repository locally.

### 1. Clone the repository
```bash
git clone <repository_url> eqparsing
cd eqparsing
```

### 2. Create and activate a virtual environment
- **On Windows (PowerShell / Command Prompt)**:
  ```powershell
  python -m venv .venv
  .venv\Scripts\activate
  ```
- **On Linux / macOS**:
  ```bash
  python3 -m venv .venv
  source .venv/bin/activate
  ```

### 3. Install dependencies
```bash
pip install --upgrade pip
pip install -r requirements.txt
```

### 4. Configure environment variables
Copy the template file to `.env`:
```bash
cp .env.example .env
```
*(On Windows Command Prompt: `copy .env.example .env`)*

Configure your `.env` variables according to the table below:

| Variable Name | Required? | Default | Description | Example |
|---|---|---|---|---|
| `TELEGRAM_BOT_TOKEN` | **Yes** (for bot) | — | API Token from `@BotFather` | `123456789:ABCdef...` |
| `TELEGRAM_BOT_USERNAME` | No | — | Bot username **without `@`**. Only used for the `QRCODE` sheet column (deep link that opens the bot) and for re-print buttons. The **printed label never contains a link** — it holds the record's own seven fields so a phone camera reads it offline. | `CealerBot` |
| `API_BASE_URL` | No | `http://localhost:8000` | Base URL of the FastAPI OCR backend | `http://localhost:8000` |
| `OCR_API_URL` | No | — | Legacy fallback for `API_BASE_URL` | `http://localhost:8000/parse-text` |
| `PADDLE_BASE_URL` | Optional* | — | Baidu PaddleOCR API job endpoint. When empty **and** `PADDLE_API_KEY` is empty, the bot hides its "Paddle OCR" buttons entirely. | `https://paddleocr.aistudio-app.com/api/v2/ocr/jobs` |
| `PADDLE_API_KEY` | Optional* | — | Baidu AI Studio API token | `94370032f757...` |
| `PADDLE_API_SECRET`| No | `""` | Optional secret for Baidu API | `""` |
| `MODEL` | No | `PaddleOCR-VL-1.6` | PaddleOCR model version | `PaddleOCR-VL-1.6` |
| `GEMINI_API_KEY` | Optional* | — | Primary Google Gemini API key | `AIzaSy...` |
| `GEMINI_MODEL` | No | `gemini-3.5-flash-lite` | Primary Gemini model identifier | `gemini-3.5-flash-lite` |
| `GEMINI_API_KEY_2` | No | — | Secondary Gemini API key | `AIzaSy...` |
| `GEMINI_MODEL_2` | No | `gemini-3.5-flash-lite` | Secondary Gemini model identifier | `gemini-3.5-flash-lite` |
| `GEMINI_API_KEY_3` | No | — | Tertiary Gemini API key | `AIzaSy...` |
| `GEMINI_MODEL_3` | No | `gemini-3.5-flash-lite` | Tertiary Gemini model identifier | `gemini-3.5-flash-lite` |
| `GEMINI_API_KEY_4` | No | — | 4th Gemini API key | `AIzaSy...` |
| `GEMINI_MODEL_4` | No | `gemini-3.5-flash-lite` | 4th Gemini model identifier | `gemini-3.5-flash-lite` |
| `GEMINI_API_KEY_5` | No | — | 5th Gemini API key | `AIzaSy...` |
| `GEMINI_MODEL_5` | No | `gemini-3.5-flash-lite` | 5th Gemini model identifier | `gemini-3.5-flash-lite` |
| `PORT` | No | `8000` | Port for FastAPI web server | `8000` |
| `POLL_INTERVAL` | No | `0.5` | Seconds between PaddleOCR polling requests | `0.5` |
| `MAX_WAIT_SECONDS`| No | `300` | Maximum wait seconds before polling timeout | `300` |
| `IMAGE_MAX_DIMENSION`| No | `1600` | Maximum dimension for image downsampling | `1600` |
| `IMAGE_JPEG_QUALITY` | No | `85` | JPEG quality during image compression | `85` |
| `GOOGLE_SHEETS_NAME` | No | `OCR_EQ_PARSER` | Target Google Sheet title | `OCR_EQ_PARSER` |
| `GOOGLE_SHEETS_TAB_INDEX` | No | `0` | 0-based tab/sheet index | `0` |
| `GOOGLE_SHEETS_TAB_NAME` | No | — | Target tab/sheet name (overrides index if set) | `Sheet1` |
| `GOOGLE_SHEETS_TOP_TAB_NAME` | No | `Danh sách các mẫu máy` | Tab holding the hand-maintained machine-name templates offered by `/n`. Set to an empty string to disable and fall back to ranking the names in the equipment sheet | `Danh sách các mẫu máy` |
| `GOOGLE_SHEETS_CREDENTIALS_PATH` | No | `credentials.json` | Path to Google Service Account JSON | `credentials.json` |
| `GOOGLE_SHEETS_CREDENTIALS_JSON` | No | — | Raw JSON string of credentials (for cloud envs) | `{"type": "service_account", ...}` |
| `GOOGLE_SHEETS_DEDUP_ENABLED` | No | `true` | Enables/disables duplicate checking | `true` |

*\* At least one OCR provider (`PADDLE_API_KEY` + `PADDLE_BASE_URL` OR `GEMINI_API_KEY`) must be configured.*

#### Gemini key rotation

Add up to 5 keys. When the key in use returns **429** (out of quota) or **403** (key rejected), the server automatically retries the request on the next configured key — the user sees nothing. A key that recovers is retried on the next request (no permanent blacklist).

```env
GEMINI_API_KEY=...        # slot 1
GEMINI_API_KEY_2=...      # slot 2
GEMINI_API_KEY_3=...      # slots 3-5 default to the stronger model
```

Notes:

- The key you pick in the bot is tried **first**; the remaining keys are fallbacks in ascending order.
- Non-key errors (**404** wrong model, bad image, network) are **not** retried on other keys — that would waste their quota.
- Intermediate keys get **one attempt**; only the last key keeps the retry policy, so a fully-exhausted setup fails fast instead of sleeping ~14 s per key.
- Check which slots are filled with `python scratch/check_env.py`.

### 5. First-run model notes
Because both PaddleOCR and Gemini operate via cloud endpoints, **no large model weights are downloaded to your local disk on startup**. First startup is instantaneous.

### 6. Run the services
You can launch both services together or run them in separate terminal windows.

#### Option A: Run via launcher batch file (Windows)
```cmd
run_local.bat
```

#### Option B: Run in separate terminals (Windows / Linux / macOS)
- **Terminal 1: Start FastAPI Backend**
  ```bash
  uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
  ```
- **Terminal 2: Start Telegram Bot Daemon**
  ```bash
  python initbot.py
  ```

### 7. Verify the setup
1. Verify the FastAPI health check:
   ```bash
   curl http://localhost:8000/health
   ```
   Expected response:
   ```json
   {"status":"healthy","service":"ocr-api","version":"1.0.0"}
   ```
2. Verify image parsing via API:
   ```bash
   curl -X POST -F "files=@img1.jpg" http://localhost:8000/parse-text
   ```
3. Open Telegram, start your bot with `/start`, and send a test machine tag photo (`img1.jpg` or any image in `images/`).

---

## 8. Running with Docker

> [!NOTE]
> No `Dockerfile` or `docker-compose.yml` file is currently present in this repository. Containerized execution with Docker is therefore not applicable out-of-the-box.
>
> If container deployment is required in your infrastructure, deploy the FastAPI service using a standard Python 3.11 base image with `pip install -r requirements.txt` and command `uvicorn app.main:app --host 0.0.0.0 --port 8000`, and run `python initbot.py` as a separate worker container.

---

## 9. Full Logic Flow

### End-to-End Flowchart

```mermaid
flowchart TD
    A["Operator sends photo on Telegram"] --> B["initbot.py: handle_photo()"]
    B --> C["Prompt engine selection InlineKeyboard"]
    C -->|Select Paddle or Gemini 1-5| D["initbot.py: handle_engine_choice()"]
    D --> E["Download photo bytes via Telegram API"]
    E --> F["POST image bytes to FastAPI /parse-text or /parse-text-gemini"]
    
    subgraph FastAPI Pipeline
        F --> G["app/routes.py: process_single_*()"]
        G --> H["app/helpers.py: optimize_image_bytes()"]
        H --> I["Inference: Baidu PaddleOCR API or Google GenAI"]
        I --> J["app/paddle_transformer.py: transform_paddleocr_result()"]
        J --> K["Return structured OCRResponse JSON"]
    end
    
    K --> L["Apply user default Workshop and Location overrides (workshops.json)"]
    L --> M["Format summary card & display Raw JSON"]
    M --> N["Operator selects Status InlineKeyboard"]
    N --> O["Operator clicks 'Đúng, lưu lại' or 'Sai, sửa lại'"]
    O -->|Edit| P["Field-by-field correction loop EDIT_FIELD"]
    P --> Q["Confirm corrected summary"]
    Q --> R["Validation: validate_mmtb()"]
    O -->|Confirm| R
    R -->|Invalid Code| S["Warning Dialog: Sửa mã / Vẫn lưu"]
    S -->|Force Save| T["Duplicate Check: DuplicateService"]
    R -->|Valid Code| T
    T -->|Duplicate Found| U["Warning Dialog: Vẫn lưu / Hủy"]
    U -->|Cancel| V["End flow (Nothing saved)"]
    U -->|Force Save| W["SheetService: append_results()"]
    T -->|No Duplicate| W
    W --> X["Persist row to Google Sheet (gspread)"]
    X --> Y["Display position adjustment stepper [⬅️ dec | 🆗 keep | ➡️ inc]"]
```

### Sequence Walkthrough

```mermaid
sequenceDiagram
    autonumber
    actor User as Factory Operator
    participant Bot as Telegram Bot (initbot.py)
    participant API as FastAPI (app/routes.py)
    participant Trans as PaddleTransformer (app/paddle_transformer.py)
    participant Cloud as Baidu OCR / Gemini API
    participant Dup as DuplicateService (bot/services)
    participant Sheet as Google Sheets (gspread)

    User->>Bot: Sends machine nameplate photo
    Bot->>User: Displays OCR engine choice
    User->>Bot: Selects "Paddle OCR"
    Bot->>Bot: Downloads image from Telegram servers
    Bot->>API: POST /parse-text (multipart/form-data)
    API->>API: optimize_image_bytes() (resize > 1600px to JPEG 85)
    API->>Cloud: submit_ocr_job() -> receives jobId
    loop Poll status every 0.5s
        API->>Cloud: poll_ocr_job(jobId)
    end
    Cloud-->>API: Returns jsonUrl with OCR bounding boxes
    API->>Cloud: download_and_parse_jsonl()
    API->>Trans: transform_paddleocr_result()
    Trans-->>API: ParsedResult(machine_name, Mã MMTB, Model, Xưởng, Vị trí)
    API-->>Bot: Returns JSON OCRResponse
    Bot->>Bot: Injects user defaults from workshops.json
    Bot->>User: Displays structured preview & prompt for Status
    User->>Bot: Selects "Đang hoạt động" & confirms "Đúng, lưu lại"
    Bot->>Bot: validate_mmtb(code)
    Bot->>Dup: check_duplication_code(code)
    Dup->>Sheet: lookup_row_by_mmtb_raise_errors()
    Sheet-->>Dup: Code does not exist
    Dup-->>Bot: Duplicate check passed
    Bot->>Sheet: append_results(force=False)
    Sheet-->>Bot: Row inserted successfully
    Bot->>User: Success confirmation + position adjustment stepper buttons
```

### Step-by-Step Numbered Walkthrough

1. **Telegram Update Ingestion**: An incoming photo message triggers `handle_photo` in [initbot.py](file:///d:/Backup/WebDesign/Python/eqparsing/initbot.py). The largest photo resolution (`update.message.photo[-1]`) is cached in `context.user_data["pending_file_id"]`.
2. **Engine Selection**: The bot returns an inline keyboard allowing the operator to pick between Baidu PaddleOCR and up to five Gemini models.
3. **Image Download & Submission**: In `handle_engine_choice`, the bot fetches the image binary from Telegram via `context.bot.get_file(file_id)` and forwards it asynchronously using `httpx.AsyncClient` to either `/parse-text` or `/parse-text-gemini` in [app/routes.py](file:///d:/Backup/WebDesign/Python/eqparsing/app/routes.py).
4. **FastAPI Preprocessing**: [app/helpers.py](file:///d:/Backup/WebDesign/Python/eqparsing/app/helpers.py) executes `optimize_image_bytes`: if the image width or height exceeds `1600px`, it proportionally rescales the image via `Image.Resampling.LANCZOS` and re-encodes it as JPEG (quality 85) to optimize transmission latency.
5. **OCR Inference**:
   - **PaddleOCR Path**: `submit_ocr_job` uploads the file to Baidu AI Studio; `poll_ocr_job` queries status every 0.5 seconds until complete; `download_and_parse_jsonl` fetches the raw JSONL layout results.
   - **Gemini Path**: `call_gemini_ocr` sends the verified PIL image with structured response schema `EquipmentOCRResult` to the Google GenAI SDK with retry logic.
6. **Post-Processing & Transformation**:
   - For PaddleOCR, raw layout blocks pass to `transform_paddleocr_result` in [app/paddle_transformer.py](file:///d:/Backup/WebDesign/Python/eqparsing/app/paddle_transformer.py).
   - Blocks are grouped spatially by line, normalized across all known OCR corruption aliases, missing keys are recovered, and company branding names are filtered using the anchor-walk heuristic.
7. **User Defaults Override**: Back in `initbot.py`, the user's configured `workshop` and `current_position` (loaded from `workshops.json`) overwrite any blank or inaccurate location data parsed from the tag.
8. **Status Selection & Confirmation**: The user selects the machine's operational status (`handle_status_choice`), reviews the formatted card, and clicks "Đúng, lưu lại" or "✏️ Sai, sửa lại". If editing, the bot enters a field-by-field correction conversation (`_ask_next_field` -> `handle_field_input`).
9. **Validation Guard**: `_do_mmtb_validation_check` runs `validate_mmtb()` from [app/utils/validators.py](file:///d:/Backup/WebDesign/Python/eqparsing/app/utils/validators.py) against `Mã MMTB`. If invalid, the operator can edit or choose to force-save.
10. **Duplication Guard**: `DuplicateService.check_duplication_code` queries Google Sheets column B. If an identical non-exempt code exists, a warning gives the option to cancel or force-save.
11. **Persistence & Position Step**: `SheetService.append_results` calls `append_results_to_sheet_sync` in a thread pool, formatting the row `[TÊN MMTB, Mã MMTB, MODEL, XƯỞNG, VỊ TRÍ, TRẠNG THÁI]` into Google Sheets. Once saved, inline location adjustment stepper buttons (`get_position_adjustment_keyboard`) allow incrementing or decrementing the plant column coordinate with one click.

---

## 10. OCR Pipeline Details

### Preprocessing
Implemented in `optimize_image_bytes()` in [app/helpers.py](file:///d:/Backup/WebDesign/Python/eqparsing/app/helpers.py):
- Checks dimensions against `IMAGE_MAX_DIMENSION` (default: `1600px`).
- High-resolution phone camera images (frequently 4000×3000px, 5–10MB) are resized proportionally using high-quality `LANCZOS` filter.
- Converts colour spaces to `RGB` and encodes to JPEG (`IMAGE_JPEG_QUALITY=85`), shrinking payload sizes from ~6MB to <300KB and dramatically reducing upload and inference times.

### PaddleOCR Remote Engine Configuration
- **Model**: `PaddleOCR-VL-1.6` (configurable via `MODEL` env var).
- **Optional Payload Parameters**:
  - `useDocOrientationClassify: False` (disabled for speed and predictability on industrial plates).
  - `useDocUnwarping: False`.
  - `useChartRecognition: False`.
- **Polling Strategy**: Adaptive polling every `0.5s` (`POLL_INTERVAL`), timing out after `300s` (`MAX_WAIT_SECONDS`).

### Post-Processing & Parsing (`app/paddle_transformer.py`)
Industrial nameplates often feature challenging layouts: QR codes splitting text labels, missing colons, pipe tables, or manufacturer branding printed in giant bold letters above the equipment name. The transformer solves this in 5 distinct stages:

```text
[Raw JSON / Markdown]
         │
         ▼
[Stage 1: Block Extraction] ── Extracts bounding boxes and text from layoutParsingResults
         │
         ▼
[Stage 2: Spatial KV Parsing] ── Groups text boxes into horizontal lines (Y-delta <= 0.6*H),
         │                      sorts Left-to-Right, and matches key-value pairs
         ▼
[Stage 3: Key Normalization] ── Maps corruption variants ("mammtb", "v tri", "tri", "px")
         │                      to canonical keys: Mã MMTB, Model, Xưởng, Vị trí
         ▼
[Stage 4: Missing Field Recovery] ── Recovers split keys (e.g. promotes "trí" to "Vị trí")
         │                          and scans fallback text
         ▼
[Stage 5: Anchor-Walk Machine Name] ── Walks backwards from "Mã MMTB", discards company logos
         │                            (ĐẠI DŨNG, VIET HUNG), and extracts true equipment title
         ▼
[Clean ParsedResult]
```

### Known Limitations
- **Specular Glare**: Shiny metal nameplates photographed with flash create white glare spots that obliterate stamped serial numbers.
- **Extreme Angles / Warping**: Tags photographed from steep perspectives reduce OCR detection accuracy.
- **Physical Dirt and Abrasion**: Scratched, painted-over, or grease-coated nameplates may produce corrupted digits (addressed by the `/f` search & edit or inline correction flows).

---

## 11. Bot Commands and Handlers

| Command / Trigger | Handler Function | Description |
|---|---|---|
| `/start` | `start` | Clears conversation state, displays welcome message with current default factory/workshop/location, and shows main ReplyKeyboard. |
| `/help` | `help_cmd` | Displays bot usage guide and available commands. |
| `/hdsd` (`/huongdan`, `/guide`) | `hdsd_cmd` | Operator guide with one inline button per topic (OCR, editing, listing, labels, config). Sections render on demand via `guide:<KEY>` → `handle_guide_callback`. |
| `/list [xưởng]` (`/ds`, `/danhsach`) | `list_cmd` | Lists equipment from the sheet grouped by workshop. No argument shows a per-workshop overview with counts; an argument shows that workshop's machines (name, code, position, status), paginated at `LIST_PER_PAGE` (15) rows. Workshop buttons and ‹ › arrive as `list:<xưởng>` / `listpage:<xưởng>:<n>` → `handle_list_callback`. Matching ignores case and accents, so `ah2` finds `AH2`. |
| `/cancel` | `cancel` | Cancels any ongoing conversation or review session and resets state. |
| `/x` | `start_config_cmd` | Launches interactive multi-step wizard to select Factory -> Workshop -> Column Letter -> Column Number. |
| `/ws` | `ws_redirect_cmd` | Legacy command notice redirecting users to `/x`. |
| `/l [vị_trí]` | `set_location_cmd` | Quick-sets default column grid location (e.g. `/l B16`). If run without arguments, prompts for text. |
| `/sua <mã_mmtb>` (`/f`, `/edit`) | `find_mmtb_cmd` | Searches Google Sheets for an existing machine code, displays current data, and offers field-by-field in-place editing. All three spellings hit the same handler and the regex accepts any of them. |
| `/n` | `new_manual_cmd` | Initiates manual equipment addition without a photo. Fields are asked one at a time; send `-` to skip one, or use the picker to jump to a field. Skipping **Mã MMTB** (or tapping **⛔ Máy không có tem**) saves the literal `CHƯA CÓ MÃ` so the row is never blank. At the **Tên thiết bị** step it offers the templates from the `Danh sách các mẫu máy` tab; picking one fills the name and (when empty) the Model. Every field prompt also offers **🚫 Không có thông tin** → `field:clear` → `handle_field_clear_callback`, which blanks that field so it can be filled in by hand later — except **Mã MMTB**, which is saved as `CHƯA CÓ MÃ` (an empty code column is indistinguishable from a half-finished row). |
| `/top10 [reload]` (`/mau`) | `top10_cmd` | Prints the machine templates the `/n` flow offers. No argument reads the **in-memory cache** (no network call); `reload` re-reads the `Danh sách các mẫu máy` tab, so an edit takes effect without restarting the bot. Only ASCII aliases are registered: Telegram rejects a command name outside `[a-z0-9_]`, and `CommandHandler` raises at import — an accented `/mẫu` alias crashed the bot on startup. |
| `/qr [mã_mmtb]` | `qr_cmd` | Re-issues the QR label for an existing machine (looked up live from Google Sheets). |
| `/qrrefresh [mã_mmtb]` (`/taoqrcode`, `/refreshqr`) | `qrrefresh_cmd` | Rebuilds the **QRCODE** cell (column H) from the row's *current* data, writing the **label image** — the same PNG a normal save embeds, not the raw `MMTB\|...` payload. With no argument it first asks for the scope: **Tất cả dòng** (whole sheet) or **Một máy** (one machine by Mã MMTB). Passing a code skips the question. A row is rewritten when its cell is **empty** or holds the old `MMTB\|...` text; a row that already holds an image is left alone, because the image cannot be compared to the payload. Only column H is touched. Needed because the QR payload embeds the machine's fields, so it goes stale whenever a row is edited — including edits made by hand in Google Sheets, which the bot never sees. |
| `/start <mã_mmtb>` | `start` → `_handle_start_deeplink` | Deep-link entry point (used by the `QRCODE` sheet column): shows the live sheet card plus **Sửa thiết bị này** / **In lại thẻ** buttons. Not needed for the printed label, whose QR carries the data itself. |
| `qr_edit:<code>` | `handle_qr_callback` | From a scanned label: seeds the conversation and enters the shared `/f` field-edit loop. |
| `qr_again:<code>` | `handle_qr_callback` | From a scanned label: re-sends the QR image. |
| `📷 Đọc 1 hình` | `handle_main_menu_single` | Switches bot into single-image OCR mode. |
| `📚 Đọc nhiều hình`| `handle_enter_multi_image` | Switches bot into multi-image queue mode. |
| `📋 Danh sách thiết bị` | `handle_menu_list_button` | Same as `/list` (no argument → workshop overview). The reply keyboard sends text, not a command, so it needs its own entry point. |
| `📖 Hướng dẫn` | `handle_menu_guide_button` | Same as `/hdsd`. |
| `▶️ Tiến hành đọc` | `handle_multi_proceed` | Validates collected photo queue and opens OCR engine picker for concurrent batch execution. |
| `↩️ Trở về` | `handle_multi_go_back` | Exits multi-image queue mode and returns to main menu. |
| `pos_set:<pos>` | `handle_position_adjustment_callback` | Inline button callback triggered by `⬅️`, `🆗`, or `➡️` to increment, keep, or decrement column grid position. |
| `Photo Message` | `handle_batch_photo` (group `-2`) → `handle_photo` / `handle_multi_image_photo` | Every photo is first buffered by the album batcher. After a 2.5 s quiet gap: 1 photo → the original engine picker; 2+ photos → automatic engine, results, then the `Nháp` tab. Skipped while the explicit "📚 Đọc nhiều hình" mode is active. |
| `batch_engine:<key>` | `handle_batch_engine_choice` | Operator picks an engine after every automatic option returned 503. Exhausted engines are not offered again. |
| `batch_save:confirm` | `handle_batch_save` | Writes the reviewed album to the `Nháp` draft tab (no dedup, no QR). |
| `batch_save:cancel` | `handle_batch_cancel` | Discards the reviewed album. |

---

## 12. Configuration Reference

Beyond `.env` variables, the following project files control application behavior:

### QR Code Variables

| Variable | Default | Purpose |
|---|---|---|
| `TELEGRAM_BOT_USERNAME` | *(empty)* | Bot username **without `@`**. Used to build the `QRCODE` sheet column (a deep link that opens the bot) and never embedded in a printed label. When empty the bot resolves it once via `get_me()` and caches it in `bot_data`. |
| `QR_ENABLED` | `true` | Master switch. `false` = keep saving data, send no QR photos. |
| `QR_BOX_SIZE` | `8` | Module size in px. `8` is readable at ~4 cm print; `10` for A5 labels. Auto-raised to `10` for payloads > 900 chars. |
| `QR_BORDER` | `2` | Quiet zone in modules (`4` is the QR spec; `2` saves space on small labels). |
| `QR_ERROR_CORRECTION` | `M` | `L`/`M`/`Q`/`H` (~7/15/25/30 % recovery). Use `Q`/`H` for small or dirty labels. |
| `QR_TZ` | `Asia/Ho_Chi_Minh` | Timezone for the timestamp encoded inside the payload. Falls back to local time if the tz database is missing. |

> **Note:** only `qrcode[pil]` is added to `requirements.txt`. Pillow is already a dependency, and `qrcode` is **lazily imported**, so a host missing the package still starts — it just produces no QR.

### Label and Label-Image Variables

| Variable | Default | Purpose |
|---|---|---|
| `LABEL_ENABLED` | `true` | Emit the printable label (data + QR). `false` falls back to the plain QR photo. `QR_ENABLED=false` also disables it. |
| `LABEL_QR_CM` | `3.0` | Printed size of the QR square in centimetres (300 DPI output; print at 100 %). |
| `LABEL_FONT_PATH` / `LABEL_FONT_BOLD_PATH` | bundled Open Sans | Override the label fonts (must cover Vietnamese diacritics). |
| `LABEL_LOGO_PATH` | `assets/logo/logo.png` | Logo drawn in the top-left corner. Missing/unreadable file ⇒ no logo, never an error. When set it is **authoritative** (no silent fallback to the bundled file). |
| `LABEL_LOGO_HEIGHT_RATIO` | `0.16` | Logo height as a fraction of the QR box height. Raise to `0.25` for a bigger logo. |
| `LABEL_EMBED_IN_SHEET` | `true` | Upload the PNG to Drive and link it into the row with `=IMAGE()`. `false` keeps only the Telegram delivery. |
| `LABEL_EMBED_COLUMN_INDEX` | `7` | 0-based column for the image (`7` = `H`/`QRCODE`, `8` = `I`/`NGÀY KIỂM TRA`). |
| `LABEL_EMBED_IMAGE_HEIGHT` | `48` | Rendered image height **in pixels** inside the cell (mode 4, so width follows). |
| `LABEL_DRIVE_FOLDER` | `MMTB_Labels` | Drive folder that holds the uploaded PNGs (created if missing). |
| `LABEL_DRIVE_PARENT_FOLDER_ID` | *(empty)* | Folder in your own Drive shared with the service account as **Editor** (Route B only). |
| `LABEL_DRIVE_SHARED_ID` | *(empty)* | A Google Workspace **Shared Drive** id (Route B only). |
| `LABEL_APPSCRIPT_URL` | *(empty)* | **Route A.** Web App `/exec` URL from `apps_script/`. When set (with the secret) Drive is never contacted. |
| `LABEL_APPSCRIPT_SECRET` | *(empty)* | Must equal `SHARED_SECRET` inside the Apps Script. |
| `LABEL_APPSCRIPT_TIMEOUT` | `25` | Seconds to wait for Apps Script before giving up and logging the reason. |

### Label images in Google Sheets

A Sheets cell cannot hold image bytes directly from the API, so the bot has two
routes. Configure **one**:

#### Route A — Apps Script (recommended, works with a service account)

A service account has **zero Drive storage quota** (`storageQuota.limit = "0"`),
so it cannot upload a file anywhere — not even into a folder shared with it as
Editor (verified: creating a sub-folder succeeds, uploading a file always fails
with `storageQuotaExceeded`). The only way to store a real image is to let the
sheet create it: `SpreadsheetApp.newCellImage()` runs as *you*, inside the
spreadsheet, and needs no quota at all.

Setup is one paste into the sheet, ~5 minutes: see
**[`apps_script/README.md`](apps_script/README.md)**. In short:

1. Open the sheet → **Extensions → Apps Script**, paste
   [`apps_script/label_image_endpoint.gs`](apps_script/label_image_endpoint.gs).
2. Keep the `SHARED_SECRET` already in that file (or set your own everywhere).
3. **Deploy → New deployment → Web app**, execute as **Me**, access **Anyone**
   — *not* "Anyone with a Google account", and use the `/exec` URL, never
   `/dev`. Getting this wrong is the #1 failure: Google answers **HTTP 403 with
   an HTML page** (not a login page) and the script never runs, so fixing the
   secret has no effect.
4. Set `LABEL_APPSCRIPT_URL` (the `/exec` URL) and `LABEL_APPSCRIPT_SECRET` on
   the bot. The image lands in column H (`IMAGE_COLUMN = 8` in the script); the
   target tab is `TAB_NAME = 'Trang tính 1'` — the name must match exactly,
   including the space.

Verify without saving a record, **in a private/incognito window** (a signed-in
tab always succeeds and hides the problem): the `/exec` URL must answer
`{"ok":true,...}`. `%TEMP%\probe_endpoint.py` automates that check and prints
`PUBLIC` or `PRIVATE`.

#### Route B — Drive + `=IMAGE()` (needs real upload rights)

Only usable when the account genuinely can upload: a Workspace **Shared Drive**,
or an OAuth user instead of a service account. The PNG is uploaded, made
link-readable, and the row receives
`=IMAGE("https://drive.google.com/uc?export=view&id=<file>", 4, 48, 48)`.

| Variable | Purpose |
|---|---|
| `LABEL_DRIVE_FOLDER` | Folder name for uploads (default `MMTB_Labels`) |
| `LABEL_DRIVE_PARENT_FOLDER_ID` | Folder owned by a human, shared as Editor |
| `LABEL_DRIVE_SHARED_ID` | Workspace Shared Drive id (has real quota) |

If Route A is configured it is **exclusive**: Route B is skipped entirely — Drive
is never contacted, so a broken script reports its own reason instead of being
masked by a guaranteed `storageQuotaExceeded` 403 from Drive. Status strings
carry the remedy, e.g.
`skipped: apps script HTTP 403 — deployment is not public: set 'Who has access' to 'Anyone' and use the /exec URL, not /dev`.


#### Common to both routes

`google-api-python-client` and `requests` are in `requirements.txt`; both are
imported lazily, so a host without them still saves rows and sends labels.

Check the log after a save: `[EMBED] '<mã>' row <n>: ok` means the image was
stored. Any other value (`skipped: ...`) names the exact reason and never fails
the save — the row is written before this step runs.

### `app/config/factory_structure.py`
Defines the enterprise structural hierarchy of factories and constituent workshops:
- **An Hạ**: Xưởng AH1, AH2, AH3, AH4, AH6, AH8, AH9
- **Long An**: Xưởng LA1, LA2, LA3, LA4, LA5
- **Miền Trung**: Phân xưởng 1, Phân xưởng 2, Tổ Bảo trì Miền Trung
- **Nghi Sơn**: Nhà máy Phía Bắc, Tổ Thiết bị Nghi Sơn
- **Vũng Tàu**: Cảng / Xưởng lắp ráp, Tổ Cơ khí Vũng Tàu

To add or modify workshops, edit the `FACTORY_STRUCTURE` dictionary directly in this file.

### `workshops.json`
Local JSON store automatically created in the project root to persist user preferences across bot restarts:
- Key `"<user_id>"`: User's selected workshop string (e.g. `"Xưởng AH2"`).
- Key `"loc_<user_id>"`: User's selected column position (e.g. `"B16"`).
- Key `"fac_<user_id>"`: User's selected factory facility (e.g. `"An Hạ"`).

---

## 13. Testing and Diagnostics

### Running Automated Tests
The repository includes unit test coverage for code validation, PaddleOCR parsing, Gemini client dispatch, and duplicate checking. Run tests with:

```bash
pytest tests/ -v
```

To run with verbose print statements:
```bash
pytest tests/ -v -s
```

### Diagnostic Scripts
The repository includes several purpose-built diagnostic tools:

- **Compare Old vs. New Machine Name Parser**:
  ```bash
  python diagnose_failed_cases.py
  ```
  Evaluates all edge cases from `failed-test/raw.json` and prints before/after accuracy.
- **Diagnose OCR Drop-Off Pipeline**:
  ```bash
  python diagnose_pipeline.py
  ```
  Isolates whether fields are dropped during OCR detection, markdown rendering, or KV parsing.
- **Verify Google Sheets Connection & Write Permissions**:
  ```bash
  python diag_sheet.py
  ```
  Checks service account credentials, opens the target sheet, verifies row limits, performs a non-destructive test write, and cleans up.
- **Benchmark Pipeline Latency Across Test Images**:
  ```bash
  python scratch/benchmark_ocr.py
  ```
  Benchmarks latency and accuracy across all images in the `images/` folder.
- **Export QR Labels for Every Existing Row** (read-only, never writes to the sheet):
  ```bash
  python scratch/backfill_qr.py --out scratch/qr_out
  python scratch/backfill_qr.py --limit 20 --force
  ```
  Renders one PNG per equipment code so labels can be printed and stuck on machines.
- **Verify the Sheets Write Contract Against the Real Sheet**:
  ```bash
  python scratch/verify_sheet_write.py --dry-run   # read-only: header + dedup coverage
  python scratch/verify_sheet_write.py             # writes 1 test row, then deletes it
  ```
- **Create / Repair the Machine-Template Tab** (writes only the header and starter rows; never overwrites existing data):
  ```bash
  python scratch/setup_template_tab.py --dry-run   # preview
  python scratch/setup_template_tab.py             # create tab + header + starter rows
  python scratch/setup_template_tab.py --no-starter-rows
  ```
  Sets up the `Danh sách các mẫu máy` tab the `/n` flow reads. Safe to re-run: an existing header and existing data rows are left untouched. Run `/top10 reload` in the bot afterwards.
- **Rank the Machine Types Already in the Sheet** (read-only for Google Sheets — writes a local spreadsheet):
  ```bash
  python scratch/export_top_templates.py                 # top 10 by (name + model)
  python scratch/export_top_templates.py --limit 15
  python scratch/export_top_templates.py --by-name       # group on the name alone
  python scratch/export_top_templates.py --no-pause      # for scheduled runs
  python scratch/export_top_templates.py --no-excel      # print only
  ```
  Counts how often each machine type appears in the equipment sheet and prints the ranking, so the `Danh sách các mẫu máy` tab can be filled in by copying instead of counting rows. Grouping is by **(name + model)** by default: `Nguồn hàn` appears with several models, and collapsing them would lose the model — the part that makes a template worth picking. `--by-name` groups on the name alone and reports its most common model. Matching ignores case and accents; ties break alphabetically so two runs produce the same list. The script writes **`scratch/top_templates.xlsx`** (falls back to CSV without `openpyxl`) and **waits for Enter** before closing, so the table can be read and copied from the console. Nothing is written to Google Sheets on purpose — the tab is the operator's own list, and a script that rewrote it would silently undo hand edits. Run `/top10 reload` in the bot after pasting.
- **Pre-flight Check for `.env`** (run this first — nothing is written or sent):
  ```bash
  python scratch/check_env.py
  ```
  Verifies required variables, that the Telegram token is live (via `getMe`) and matches `TELEGRAM_BOT_USERNAME`, that the credentials file is a valid Service Account key, **and that the service account can actually open the target spreadsheet** — the step that causes most `SheetsUnavailableError` reports.
- **Stop Everything and Start Fresh** — stops the API server **and** all bots:
  ```bash
  python scratch/kill_bots.py                    # dry run: list what would be stopped
  python scratch/kill_bots.py --kill             # stop bot + API, frees port 8000
  python scratch/kill_bots.py --kill --bots-only # stop bots only, keep the API running
  ```
  Also detects a stale process still holding port 8000 even if its command line
  does not match. Use `--bots-only` to fix `409 Conflict` without dropping the API.
- **Show Running Processes** (read-only — lists the OCR API, bot, port 8000 and open terminals):
  ```bat
  show_running.bat
  ```
- **Stop Duplicate Bot Instances** (fixes `409 Conflict`):
  ```bash
  python scratch/kill_bots.py           # list candidates
  python scratch/kill_bots.py --kill    # terminate them
  ```


---

## 14. Troubleshooting / FAQ

### 1. `ValueError: At least one OCR engine must be configured` on FastAPI startup
- **Cause**: Neither PaddleOCR variables (`PADDLE_BASE_URL` + `PADDLE_API_KEY`) nor `GEMINI_API_KEY` were found in `.env`.
- **Fix**: Check `.env` and verify that either `PADDLE_API_KEY` or `GEMINI_API_KEY` is present and does not contain placeholder text like `your_gemini_api_key_here`.

### 2. `Paddle API authentication failure (401 Unauthorized)`
- **Cause**: The `PADDLE_API_KEY` has expired or is invalid.
- **Fix**: Generate a fresh token in Baidu AI Studio and update `PADDLE_API_KEY` in `.env`.

### 3. `Google Sheets Integration: inactive` or `gspread client unavailable`
- **Cause**: `credentials.json` is missing from the root directory and `GOOGLE_SHEETS_CREDENTIALS_JSON` is not set in `.env`.
- **Fix**: Place your Google Cloud Service Account JSON key at `credentials.json` or paste its raw JSON content into `GOOGLE_SHEETS_CREDENTIALS_JSON` in `.env`. Verify that the sheet is shared with the service account `client_email`.

### 4. `Service Accounts do not have storage quota` when embedding the label image
- **Symptom**: the row saves fine, but the log shows
  `[EMBED] Could not embed label image for row N: <HttpError 403 ... storageQuotaExceeded>`,
  and the log line `[EMBED] '<mã>' row N: skipped: ...` follows.
- **Cause**: a service account has `storageQuota.limit = "0"` and **cannot upload a file anywhere**.
  This is not a permissions problem — sharing a folder with the account as **Editor** does not help.
  Verified on the live account (`eqparsing-bot@ocr-mmtb.iam.gserviceaccount.com`): `files.create` for a
  *folder* succeeds inside the shared folder `MMTB_Labels`, but `files.create` with a file body always
  returns 403 `storageQuotaExceeded`, with and without `supportsAllDrives`. Only a Workspace
  **Shared Drive** (or OAuth delegation) can give this account storage.
- **Fix (recommended)**: switch to **Route A**, the Apps Script endpoint — the sheet creates the image
  itself with `SpreadsheetApp.newCellImage()` and no Drive quota is involved. Follow
  [`apps_script/README.md`](apps_script/README.md), then set `LABEL_APPSCRIPT_URL` and
  `LABEL_APPSCRIPT_SECRET`. Re-save a record; the log must show
  `[EMBED] Row N now shows the label image (stored by Apps Script).`
- **Alternative**: add the account to a Workspace **Shared Drive** and set `LABEL_DRIVE_SHARED_ID`.
- **Nothing is lost while you decide**: the label still arrives in Telegram and the row stays complete;
  only the in-sheet thumbnail is skipped.

### 5. The label has no logo
- **Cause**: `assets/logo/logo.png` is missing on the host (a fresh clone, or the file was not
  committed), or `LABEL_LOGO_PATH` points at something unreadable.
- A missing logo is **not** an error: the card renders with the header starting at the left margin.
- **Fix**: place a PNG at `assets/logo/logo.png` or set `LABEL_LOGO_PATH` to its absolute path. The
  log prints `[LABEL] Logo loaded from <path> (WxH)` on success and
  `[LABEL] Could not load logo <path>: <reason>` on failure.

### 6. `Telegram Bot: Conflict: terminated by other getUpdates request`
- **Cause**: Multiple bot instances are running concurrently with the same `TELEGRAM_BOT_TOKEN`.
- **Fix**: Terminate any background Python processes running `initbot.py` before starting a new instance.

### 8. `OCR Accuracy Low or Machine Name Misidentified`
- **Cause**: The nameplate image contains heavy company logos or skewed orientation.
- **Fix**: Ensure the operator snaps the photo straight-on without harsh reflective flash. In cases of imperfect recognition, use the bot's interactive "✏️ Sai, sửa lại" prompt or `/f` lookup to adjust values.

### 9. `telegram.error.TimedOut` / `httpx.ConnectTimeout` on startup
Symptom — the bot dies immediately with:

```
Network Retry Loop (Bootstrap Initialize Application): Timed out ...
  telegram/request/_httpxrequest.py -> raise TimedOut
httpcore.ConnectTimeout
```

- **Cause**: **Outbound TCP 443 to Telegram is blocked** (ISP-level block on `149.154.0.0/16`, corporate firewall, or a VPN that does not cover this process). It is *not* a bad token: `ConnectTimeout` means no HTTP response was ever received. A bad token would give `Unauthorized`; a duplicate instance gives `Conflict`.
- **Verify** (PowerShell):
  ```powershell
  $ProgressPreference='SilentlyContinue'
  Test-NetConnection api.telegram.org -Port 443 -InformationLevel Quiet   # False = blocked
  ```
- **Fix**, in order of preference:
  1. Route Telegram traffic through a proxy — set `TELEGRAM_PROXY=http://127.0.0.1:7890` (socks5 also works). The bot applies it **only to Telegram**, so Gemini and the local API call are unaffected. Never export `HTTPS_PROXY` globally for this: it would reroute the Gemini calls too.
  2. Enable a VPN in TUN/system-proxy mode.
  3. Deploy to a host with unrestricted outbound access (Render, VPS outside the network) — see §15.

The bot now probes `https://api.telegram.org` at startup and prints one actionable line (then exits) instead of a 60-line traceback.

### 10. Bot answers slowly the first time after a period of inactivity (Render free tier)
- **Cause**: Free Render web services are suspended after ~15 minutes without inbound traffic. The Telegram long-polling socket dies with them, so the next photo triggers a cold start (~50 s).
- **Fix**: keep the instance awake with the Cloudflare Worker cron in §15.6, and/or upgrade the bot service to an always-on plan.

---

## 15. Deployment Notes

### Render.com Production Deployment

> [!IMPORTANT]
> **Free-tier, two-service layout.** [render.yaml](render.yaml) now defines **two** services:
> | Service | Type | Command | Purpose |
> |---|---|---|---|
> | `equipment-ocr-api` | web | `uvicorn app.main:app` | FastAPI OCR backend (`/parse-text-gemini`, `/health`) |
> | `equipment-ocr-bot` | web | `python initbot.py` | Telegram bot daemon + its own `/health` keep-alive endpoint |
>
> PaddleOCR is **not** deployed (Gemini only), and the bot runs as a `web` service rather than a `worker` so that both stay on the free tier. The trade-off is that free instances sleep when idle — §15.6 solves that with a Cloudflare cron.

#### Option A: Render Blueprints (Recommended)

1. Push this repository to GitHub (the branch you want to deploy, e.g. `feat/qr-codes-and-key-rotation`).
2. Create an **Environment Group** in the Render Dashboard (e.g. `equipment-ocr-secrets`) holding every secret, so both services read one copy:
   | Variable | Notes |
   |---|---|
   | `TELEGRAM_BOT_TOKEN` | from @BotFather |
   | `TELEGRAM_BOT_USERNAME` | **without** `@` |
   | `GEMINI_API_KEY`, `GEMINI_API_KEY_2..5` | keys 3–5 optional |
   | `GOOGLE_SHEETS_CREDENTIALS_JSON` | service-account JSON **on a single line** |

   Generate the single-line JSON (run in the project root):
   ```powershell
   (Get-Content credentials.json -Raw | ConvertFrom-Json | ConvertTo-Json -Depth 12 -Compress)
   ```
   Do **not** escape the quotes — [app/helpers.py](app/helpers.py) passes the value straight to `json.loads`.
3. In the Render Dashboard choose **New → Blueprint**, connect the repository, pick the branch, and click **Apply**. Render reads `render.yaml` and creates both services (region `singapore`).
4. Open the **Google Sheet** (`OCR_EQ_PARSER`) → **Share** → paste the service account's `client_email` with **Editor** rights. Skipping this is the #1 cause of `SheetsUnavailableError`.
5. Verify:
   - `https://equipment-ocr-api.onrender.com/health` → HTTP 200 (`status` is `degraded` only if Paddle is missing, which is expected).
   - Bot service logs show `[SETTINGS]`, `[KEEPALIVE] Listening on ...` and `Bot running | Paddle: disabled ...`, with **no** `ConnectTimeout`.
   - Offline pre-flight checks (no deploy needed):
     ```bash
     python scratch/validate_render_yaml.py            # schema + env/model/plan contract
     python scratch/validate_render_yaml_negative.py   # proves the validator still catches regressions
     ```
6. **Stop any local bot** before using the deployed one — two pollers on the same token produce `409 Conflict`:
   ```bash
   python scratch/kill_bots.py --kill --bots-only
   ```

#### How the two services talk to each other
`API_BASE_URL` on the bot service is **`https://equipment-ocr-api.onrender.com`** — the public URL. Do *not* use the internal hostname (`http://equipment-ocr-api:8000`): a **Free** web service can *send* private-network requests but **cannot receive them**, so the bot gets a `ConnectError` on every photo. Keep the value in sync with the hostname Render actually assigned to the API service (Dashboard → service → the `…onrender.com` link at the top).

#### Secrets are created empty — you must paste them
`sync: false` in `render.yaml` means "Render creates this variable with **no value** and asks for it in the Dashboard". If the prompt is skipped, both services boot with `""` and fail:

| Service | Log line | Meaning |
|---|---|---|
| `equipment-ocr-api` | `ValueError: Configuration validation failed. At least one OCR engine must be configured.` | every `GEMINI_API_KEY*` is empty |
| `equipment-ocr-bot` | `TELEGRAM_BOT_TOKEN is not set. …` | the token is empty |

Fix it after the fact without re-applying the Blueprint: **service → Environment → click the masked row → paste the value → Save** (the service restarts on its own). If you filled the `equipment-ocr-secrets` group instead, press **Update** on each linked service — group edits are not pushed automatically.

#### `workshops.json` persistence
`workshops.json` is **committed to the repository** (it holds only Telegram user-id → workshop/location defaults, no secrets), so the bot restores existing preferences on every deploy. Runtime changes are written back with an atomic temp-file + `os.replace`, which also fixes the previous behaviour where a missing target directory silently discarded the write.

If you prefer runtime writes to survive redeploys, attach a Render **Disk** (paid) mounted at e.g. `/var/data` and set `BOT_DATA_DIR=/var/data`; the bot seeds that directory from the committed snapshot on first boot.

#### Why `credentials.json` is not deployed
`credentials.json` is git-ignored and must never be committed. On Render it is replaced by `GOOGLE_SHEETS_CREDENTIALS_JSON` (see step 2).

#### Option B: Dedicated VPS / Linux Systemd Deployment
   uvicorn app.main:app --host 0.0.0.0 --port $PORT
   ```
4. In the Render service dashboard, add your sensitive secrets (`PADDLE_API_KEY`, `GEMINI_API_KEY`, `GOOGLE_SHEETS_CREDENTIALS_JSON`).

#### Option B: Dedicated VPS / Linux Systemd Deployment
When running on an Ubuntu/Debian Linux VPS:

1. Create a systemd service file for FastAPI (`/etc/systemd/system/eq-api.service`):
   ```ini
   [Unit]
   Description=Equipment OCR FastAPI Service
   After=network.target

   [Service]
   User=www-data
   WorkingDirectory=/opt/eqparsing
   EnvironmentFile=/opt/eqparsing/.env
   ExecStart=/opt/eqparsing/.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
   Restart=always

   [Install]
   WantedBy=multi-user.target
   ```
2. Create a systemd service file for the Telegram Bot (`/etc/systemd/system/eq-bot.service`):
   ```ini
   [Unit]
   Description=Equipment OCR Telegram Bot Daemon
   After=network.target eq-api.service

   [Service]
   User=www-data
   WorkingDirectory=/opt/eqparsing
   EnvironmentFile=/opt/eqparsing/.env
   ExecStart=/opt/eqparsing/.venv/bin/python initbot.py
   Restart=always

   [Install]
   WantedBy=multi-user.target
   ```
3. Enable and start both services:
   ```bash
   sudo systemctl daemon-reload
   sudo systemctl enable --now eq-api.service eq-bot.service
   ```

> [!NOTE]
> **Polling vs. Webhook**: The bot daemon currently runs in long-polling mode via `app.run_polling()`. Long-polling requires no public domain, SSL certificate, or inbound open ports for Telegram, making it ideal for firewalled factory intranets.

#### 15.6 Keeping the free tier awake — Cloudflare Worker cron (every 14 min 30 s)

A free Render web service is **suspended after ~15 minutes without inbound traffic**, which kills the long-polling socket: the bot looks offline until the next photo triggers a ~50 s cold start. If you do not want to pay for an always-on instance, ping the services from outside.

`initbot.py` exposes a tiny ASGI endpoint on `$PORT` (started from PTB's `post_init`, stopped in `post_shutdown`):

| Path | Response |
|---|---|
| `GET /` and `GET /health` | `200` + `{"status":"healthy","telegram_polling":true,...}` once polling runs; `503` + `{"status":"starting"}` while booting |
| anything else | `404` |

> Why a Worker cron and not `UptimeRobot`? Both work — but Cloudflare Workers are free, scriptable, and already give you retry logic. Any pinger that hits the URL every ≤15 min is enough.

##### Step 1 — Local sanity check of the endpoint
```bash
python initbot.py
# in another terminal:
curl -i http://127.0.0.1:8080/health      # 200 while polling, 503 during boot
```
Offline self-test for the endpoint + settings store (no token needed):
```bash
python scratch/keepalive_selftest.py
```

##### Step 2 — Install Wrangler and log in
```bash
npm install -g wrangler      # or: npx wrangler@latest
wrangler login
```

##### Step 3 — Deploy the Worker
The Worker lives in [cloudflare/](cloudflare/): [`worker.js`](cloudflare/worker.js) and [`wrangler.toml`](cloudflare/wrangler.toml).
```bash
cd cloudflare
wrangler deploy
```
`wrangler.toml` already contains `triggers = { crons = ["*/1 * * * *"] }` — one trigger per minute. The handler only performs a **real ping when `Date.now()/1000 % PING_INTERVAL_SECONDS < 60`** (870 s = 14 min 30 s), i.e. exactly every **14 min 30 s**. Plain cron syntax cannot express 14.5 minutes (and `*/15` drifts relative to Render's idle timer), which is why the gate lives in code.

Request budget: 1,440 cron invocations/day + ~103 real pings × 2 services ≈ **1,646/day**, against the free Workers allowance of **100,000/day** and **5 Cron Triggers per account**.

##### Step 4 — Store the target URLs as secrets
Replace the domains with those Render assigned to your two services:
```bash
wrangler secret put RENDER_BOT_URL     # https://equipment-ocr-bot.onrender.com
wrangler secret put RENDER_API_URL     # https://equipment-ocr-api.onrender.com
```
Optional:
```bash
wrangler secret put PING_INTERVAL_SECONDS   # e.g. 870 — leave unset to use the wrangler.toml value
wrangler secret put PING_SECRET             # sent as X-Ping-Secret; the Render services do not check it
```
> Only **one** of `wrangler secret put X` **or** `[vars] X` should exist for a given key: the dashboard value wins, and a plain-text `[vars]` entry overrides nothing but makes the real value visible in the repo. `RENDER_BOT_URL`/`RENDER_API_URL` are secrets because they tie the Worker to your deployment.
>
> There is **no** free custom subdomain per Worker on the Workers Free plan; your Worker URL is `https://ocr-bot-keepalive.<your-subdomain>.workers.dev`. Anyone with that URL can trigger an immediate ping (the `fetch` handler always pings) — that is harmless, it only spends your own request quota.

`wrangler.toml` pins `HEALTH_PATH = "/health"` and `PING_INTERVAL_SECONDS = "870"` (read from `env`, so a dashboard value overrides it; unparsable or out-of-range values fall back to 870).

##### Step 5 — Verify
1. Open `https://ocr-bot-keepalive.<your-subdomain>.workers.dev/` in a browser. The `fetch` handler pings both services immediately and returns a JSON report:
   ```json
   { "source": "manual",
     "results": [
       { "url": "https://equipment-ocr-bot.onrender.com/health", "ok": true, "status": 200, "ms": 412, "attempts": 1, "error": null },
       { "url": "https://equipment-ocr-api.onrender.com/health", "ok": true, "status": 200, "ms": 388, "attempts": 1, "error": null }
     ] }
   ```
2. `wrangler tail` and wait for a scheduled run — you should see
   `[keepalive] OK https://equipment-ocr-bot.onrender.com/health -> 200`.
3. In the Cloudflare dashboard → **Workers & Pages → ocr-bot-keepalive → Triggers**, confirm the cron is active (propagation can take up to 15 minutes).
4. Offline unit test of the gating/retry logic (Node 18+, no account needed):
   ```bash
   node cloudflare/worker.test.mjs
   ```

##### Notes and gotchas
- **Cold-start budget.** Telegram clients time out at ~55 s. A cold start is ~50 s, so the *first* interaction after a sleep can still feel slow. The cron keeps that window small but cannot remove it; upgrade the bot service to an always-on plan if it must never sleep.
- **Free tier hours.** Render's free plan includes 750 instance-hours/month **per workspace**; two services running 24/7 use ~1,460 h. Two services fit, a third would not.
- **`503` is retried.** A ping that lands mid-boot returns `503`; the Worker waits 20 s and retries (3 attempts), so a sleeping service is not reported as down.
- **Only one poller.** Keep-alive does not change the `409 Conflict` rule: never run the local bot and the Render bot on the same token simultaneously.
- **Ping URL, not `/docs`.** `/health` on the API also exercises the Gemini credential check, so it doubles as a real readiness signal.


---

## 16. Contributing and Code Style

### Branching and Workflow
- Create descriptive feature branches from `main` (e.g. `feature/add-workshop`, `fix/paddle-alias`).
- Keep pull requests small and focused.

### Code Style & Linting
- Follow **PEP 8** conventions.
- Maintain comprehensive logging: use `logger = logging.getLogger(__name__)` and structured log prefixes (e.g. `[MULTI]`, `[CONFIG FLOW]`, `[BOT]`).
- Do not commit secrets, API tokens, or `credentials.json` files to Git.

### Adding a New OCR Key Alias
If real factory tags introduce new variations for fields (e.g. a different label for location):
1. Open [app/paddle_transformer.py](file:///d:/Backup/WebDesign/Python/eqparsing/app/paddle_transformer.py).
2. Add the normalized variant string to `_ALIAS_MAP`.
3. Add corresponding unit test cases in [tests/test_paddle_transformer.py](file:///d:/Backup/WebDesign/Python/eqparsing/tests/test_paddle_transformer.py).
4. Run `pytest tests/` to confirm that tests pass without regressions.

### Adding a New Workshop or Plant
1. Open [app/config/factory_structure.py](file:///d:/Backup/WebDesign/Python/eqparsing/app/config/factory_structure.py).
2. Add the factory key and workshop strings into `FACTORY_STRUCTURE`.
3. The `/x` bot command will dynamically generate the new selection buttons.

---

## 17. License and Maintainers

### License
TODO: confirm — No `LICENSE` file is currently present in the repository root. Please add a suitable open-source or proprietary software license (e.g., MIT, Apache 2.0, or Proprietary).

### Maintainers & Contact
TODO: confirm — Please specify the project maintainers, internal engineering team, or contact email for reporting issues.
