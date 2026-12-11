# Запускает Chrome с отдельным профилем для автопилота консоли ИИ.
# Войдите в нужный чат ИИ в этом окне один раз; дальше вход сохранится в профиле.
$profile = Join-Path $env:LOCALAPPDATA "TripForge\autopilot-chrome"
$chrome = @(
  "$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
  "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
  "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $chrome) { Write-Error "Chrome не найден. Укажите путь к chrome.exe вручную."; exit 1 }
New-Item -ItemType Directory -Force -Path $profile | Out-Null
Start-Process $chrome "--remote-debugging-port=9222 --remote-debugging-address=127.0.0.1 --user-data-dir=`"$profile`""
Write-Host "Chrome запущен. В ai_console/console.env укажите AUTOPILOT_CDP_URL=http://127.0.0.1:9222"
