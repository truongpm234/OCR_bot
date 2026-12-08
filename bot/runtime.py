"""Shared runtime singletons for Google Sheets and duplicate detection."""

from bot.services.duplicate_service import DuplicateService
from bot.services.sheet_service import SheetService

sheet_service = SheetService()
duplicate_service = DuplicateService(sheet_service=sheet_service)
