"""
Bot Telegram điều khiển từ xa cho tool quét link bóng đá / thể thao (get_links.py).
Chạy hoàn toàn bằng thư viện chuẩn Python (không cần cài thêm package).
"""

import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
BOT_CONFIG_FILE = BASE_DIR / "bot_config.json"
SITE_CONFIG_FILE = BASE_DIR / "config.json"
GET_LINKS_SCRIPT = BASE_DIR / "get_links.py"
M3U_FILE = BASE_DIR / "thethao_tonghop.m3u"

SCAN_LOCK = threading.Lock()

SITE_KEY_MAP = {
    "chuoichien": "chuoichien_url",
    "giovang": "giovang_url",
    "xoilac": "xoilac_url",
    "antlive": "antlive_url",
    "hoiquan": "hoiquan_url",
    "btv": "btv_url",
    "tfix": "tfix_url",
}


def load_bot_config() -> dict:
    cfg = {"bot_token": "", "allowed_chat_id": "", "auto_scan_minutes": 0}
    if BOT_CONFIG_FILE.exists():
        try:
            loaded = json.loads(BOT_CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cfg.update(loaded)
        except Exception:
            pass
    return cfg


def save_bot_config(cfg: dict) -> None:
    BOT_CONFIG_FILE.write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def load_site_config() -> dict:
    if SITE_CONFIG_FILE.exists():
        try:
            return json.loads(SITE_CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def save_site_config(cfg: dict) -> None:
    SITE_CONFIG_FILE.write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def tg_request(token: str, method: str, payload: dict | None = None, timeout: int = 35) -> dict:
    url = f"https://api.telegram.org/bot{token}/{method}"
    data = json.dumps(payload or {}).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def tg_send_message(token: str, chat_id: str, text: str) -> None:
    # Telegram giới hạn 4096 ký tự / tin nhắn
    for i in range(0, len(text), 3800):
        chunk = text[i : i + 3800]
        try:
            tg_request(
                token,
                "sendMessage",
                {
                    "chat_id": chat_id,
                    "text": chunk,
                    "disable_web_page_preview": True,
                },
            )
        except Exception as exc:
            print(f"[Telegram sendMessage loi]: {exc}")


def tg_send_file(token: str, chat_id: str, file_path: Path, caption: str = "") -> None:
    if not file_path.exists():
        tg_send_message(token, chat_id, f"Khong tim thay file: {file_path}")
        return
    boundary = uuid.uuid4().hex
    file_bytes = file_path.read_bytes()
    parts: list[bytes] = []

    def add_field(name: str, value: str) -> None:
        parts.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                f"{value}\r\n"
            ).encode("utf-8")
        )

    add_field("chat_id", str(chat_id))
    if caption:
        add_field("caption", caption)

    parts.append(
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="document"; filename="{file_path.name}"\r\n'
            f"Content-Type: text/plain\r\n\r\n"
        ).encode("utf-8")
    )
    parts.append(file_bytes)
    parts.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))

    body = b"".join(parts)
    url = f"https://api.telegram.org/bot{token}/sendDocument"
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            resp.read()
    except Exception as exc:
        tg_send_message(token, chat_id, f"Loi gui file: {exc}")


def git_push_m3u() -> str:
    """Tự động commit & push thethao_tonghop.m3u và thư mục logos/ lên GitHub nếu có repo .git."""
    if not (BASE_DIR / ".git").exists() or not M3U_FILE.exists():
        return ""
    try:
        add_targets = [M3U_FILE.name]
        if (BASE_DIR / "logos").exists():
            add_targets.append("logos")
        # Commit luôn config.json (link nguồn đổi qua /doi hoặc tự cập nhật domain)
        # để không còn thay đổi chưa commit làm kẹt lệnh git pull khi gộp.
        if SITE_CONFIG_FILE.exists():
            add_targets.append(SITE_CONFIG_FILE.name)
        subprocess.run(
            ["git", "add", "-A", "--", *add_targets],
            cwd=str(BASE_DIR),
            capture_output=True,
            text=True,
            timeout=30,
        )
        diff = subprocess.run(
            ["git", "diff", "--cached", "--quiet"],
            cwd=str(BASE_DIR),
            timeout=15,
        )
        if diff.returncode == 0:
            return "\nGitHub: Không có thay đổi mới."
        commit = subprocess.run(
            ["git", "commit", "-m", "Auto update M3U & dual logos from Altare"],
            cwd=str(BASE_DIR),
            capture_output=True,
            text=True,
            timeout=30,
        )
        if commit.returncode != 0:
            return f"\nGitHub: Lỗi commit ({(commit.stderr or commit.stdout).strip()[:120]})"
        push = subprocess.run(
            ["git", "push", "origin", "main"],
            cwd=str(BASE_DIR),
            capture_output=True,
            text=True,
            timeout=60,
        )
        if push.returncode != 0:
            err_msg = (push.stderr or push.stdout).strip()
            if "fetch first" in err_msg or "non-fast-forward" in err_msg:
                # Đồng bộ commit mới trên GitHub nhưng luôn ưu tiên M3U & logos vừa quét trên VPS
                subprocess.run(
                    ["git", "pull", "--no-rebase", "-X", "ours", "--no-edit", "origin", "main"],
                    cwd=str(BASE_DIR),
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                push = subprocess.run(
                    ["git", "push", "origin", "main"],
                    cwd=str(BASE_DIR),
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
            if push.returncode != 0:
                return f"\nGitHub: Lỗi push ({(push.stderr or push.stdout).strip()[:120]})"
        return "\nGitHub: ✅ Đã cập nhật M3U & logo 2 đội mới nhất."
    except Exception as exc:
        return f"\nGitHub: Lỗi ({exc})"


def run_scan(live_only: bool = False) -> tuple[bool, str]:
    if not SCAN_LOCK.acquire(blocking=False):
        return False, "⏳ Đang có một lượt quét chạy, vui lòng đợi xong..."
    try:
        cmd = [sys.executable, str(GET_LINKS_SCRIPT), "--no-prompt", "--no-warp", "--skip-extra"]
        if live_only:
            cmd.append("--live-only")
        proc = subprocess.run(
            cmd,
            cwd=str(BASE_DIR),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            timeout=240,
        )
        out = (proc.stdout or "").strip()
        err = (proc.stderr or "").strip()
        now_str = datetime.now().strftime("%H:%M %d/%m")
        print(f"\n[{now_str}] === KET QUA QUET ===")
        print(out)
        if proc.returncode != 0:
            return False, f"❌ Quét lỗi (code {proc.returncode}):\n{err or out}"

        # Lọc các dòng tóm tắt gọn gàng gửi Telegram
        summary_lines = []
        for line in out.splitlines():
            s = line.strip()
            if s.startswith(("Dang quet", "Dang gop", "Dang bo qua", "->", "So tran", "-", "Tong ket:", "Da dong bo", "Che do:", "Logo 2 doi:")):
                summary_lines.append(line)
        summary = "\n".join(summary_lines) if summary_lines else out[-1500:]
        push_note = git_push_m3u()
        now_str = datetime.now().strftime("%H:%M %d/%m")
        return True, f"✅ Quét xong lúc {now_str}:\n\n{summary}{push_note}"
    except Exception as exc:
        return False, f"❌ Lỗi chạy tool: {exc}"
    finally:
        SCAN_LOCK.release()


def help_text(cfg: dict) -> str:
    mins = int(cfg.get("auto_scan_minutes") or 0)
    auto_str = f"Đang bật mỗi {mins} phút" if mins > 0 else "Đang tắt"
    return (
        "🤖 BOT QUÉT LINK THỂ THAO M3U\n\n"
        "Các lệnh hỗ trợ:\n"
        "• /quet — Quét cả 4 trang & đồng bộ Google Drive\n"
        "• /live — Chỉ quét các trận đang LIVE\n"
        "• /file — Gửi file thethao_tonghop.m3u về Telegram\n"
        "• /doi <web> <link> — Đổi tên miền (vd: /doi xoilac https://xoilac87.co)\n"
        "   (<web>: chuoichien | giovang | xoilac | antlive | hoiquan | btv | tfix)\n"
        "• /auto <phut> — Tự quét định kỳ (vd: /auto 60, tắt: /auto 0)\n"
        "• /status — Xem cấu hình hiện tại\n\n"
        f"⏱ Tự động quét: {auto_str}"
    )


def handle_command(token: str, chat_id: str, text: str, cfg: dict) -> None:
    parts = text.strip().split()
    if not parts:
        return
    cmd = parts[0].lower().split("@")[0]

    if cmd in ("/start", "/help"):
        print(f"[{datetime.now().strftime('%H:%M:%S')}] Nhan lenh: {text}")
        tg_send_message(token, chat_id, help_text(cfg))
    elif cmd in ("/quet", "/scan"):
        print(f"[{datetime.now().strftime('%H:%M:%S')}] Nhan lenh /quet -> dang quet 4 nguon...")
        tg_send_message(token, chat_id, "🔄 Đang quét 4 nguồn VPS + gộp dữ liệu BTV/Antlive từ PC...")
        ok, msg = run_scan(live_only=False)
        tg_send_message(token, chat_id, msg)
    elif cmd == "/live":
        print(f"[{datetime.now().strftime('%H:%M:%S')}] Nhan lenh /live -> dang quet tran LIVE...")
        tg_send_message(token, chat_id, "🔴 Đang quét các trận đang LIVE...")
        ok, msg = run_scan(live_only=True)
        tg_send_message(token, chat_id, msg)
    elif cmd == "/file":
        tg_send_file(token, chat_id, M3U_FILE, caption="Playlist thể thao tổng hợp mới nhất")
    elif cmd == "/doi":
        if len(parts) < 3 or parts[1].lower() not in SITE_KEY_MAP:
            tg_send_message(
                token,
                chat_id,
                "Cú pháp: /doi <chuoichien|giovang|xoilac|antlive> <link_moi>\nVí dụ: /doi chuoichien https://live15.chuoichientv.me",
            )
            return
        site_key = SITE_KEY_MAP[parts[1].lower()]
        new_url = parts[2].strip().rstrip("/")
        if not new_url.startswith(("http://", "https://")):
            new_url = "https://" + new_url
        site_cfg = load_site_config()
        site_cfg[site_key] = new_url
        save_site_config(site_cfg)
        push_note = git_push_m3u()
        tg_send_message(token, chat_id, f"✅ Đã đổi {parts[1].lower()} sang: {new_url}{push_note}")
    elif cmd == "/auto":
        if len(parts) < 2 or not parts[1].isdigit():
            tg_send_message(token, chat_id, "Cú pháp: /auto <số_phút> (vd: /auto 60, hoặc /auto 0 để tắt)")
            return
        mins = int(parts[1])
        cfg["auto_scan_minutes"] = mins
        save_bot_config(cfg)
        msg = f"✅ Đã bật tự động quét mỗi {mins} phút." if mins > 0 else "✅ Đã tắt tự động quét."
        tg_send_message(token, chat_id, msg)
    elif cmd == "/status":
        site_cfg = load_site_config()
        mins = int(cfg.get("auto_scan_minutes") or 0)
        lines = [
            "⚙️ CẤU HÌNH HIỆN TẠI:",
            f"• Chuối Chiên: {site_cfg.get('chuoichien_url', '')}",
            f"• Giờ Vàng: {site_cfg.get('giovang_url', '')}",
            f"• Xôi Lạc: {site_cfg.get('xoilac_url', '')}",
            f"• Antlive: {site_cfg.get('antlive_url', '')}",
            f"• Hội Quán: {site_cfg.get('hoiquan_url', '')}",
            f"• BTV: {site_cfg.get('btv_url', 'https://bonghub.vip')}",
            f"• TFIX: {site_cfg.get('tfix_url', 'https://tflix.su')}",
            f"• Chế độ link: {site_cfg.get('quality', 'fhd')}",
            f"• Tự động quét: {f'Mỗi {mins} phút' if mins > 0 else 'Tắt'}",
        ]
        tg_send_message(token, chat_id, "\n".join(lines))
    else:
        tg_send_message(token, chat_id, "Lệnh không hợp lệ. Nhắn /help để xem hướng dẫn.")


def auto_scheduler(token: str, cfg: dict) -> None:
    last_run = time.time()
    while True:
        time.sleep(15)
        mins = int(cfg.get("auto_scan_minutes") or 0)
        chat_id = str(cfg.get("allowed_chat_id") or "")
        if mins <= 0 or not chat_id:
            last_run = time.time()
            continue
        if time.time() - last_run >= mins * 60:
            last_run = time.time()
            ok, msg = run_scan(live_only=False)
            tg_send_message(token, chat_id, f"⏰ [Quét tự động]\n{msg}")


def main() -> None:
    cfg = load_bot_config()
    if not cfg.get("bot_token"):
        print("=== CAI DAT BOT TELEGRAM ===")
        print("1. Mo Telegram, tim @BotFather -> nhan /newbot de lay BOT_TOKEN.")
        token = input("2. Dan BOT_TOKEN vao day va nhan Enter: ").strip()
        if not token:
            print("Chua nhap BOT_TOKEN. Thoat.")
            return
        cfg["bot_token"] = token
        save_bot_config(cfg)

    token = cfg["bot_token"]
    print("Bot Telegram dang chay... Nhan /start hoac /quet tren Telegram de su dung.")
    if not cfg.get("allowed_chat_id"):
        print("[Luu y] Chua co allowed_chat_id: nguoi dau tien nhan cho bot se duoc gan quyen dieu khien.")

    threading.Thread(target=auto_scheduler, args=(token, cfg), daemon=True).start()

    offset = 0
    while True:
        try:
            data = tg_request(
                token, "getUpdates", {"offset": offset, "timeout": 25}, timeout=35
            )
            for upd in data.get("result") or []:
                offset = max(offset, upd["update_id"] + 1)
                msg = upd.get("message") or {}
                text = (msg.get("text") or "").strip()
                chat_id = str((msg.get("chat") or {}).get("id") or "")
                if not text or not chat_id:
                    continue

                if not cfg.get("allowed_chat_id"):
                    cfg["allowed_chat_id"] = chat_id
                    save_bot_config(cfg)
                    print(f"Da khoa quyen dieu khien cho Chat ID: {chat_id}")
                elif str(cfg["allowed_chat_id"]) != chat_id:
                    continue

                threading.Thread(
                    target=handle_command,
                    args=(token, chat_id, text, cfg),
                    daemon=True,
                ).start()
        except urllib.error.HTTPError as exc:
            print(f"[Telegram HTTP loi]: {exc}")
            time.sleep(5)
        except Exception as exc:
            print(f"[Telegram ket noi loi]: {exc}")
            time.sleep(5)


if __name__ == "__main__":
    main()
