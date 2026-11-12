@echo off
REM ─────────────────────────────────────────────────────────────────
REM  show_running.bat  —  Liệt kê các tiến trình OCR / Bot đang chạy
REM  Chỉ ĐỌC, không dừng hay sửa gì. Chạy bất cứ lúc nào.
REM ─────────────────────────────────────────────────────────────────
setlocal

echo ==================================================================
echo   Cac tien trinh OCR / Bot dang chay
echo ==================================================================
echo.

REM --- Python processes that look like this project -----------------
echo [1] Tien trinh Python cua project (uvicorn / initbot):
echo.
powershell -NoProfile -Command ^
  "$found = $false;" ^
  "Get-CimInstance Win32_Process -Filter \"Name='python.exe' OR Name='pythonw.exe'\" | ForEach-Object {" ^
  "  $cl = $_.CommandLine;" ^
  "  if ($cl -match 'initbot|uvicorn|app.main') {" ^
  "    $found = $true;" ^
  "    $kind = if ($cl -match 'initbot') {'BOT   '} elseif ($cl -match 'uvicorn|app.main') {'API   '} else {'OTHER '};" ^
  "    $start = $_.CreationDate;" ^
  "    Write-Host ('  [{0}] PID {1,-7} {2}' -f $kind, $_.ProcessId, $start);" ^
  "  }" ^
  "};" ^
  "if (-not $found) { Write-Host '  (khong co tien trinh nao)' -ForegroundColor Yellow }"

echo.
echo [2] Cong 8000 (FastAPI) dang duoc dung boi:
echo.
powershell -NoProfile -Command ^
  "$c = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue;" ^
  "if ($c) { $c | ForEach-Object { $p = Get-Process -Id $_.OwningProcess -ErrorAction SilentlyContinue; Write-Host ('  PID {0} - {1}' -f $_.OwningProcess, $p.ProcessName) } }" ^
  "else { Write-Host '  (cong 8000 dang trong - API chua chay)' -ForegroundColor Yellow }"

echo.
echo [3] Cua so terminal dang mo:
echo.
powershell -NoProfile -Command ^
  "$w = Get-Process | Where-Object { $_.MainWindowTitle -ne '' -and $_.ProcessName -match 'cmd|powershell|WindowsTerminal|conhost' };" ^
  "if ($w) { $w | ForEach-Object { Write-Host ('  PID {0,-7} {1}' -f $_.Id, $_.MainWindowTitle) } }" ^
  "else { Write-Host '  (khong co cua so terminal nao)' -ForegroundColor Yellow }"

echo.
echo ==================================================================
echo   Goi y:
echo     run_local.bat    -- khoi dong API + Bot trong 2 cua so moi
echo     scratch\kill_bots.py        -- liet ke bot trung lap
echo     scratch\kill_bots.py --kill -- dung cac bot trung lap
echo ==================================================================
echo.
pause
