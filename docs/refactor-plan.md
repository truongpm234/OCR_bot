# Refactor Plan: Modularizing `initbot.py`

## 1. Purpose & Ground Rules
- **Pure structural refactor**: zero behavior changes, no bug fixes, no new features, no renamed user-facing Vietnamese/English strings, no changes to Telegram command names, `callback_data` values, conversation state integer values, Google Sheet column mappings, or environment variable names.
- **`initbot.py` remains the entry point** (`python initbot.py` in `Procfile`, `render.yaml`, `run_local.bat`, `show_running.bat`, and `README.md`).
- **Adapt to existing codebase**: The project already has `bot/services/` (12 modules) and `bot/ui/field_picker.py`. Rather than introducing a second top-level bot package, the refactored modules will extend `bot/`.

---

## 2. Inventory of `initbot.py` (5,458 lines)

### A. Imports & Side-Effectful Module Initialization
- **Stdlib**: `os`, `json`, `logging`, `asyncio`, `typing`, `unicodedata`, `re`, `html`, `enum.Enum`, `time` (inline in `handle_multi_engine_choice`).
- **Third-party**: `httpx`, `dotenv.load_dotenv`, `telegram.*`, `telegram.ext.*`, `telegram.error.*`, `uvicorn` (lazy inside `_start_keepalive_server`).
- **Project**: `bot.services.*`, `bot.ui.field_picker`, `app.helpers`, `app.schemas.OCRResult`, `app.config.factory_structure.FACTORY_STRUCTURE`, `app.utils.validators`.
- **Import-time side effects**:
  - `logging.basicConfig(...)`
  - `load_dotenv()`
  - `sheet_service = SheetService()` and `duplicate_service = DuplicateService(sheet_service=sheet_service)`
  - `from app import helpers` triggers `app/helpers.py` initialization (GenAI clients).
  - `config_conv_handler` and `conv_handler` instantiated at module scope.

### B. Configuration & Constants
- **Env vars**: `BOT_TOKEN` (`TELEGRAM_BOT_TOKEN`), `GEMINI_MODEL`, `GEMINI_MODEL_2..5`, `API_BASE_URL` / `OCR_API_URL`, `PADDLE_ENDPOINT`, `GEMINI_ENDPOINT`, `PADDLE_ENABLED` (`PADDLE_BASE_URL`/`JOB_URL` + `PADDLE_API_KEY`/`TOKEN`), `TELEGRAM_PROXY`, `BOT_DATA_DIR`, `KEEPALIVE_HOST`, `KEEPALIVE_PORT` (`PORT`).
- **Conversation states**:
  - `SELECT_ENGINE..DUP_WARN = range(7)` (`0..6`)
  - `CFG_SELECT_FACTORY..CFG_SELECT_NUMBER = range(8, 12)` (`8..11`)
  - `EDIT_PICK = 12`, `ENTER_NOTE = 13`, `MANUAL_ENTER_MODEL = 14`, `MANUAL_ENTER_NAME = 15`, `QRREFRESH_ENTER_CODE = 91`.
- **`BotState(str, Enum)`**: `NORMAL`, `MULTI_IMAGE_COLLECTING`, `MULTI_IMAGE_SELECTING_MODEL`, `MULTI_IMAGE_PROCESSING`, `MULTI_IMAGE_REVIEW`, `MULTI_IMAGE_SAVING`.
- **Callback & UI constants**: `CB_MULTI_*`, `CB_PADDLE`, `CB_GEMINI*`, `CB_CONFIRM_*`, `CB_SAVE_*`, `CB_FIND_*`, `CB_MANUAL_*`, `CB_SKIP_FIELD`, `CB_PICK_*`, `CB_MMTB_*`, `NO_CODE_PLACEHOLDER`, `CB_DUP_*`, `CB_NOTE_*`, `NOTE_PRESETS`, `CB_QRREFRESH_*`, `CB_FIELD_CLEAR`, `CLEARABLE_FIELDS`, `FIELDS`, `PICKER_FIELDS`, `EDITED_KEYS`, `NAME_SUGGESTIONS_KEY`, `NOTE_KEY`, `NOTE_LABEL`, `NOTE_MAX_LEN`, `_NOTE_ASKED`, `STATUS_CHOICES`, `STATUS_BY_CALLBACK`, `DEFAULT_STATUS`, `_KEY_ALIASES`, `MENU_TEXT_LIST`, `MENU_TEXT_GUIDE`, `LIST_PER_PAGE`, `GUIDE_SECTIONS`, `BOT_COMMANDS`, `TELEGRAM_API_ROOT`, `WORKSHOP_FILE`, `_SETTINGS_PATH`, `_SETTINGS_VOLUME_MANAGED`.

### C. Shared Mutable State & Classes
- `sheet_service` (`SheetService`), `duplicate_service` (`DuplicateService`)
- `_SettingsBootstrapped.done` (one-shot seed guard for `workshops.json`)
- `_MessageShim`, `_AnonymousUser` (adapter classes for typed-NOTE save resumption)
- `context.user_data` / `context.bot_data` keys managed across handlers.

### D. Functions & Handlers by Responsibility
1. **Utils & Formatting**: `_normalize`, `_get_kv`, `_mark_edited`, `_edited_key_list`, `_clear_manual_model_state`, `get_adjacent_positions`, `_format_result`, `_normalise_note`, `_format_result_with_note`, `_format_multi_results`, `_build_equipment_card_text`, `_label_png_bytes`.
2. **User Settings (`workshops.json`)**: `_bootstrap_settings_file`, `_load_settings`, `_save_settings`, `save_user_workshop`, `get_user_workshop`, `save_user_location`, `get_user_location`, `save_user_config`, `load_user_config`.
3. **Keyboards & Menu Helpers**: `MAIN_MENU_KEYBOARD`, `MULTI_IMAGE_KEYBOARD`, `REMOVE_KEYBOARD`, `show_main_menu`, `show_multi_image_menu`, `hide_bottom_menu`, `status_keyboard`, `get_position_adjustment_keyboard`, `get_factory_keyboard`, `get_workshop_keyboard`, `get_letter_keyboard`, `get_number_keyboard`, `_build_equipment_card_buttons`, `_guide_keyboard`, `_list_workshop_keyboard`, `_name_suggestion_rows`, `_field_slot`, `_picker_slot_key`, `_picker_slot_label`, `_short_value`, `_picker_shortcut_row`, `_picker_markup`, `_multi_engine_keyboard`.
4. **Persistence & OCR Helpers**: `_persist_and_report`, `_last_saved_row`, `_send_equipment_qr`, `_embed_label_in_sheet`, `_send_batch_qr`, `_ocr_one_image`, `_apply_context_overrides`.
5. **Handlers**:
   - **Commands & general**: `ws_redirect_cmd`, `set_location_cmd`, `handle_position_adjustment_callback`, `start`, `hdsd_cmd`, `handle_menu_list_button`, `handle_menu_guide_button`, `handle_guide_callback`, `list_cmd`, `handle_list_callback`, `help_cmd`, `cancel`, `top10_cmd`, `handle_unexpected_text`.
   - **Config flow (`/x`)**: `start_config_cmd`, `handle_cfg_factory_choice`, `handle_cfg_workshop_choice`, `handle_cfg_letter_choice`, `handle_cfg_back`, `handle_cfg_number_choice`, `cancel_config`.
   - **QR / Label flow**: `_handle_start_deeplink`, `qr_cmd`, `qrrefresh_cmd`, `handle_qrrefresh_scope_callback`, `handle_qrrefresh_code_input`, `_run_qrrefresh`, `handle_qr_callback`.
   - **Single-image scan flow**: `handle_photo`, `handle_engine_choice`, `handle_confirmation`, `handle_save_confirmation`.
   - **Save & Validation core**: `_save_ocr_data`, `_do_mmtb_validation_check`, `_run_duplication_check_and_save`, `handle_dup_warn_callback`.
   - **Field picker & sequential prompt**: `_load_name_suggestions`, `_ask_next_field`, `_show_field_picker`, `_prompt_field`, `_back_to_picker`, `_show_correction_summary`.
   - **Note flow**: `_offer_note`, `_note_answered`, `handle_note_callback`, `_after_note_answered`, `_store_note_and_return`, `handle_note_input`, `_resume_save_after_note`.
   - **Edit callbacks & text input**: `handle_name_suggestion_callback`, `handle_pick_callback`, `handle_field_input`, `handle_status_callback`, `handle_field_clear_callback`, `handle_edit_keep_callback`, `handle_edit_skip_callback`, `handle_mmtb_warn_callback`.
   - **Manual add flow (`/n`)**: `new_manual_cmd`, `_apply_resolved_model`, `_ask_manual_model`, `handle_manual_model_input`, `handle_manual_model_callback`, `handle_manual_name_input`, `handle_stale_model_callback`, `handle_manual_save_confirmation`.
   - **Find & edit flow (`/f`, `/sua`, `/edit`)**: `find_mmtb_cmd`, `handle_find_edit_choice`, `handle_find_save_confirmation`.
   - **Multi-image flow**: `handle_main_menu_single`, `handle_enter_multi_image`, `handle_multi_image_photo`, `handle_multi_go_back`, `handle_multi_proceed`, `handle_multi_engine_choice`, `handle_multi_save_confirm`, `handle_multi_cancel`.
6. **Errors, Keepalive & Bootstrap**: `handle_error`, `check_telegram_reachable`, `_keepalive_handler`, `_build_keepalive_app`, `_start_keepalive_server`, `_stop_keepalive_server`, `_post_init`, `_register_bot_commands`, `_post_shutdown`, `config_conv_handler`, `conv_handler`, `__main__` registration & `app.run_polling(...)`.

---

## 3. Target Module Tree

```text
initbot.py                          # Thin entry point (calls bot.bootstrap.run_bot())
bot/
  __init__.py
  config.py                         # Env loading + endpoint/proxy/keepalive/settings path config
  logging_config.py                 # logging.basicConfig setup
  states.py                         # Conversation state ints + BotState enum
  constants.py                      # Callbacks, FIELDS, STATUS_CHOICES, NOTE_*, BOT_COMMANDS, etc.
  runtime.py                        # Shared module singletons: sheet_service, duplicate_service
  keepalive.py                      # check_telegram_reachable + ASGI /health keepalive server
  bootstrap.py                      # ConversationHandlers, build_application, register_handlers, hooks, run_bot
  utils/
    __init__.py
    kv.py                           # _normalize, _get_kv, _mark_edited, _edited_key_list, _clear_manual_model_state, get_adjacent_positions
    formatting.py                   # _format_result, _normalise_note, _format_result_with_note, _format_multi_results, _build_equipment_card_text
    shims.py                        # _MessageShim, _AnonymousUser
  services/
    ... (existing 12 services) ...
    settings_service.py             # workshops.json bootstrap/load/save + workshop/location/config helpers
    ocr_client.py                   # _ocr_one_image, _apply_context_overrides
    persistence.py                  # _persist_and_report, _last_saved_row, _send_equipment_qr, _label_png_bytes, _embed_label_in_sheet, _send_batch_qr
  ui/
    field_picker.py                 # (existing)
    messages.py                     # GUIDE_SECTIONS
    keyboards.py                    # ReplyKeyboards + InlineKeyboardMarkup builders + picker markup helpers
  handlers/
    __init__.py
    errors.py                       # handle_error
    config_flow.py                  # /x flow handlers
    save_core.py                    # _save_ocr_data, _do_mmtb_validation_check, _run_duplication_check_and_save, handle_dup_warn_callback
    field_picker_flow.py            # _load_name_suggestions, _ask_next_field, _show_field_picker, _prompt_field, _back_to_picker, _show_correction_summary
    note_flow.py                    # _offer_note, _note_answered, handle_note_callback, _after_note_answered, _store_note_and_return, handle_note_input, _resume_save_after_note
    edit_flow.py                    # handle_name_suggestion_callback, handle_pick_callback, handle_field_input, handle_status_callback, handle_field_clear_callback, handle_edit_keep_callback, handle_edit_skip_callback, handle_mmtb_warn_callback
    scan_flow.py                    # handle_photo, handle_engine_choice, handle_confirmation, handle_save_confirmation
    manual_flow.py                  # /n handlers
    find_flow.py                    # /f, /sua, /edit handlers
    qr_flow.py                      # _handle_start_deeplink, /qr, /the, /qrrefresh handlers + handle_qr_callback
    commands.py                     # /start, /help, /hdsd, /list, /top10, /cancel, /ws, /l, menu buttons, handle_unexpected_text
    multi_image_flow.py             # Multi-image mode handlers
```

---

## 4. Dependency Graph & Risks

### One-Way Dependency Flow (Zero Circular Imports)
1. `config`, `logging_config`, `states`, `constants` (no intra-bot imports; `constants` imports `bot.ui.field_picker`)
2. `runtime` (imports `bot.services.sheet_service`, `bot.services.duplicate_service`)
3. `utils/*` (`kv`, `formatting`, `shims`) -> `config`, `constants`
4. `services/settings_service`, `services/ocr_client`, `services/persistence` -> `config`, `constants`, `runtime`, `utils/*`
5. `ui/messages`, `ui/keyboards` -> `config`, `constants`, `utils/*`, `ui/field_picker`, `ui/messages`
6. `handlers/save_core`, `handlers/field_picker_flow`, `handlers/config_flow`, `handlers/multi_image_flow`, `handlers/errors` -> `states`, `constants`, `config`, `runtime`, `utils/*`, `services/*`, `ui/*`
7. `handlers/note_flow` -> `handlers/save_core`, `handlers/field_picker_flow`, `states`, `constants`, `utils/*`
8. `handlers/edit_flow` -> `handlers/note_flow`, `handlers/save_core`, `handlers/field_picker_flow`, `states`, `constants`, `utils/*`
9. `handlers/scan_flow`, `handlers/manual_flow`, `handlers/find_flow`, `handlers/qr_flow` -> `handlers/field_picker_flow`, `handlers/save_core`, `services/*`, `ui/*`, `utils/*`
10. `handlers/commands` -> `handlers/qr_flow`, `ui/*`, `services/*`, `utils/*`
11. `keepalive`, `bootstrap` -> `config`, `states`, `constants`, `handlers/*`
12. `initbot.py` -> `bot.bootstrap`

### Identified Risks & Mitigation
1. **Existing tests import & monkeypatch `initbot` directly**: 16 test files in `tests/` import `initbot`; two (`test_command_names.py`, `test_status_step_removed.py`) read `Path(initbot.__file__)`. As each module is migrated, test imports/monkeypatches will be updated to target the authoritative module without relaxing any assertions.
2. **Cross-module function monkeypatching**: Where tests monkeypatch helpers called across handler modules (e.g. `_ask_next_field`, `_back_to_picker`, `_show_correction_summary`, `_show_field_picker`, `_persist_and_report`, `_send_equipment_qr`, `_resume_save_after_note`, `get_user_location`), referencing them via module attribute or updating test monkeypatch targets keeps patching deterministic.
3. **Import-time side effects**: `logging.basicConfig`, `load_dotenv()`, and `sheet_service`/`duplicate_service` creation currently run on import. Keep `logging_config.setup_logging()`, `load_dotenv()`, and `runtime` singletons preserving identical timing.
4. **`_SETTINGS_PATH` / `_bootstrap_settings_file()` path resolution**: `_bootstrap_settings_file()` previously used `os.path.dirname(os.path.abspath(__file__))` (repo root) to find the seed `workshops.json`. Moving it into `bot/services/settings_service.py` must resolve the repo root (`PROJECT_ROOT`), NOT `bot/services/`!
5. **Known untouched bug in `initbot.py`**: `_format_multi_results(classified)` is defined with 1 parameter (line 4367) and called with `(classified, _ocr_elapsed)` (line 4680). Do NOT fix during refactor; document in `FOUND ISSUES`.

---

## 5. Recorded Baseline (Pre-Refactor)

- **Start command**: `python initbot.py` (with `TELEGRAM_BOT_TOKEN` set; optional `TELEGRAM_PROXY`, `API_BASE_URL`, `BOT_DATA_DIR`, `PORT`).
- **Existing test suite**: `819 passed` (`PYTHONPATH=.;.venv\Lib\site-packages python -m pytest -q`).
- **`BOT_COMMANDS` (10)**: `['n', 'sua', 'list', 'x', 'qr', 'qrrefresh', 'top10', 'hdsd', 'cancel', 'help']`.
- **`app.add_*` registrations in `__main__` (29 total)**:
  - Group `-1`: `MessageHandler(PHOTO, handle_multi_image_photo)` (1)
  - Group `0`: 27 handlers (`start`, `help`, `cancel`, `qr`, `qrrefresh_conversation`, `the`, `top10/mau`, `hdsd/huongdan/guide`, `^guide:`, `list/ds/danhsach`, `^list(page)?:`, `^qr_(edit|again):`, 4 main-menu regex text handlers, 2 multi-image regex text handlers, 3 multi-image callbacks, `config_conv_handler`, `/ws`, `/l`, `conv_handler`, `^pos_set:`, `handle_unexpected_text`)
  - Error handler: `handle_error` (1)
- **`config_conv_handler`**: 2 entry points, 4 states (`8: 1, 9: 1, 10: 1, 11: 2`), 2 fallbacks, `allow_reentry=True`.
- **`conv_handler`**: 4 entry points, 12 states (`14: 2, 15: 2, 0: 1, 1: 1, 2: 9, 12: 7, 3: 5, 13: 2, 4: 1, 5: 1, 6: 1, 91: 2`), 3 fallbacks, `allow_reentry=True`.
- **`qrrefresh_conversation`**: 1 entry point (`['qrrefresh', 'taoqrcode', 'refreshqr']`), 1 state (`91: 2`), 1 fallback, `per_message=False`, `allow_reentry=True`.

---

## 6. Incremental Migration Order
1. **Safety Net (Phase 2)**: Add characterization tests + handler smoke test before any code move.
2. `bot/config.py` + `bot/logging_config.py`
3. `bot/states.py` + `bot/constants.py`
4. `bot/runtime.py` + `bot/utils/` (`kv.py`, `formatting.py`, `shims.py`)
5. `bot/services/settings_service.py`, `bot/services/ocr_client.py`, `bot/services/persistence.py`
6. `bot/ui/messages.py`, `bot/ui/keyboards.py`
7. Handlers (one flow per step):
   - `bot/handlers/errors.py` & `bot/keepalive.py`
   - `bot/handlers/config_flow.py`
   - `bot/handlers/save_core.py` & `bot/handlers/field_picker_flow.py`
   - `bot/handlers/note_flow.py` & `bot/handlers/edit_flow.py`
   - `bot/handlers/scan_flow.py`
   - `bot/handlers/manual_flow.py`
   - `bot/handlers/find_flow.py`
   - `bot/handlers/qr_flow.py`
   - `bot/handlers/commands.py`
   - `bot/handlers/multi_image_flow.py`
8. `bot/bootstrap.py` + slim `initbot.py`
9. Final verification (full pytest suite, smoke test, `compileall`, syntax/import checks, dry boot check, docs update).
