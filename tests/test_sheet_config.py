from unittest.mock import MagicMock, patch
from app.helpers import get_target_worksheet


def test_get_target_worksheet_by_index():
    mock_spreadsheet = MagicMock()
    mock_ws = MagicMock()
    mock_spreadsheet.get_worksheet.return_value = mock_ws

    with patch("app.helpers.GOOGLE_SHEETS_TAB_NAME", ""), \
         patch("app.helpers.GOOGLE_SHEETS_TAB_INDEX", 2):
        result = get_target_worksheet(mock_spreadsheet)
        mock_spreadsheet.get_worksheet.assert_called_once_with(2)
        mock_spreadsheet.worksheet.assert_not_called()
        assert result == mock_ws


def test_get_target_worksheet_by_name():
    mock_spreadsheet = MagicMock()
    mock_ws = MagicMock()
    mock_spreadsheet.worksheet.return_value = mock_ws

    with patch("app.helpers.GOOGLE_SHEETS_TAB_NAME", "DataTab"), \
         patch("app.helpers.GOOGLE_SHEETS_TAB_INDEX", 0):
        result = get_target_worksheet(mock_spreadsheet)
        mock_spreadsheet.worksheet.assert_called_once_with("DataTab")
        mock_spreadsheet.get_worksheet.assert_not_called()
        assert result == mock_ws
