#!/usr/bin/env sh
# Запускает Chrome/Chromium с отдельным профилем для автопилота консоли ИИ.
PROFILE="${HOME}/.tripforge-autopilot-chrome"
for candidate in google-chrome google-chrome-stable chromium chromium-browser \
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"; do
  if command -v "$candidate" >/dev/null 2>&1 || [ -x "$candidate" ]; then CHROME="$candidate"; break; fi
done
[ -z "$CHROME" ] && { echo "Chrome не найден"; exit 1; }
mkdir -p "$PROFILE"
"$CHROME" --remote-debugging-port=9222 --remote-debugging-address=127.0.0.1 --user-data-dir="$PROFILE" >/dev/null 2>&1 &
echo "Chrome запущен. В ai_console/console.env укажите AUTOPILOT_CDP_URL=http://127.0.0.1:9222"
