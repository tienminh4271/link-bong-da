#!/usr/bin/env bash
set -euo pipefail

APP_DIR="${1:-$HOME/link-bong-da}"
mkdir -p "$APP_DIR"
cd "$APP_DIR"

echo "==> [1/4] Cai dat goi he thong (Python 3, venv, tmux, curl)..."
if command -v apt-get >/dev/null 2>&1; then
  SUDO=""
  if [ "$(id -u)" -ne 0 ] && command -v sudo >/dev/null 2>&1; then
    SUDO="sudo"
  fi
  $SUDO apt-get update -y
  $SUDO apt-get install -y python3 python3-pip python3-venv tmux curl ca-certificates
fi

echo "==> [2/4] Tao virtualenv va cai dependencies Python..."
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
if [ -f requirements.txt ]; then
  pip install -r requirements.txt
else
  pip install requests pysocks playwright
fi

echo "==> [3/4] Cai Chromium + thu vien he thong cho Playwright..."
python -m playwright install --with-deps chromium

echo "==> [4/4] Hoan tat cai dat!"
echo ""
echo "Thu muc app: $APP_DIR"
echo "Test quet link ngay:"
echo "  cd $APP_DIR && source .venv/bin/activate && python get_links.py --quality fhd --no-prompt --no-warp"
echo ""
echo "Chay Telegram bot 24/7 trong tmux:"
echo "  tmux new-session -d -s bongda 'cd $APP_DIR && source .venv/bin/activate && python telegram_bot.py'"
echo "  tmux attach -t bongda   # xem log (Ctrl+B roi D de thoat ma khong tat bot)"
