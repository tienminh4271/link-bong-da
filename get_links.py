"""
Tool tổng hợp tự động lấy link phát (.m3u8 / .flv), tên đội bóng, logo đội bóng
từ nhiều nguồn (Chuối Chiên TV, Giờ Vàng TV, Xôi Lạc 86), hỗ trợ bóng đá + các môn
thể thao khác (Bóng Chuyền, Bóng Rổ, Cầu Lông, Tennis, Esports...), gộp chung
theo giải đấu và xuất ra file .m3u chuẩn cho Televizo.
"""

import argparse
import contextlib
import hashlib
import io
import json
import re
import shutil
import subprocess
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
CONFIG_FILE = BASE_DIR / "config.json"
LOGOS_DIR = BASE_DIR / "logos"
LOGOS_RAW_BASE = "https://raw.githubusercontent.com/tienminh4271/link-bong-da/main/logos"

DEFAULT_CONFIG = {
    "chuoichien_url": "https://live14.chuoichientv.me",
    "giovang_url": "https://giovang.hair",
    "xoilac_url": "https://xoilac-tructiepbongda.ca",
    "antlive_url": "https://antlive206.com",
    "hoiquan_url": "https://hoiquantv.tech",
    "quality": "fhd",
    "drive_out": r"K:\My Drive\LinkBongDa\thethao_tonghop.m3u",
    "warp_auto": True,
    "proxy": "",
}

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

FINISHED_STATUSES = {"ft", "aet", "pen", "canc", "pst", "abd", "awd", "wo"}
NOT_STARTED_STATUSES = {"ns", "tbd", ""}

GROUP_LIVE = "🔴 Trực Tiếp"
GROUP_FOOTBALL_OTHER = "Bóng Đá Khác"
GROUP_OTHER_SPORT = "Thể Thao Khác"
GROUP_BASKETBALL = "🏀 Bóng Rổ"
GROUP_NFL = "🏈 NFL"
GROUP_RACING = "🏎️ Đua Xe"

# Thứ tự nhóm trong file M3U (đúng thứ tự này, không có nhóm nào khác)
GROUP_ORDER = [
    GROUP_LIVE,
    "Ngoại Hạng Anh",
    "Serie A",
    "La Liga",
    "Đức",
    "Champions League",
    "Europa League",
    "AFC Champions League",
    "🏐 Bóng Chuyền",
    "V-League",
    "J League (Nhật)",
    "Saudi Pro League",
    GROUP_FOOTBALL_OTHER,
    "🏓 Bóng Bàn",
    "🎾 Tennis",
    "🎮 Esport",
    GROUP_NFL,
    GROUP_RACING,
    GROUP_OTHER_SPORT,
    "🏀 Bóng Rổ",
]
GROUP_RANK = {name: idx for idx, name in enumerate(GROUP_ORDER)}


def normalize_site_url(raw: str, default: str) -> str:
    url = (raw or "").strip().rstrip("/")
    if not url:
        return default
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    return url


def strip_accents(text: str) -> str:
    text = text.replace("đ", "d").replace("Đ", "D")
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(c for c in nfkd if not unicodedata.combining(c))


def plain(text: str) -> str:
    """Chữ thường, bỏ dấu, ký tự lạ -> khoảng trắng."""
    t = strip_accents(text or "").lower()
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


FOOTBALL_SPORTS = {"", "football", "soccer", "bongda", "bong da", "futsal"}

WOMEN_RE = re.compile(
    r"\b(women s|womens|women|woman|ladies|feminine|feminin|femenina|femenino|"
    r"femminile|frauen|damen|nu|w)\b"
)
EXCLUDE_RE = re.compile(
    r"\bu ?(1[0-9]|2[0-3])\b|\byouth\b|\bfutsal\b|\bbeach\b|\bfriendl(y|ies)\b|"
    r"\bgiao huu\b|\breserves?\b"
)


NFL_SPORT_RE = re.compile(
    r"\b(?:nfl|american football|bong bau duc(?: my)?|bau duc(?: my)?|gridiron|ncaaf|college football|super bowl)\b"
)
NFL_LEAGUE_RE = re.compile(
    r"\b(?:nfl|national football league|american football|bong bau duc(?: my)?|bau duc(?: my)?|"
    r"super bowl|ncaaf|college football|cfl|xfl|ufl|preseason nfl)\b"
)
RACING_SPORT_RE = re.compile(
    r"\b(?:dua xe|duaxe|racing|motorsports?|motor sports?|formula(?: [123e]| one)?|"
    r"f[123]|motogp|moto gp|moto[23]|nascar|indycar|indy car|rally|wrc|wec|dtm|wsbk|superbike|karting?)\b"
)
RACING_LEAGUE_RE = re.compile(
    r"\b(?:dua xe|motorsports?|motor sports?|formula(?: [123e]| one)?|f[123]|"
    r"motogp|moto gp|moto[23]|motoe|nascar|indycar|indy ?500|wrc|rally|dakar|"
    r"wec|le mans|24 hours|wsbk|superbike|sbk|gt3|gt world|dtm|supercars|"
    r"world endurance|touring car|wtcr|tcr|btcc|super formula|formula drift|drift)\b"
)


def sport_category(sport: str) -> str:
    s = plain(sport)
    if NFL_SPORT_RE.search(s):
        return "nfl"
    if RACING_SPORT_RE.search(s):
        return "racing"
    if s in FOOTBALL_SPORTS:
        return "football"
    if "volley" in s or "bong chuyen" in s or s == "bongchuyen":
        return "volleyball"
    if "table tennis" in s or "bong ban" in s or s == "bongban" or "ping pong" in s:
        return "table_tennis"
    if "tennis" in s or s in {"quan vot", "quanvot"}:
        return "tennis"
    if "basketball" in s or "bong ro" in s or s in {"bongro", "nba", "wnba"}:
        return "basketball"
    if "esport" in s or "e sport" in s or s in {
        "lol", "csgo", "cs2", "dota2", "dota 2", "valorant", "pubg", "egame", "egames",
        "lien minh", "lien quan", "aov", "mobile legends", "free fire",
    }:
        return "esport"
    return "other"


def sport_icon(sport: str) -> str:
    cat = sport_category(sport)
    if cat == "nfl":
        return "🏈"
    if cat == "racing":
        return "🏎️"
    if cat == "football":
        return "⚽"
    if cat == "volleyball":
        return "🏐"
    if cat == "table_tennis":
        return "🏓"
    if cat == "tennis":
        return "🎾"
    if cat == "esport":
        return "🎮"
    s = plain(sport)
    if "basket" in s or "bong ro" in s or s == "bongro":
        return "🏀"
    if "badminton" in s or "cau long" in s or s == "caulong":
        return "🏸"
    if "baseball" in s or "bong chay" in s:
        return "⚾"
    if "hockey" in s:
        return "🏒"
    if "rugby" in s:
        return "🏉"
    if "cricket" in s:
        return "🏏"
    if "formula" in s or "f1" in s or "dua xe" in s:
        return "🏎️"
    if "vo thuat" in s or "vothuat" in s or "box" in s or "mma" in s or "ufc" in s:
        return "🥊"
    return "🏆"


def _is_epl(k: str, women: bool) -> bool:
    if re.fullmatch(
        r"(?:(?:english|england|eng) )?(?:barclays )?premier league|(?:english|england|eng) (?:pr|epl)|epl|"
        r"(?:giai )?ngoai hang anh|vdqg anh|fa wsl|wsl|"
        r"(?:(?:english|england|eng) )?(?:(?:emirates |adobe |the )?fa cup|(?:carabao |efl |league )cup)"
        r"(?: (?:round \d+|quarter ?finals?|semi ?finals?|final|replay|qualif\w*))?|"
        r"cup fa(?: anh)?|cup quoc gia anh|cup lien doan(?: anh)?",
        k,
    ):
        return True
    return women and bool(re.fullmatch(r"(?:(?:english|england|barclays) )?super league", k))


def _is_serie_a(k: str, women: bool) -> bool:
    return bool(re.fullmatch(
        r"(?:(?:italian|italy|ita) )?seri[ea] a(?: tim| enilive)?|(?:giai )?vdqg (?:y|italia|italy)", k
    ))


def _is_la_liga(k: str, women: bool) -> bool:
    if re.fullmatch(
        r"(?:(?:spanish|spain) )?(?:la liga|laliga)(?: ea sports)?|vdqg tay ban nha|"
        r"(?:spanish |spain )?primera division",
        k,
    ):
        return True
    return bool(re.fullmatch(r"(?:spanish |spain )?(?:liga f|primera iberdrola|liga iberdrola)", k))


def _is_germany(k: str, women: bool) -> bool:
    return bool(re.fullmatch(
        r"(?:(?:german|germany|duc) )?(?:bundesliga(?: [123])?|[12] bundesliga)|"
        r"(?:german |germany )?3 liga|(?:german |germany )?dfb pokal|german cup|"
        r"(?:vdqg|hang nhat|hang 2|hang 3|cup quoc gia) duc",
        k,
    ))


def _is_champions_league(k: str, women: bool) -> bool:
    # Nam & nữ chung 1 nhóm (UEFA Women's Champions League -> bỏ chữ "women" rồi khớp như nam).
    # Không khớp AFC/CAF Champions League vì có tiền tố khác.
    return bool(re.fullmatch(
        r"(?:(?:uefa|cup) )?(?:champions league|ucl)"
        r"(?: (?:league phase|group stage|qualif\w*|play ?offs?|knockout phase|final))?|"
        r"(?:cup )?c1(?: chau au)?|cup c1 chau au",
        k,
    ))


def _is_europa_league(k: str, women: bool) -> bool:
    return bool(re.fullmatch(
        r"(?:uefa )?europa (?:league|cup)"
        r"(?: (?:league phase|group stage|qualif\w*|play ?offs?|knockout phase|final))?|"
        r"(?:uefa )?uel|(?:cup )?c2(?: chau au)?|cup c2 chau au",
        k,
    ))


def _is_afc_cl(k: str, women: bool) -> bool:
    # AFC Champions League Elite / Two / (nữ) -> gộp 1 nhóm; bỏ U23/U20/futsal...
    if EXCLUDE_RE.search(k):
        return False
    return bool(re.search(r"\bafc champions league\b|\bcup c[12] chau a\b", k))


def _is_vleague(k: str, women: bool) -> bool:
    if EXCLUDE_RE.search(k) or re.search(r"\b(third|hang ba|hang 3)\b", k):
        return False
    if re.search(r"\bv ?league\b|\bvdqg viet ?nam\b|\bhang nhat viet ?nam\b", k):
        return True
    if re.search(r"\b(vietnam|viet nam)\b", k) and not re.search(r"\bcup\b", k):
        return bool(re.search(r"\b(national|first class|champion|league|vdqg|hang nhat)\b", k))
    return False


def _is_jleague(k: str, women: bool) -> bool:
    if EXCLUDE_RE.search(k):
        return False
    return bool(re.search(
        r"\bj[123]? league\b|\bj[123]\b|\bvdqg nhat( ban)?\b|\bhang nhat nhat ban\b", k
    ))


def _is_championship(k: str, women: bool) -> bool:
    return bool(re.fullmatch(
        r"(?:(?:english|england|eng|efl|sky bet|barclays) )*(?:football league )?(?:championship|lch)|"
        r"(?:giai )?hang nhat anh",
        k,
    ))


def _is_saudi(k: str, women: bool) -> bool:
    if EXCLUDE_RE.search(k) or re.search(r"\b(cup|division|first|second|king|super)\b", k):
        return False
    if re.search(r"\bsaudi\b", k) and "league" in k:
        return True
    return bool(re.search(r"\bvdqg a rap\b", k))


FOOTBALL_RULES = [
    ("Ngoại Hạng Anh", _is_epl),
    ("Ngoại Hạng Anh", _is_championship),
    ("Serie A", _is_serie_a),
    ("La Liga", _is_la_liga),
    ("Đức", _is_germany),
    ("Champions League", _is_champions_league),
    ("Europa League", _is_europa_league),
    ("AFC Champions League", _is_afc_cl),
    ("V-League", _is_vleague),
    ("J League (Nhật)", _is_jleague),
    ("Saudi Pro League", _is_saudi),
]


def classify_football(raw_league: str) -> str:
    k = plain(raw_league)
    if not k or k.isdigit():
        return GROUP_FOOTBALL_OTHER
    # Gộp giải nam & nữ vào chung 1 nhóm: bỏ các từ chỉ "nữ" rồi mới so khớp
    women = bool(WOMEN_RE.search(k))
    k = re.sub(r"\s+", " ", WOMEN_RE.sub(" ", k)).strip()
    if not k:
        return GROUP_FOOTBALL_OTHER
    for group, rule in FOOTBALL_RULES:
        if rule(k, women):
            return group
    return GROUP_FOOTBALL_OTHER


def normalize_league_name(sport: str, raw_league: str) -> str:
    """Trả về TÊN NHÓM cuối cùng (một trong GROUP_ORDER, trừ nhóm Trực Tiếp)."""
    cat = sport_category(sport)
    lg = plain(raw_league)
    if cat == "nfl" or (lg and NFL_LEAGUE_RE.search(lg)):
        return GROUP_NFL
    if cat == "racing" or (lg and RACING_LEAGUE_RE.search(lg)):
        return GROUP_RACING
    if cat == "football":
        return classify_football(raw_league)
    if cat == "volleyball":
        return "🏐 Bóng Chuyền"
    if cat == "table_tennis":
        return "🏓 Bóng Bàn"
    if cat == "tennis":
        return "🎾 Tennis"
    if cat == "basketball":
        return "🏀 Bóng Rổ"
    if cat == "esport":
        return "🎮 Esport"
    return GROUP_OTHER_SPORT


def sanitize_attr(value: str) -> str:
    return (value or "").replace('"', "'").replace("\n", " ").replace("\r", " ").strip()


def to_playwright_proxy(proxy_url: str) -> dict | None:
    p = (proxy_url or "").strip()
    if not p:
        return None
    if p.startswith("socks5h://"):
        p = "socks5://" + p[len("socks5h://"):]
    return {"server": p}


@contextlib.contextmanager
def warp_proxy_session(enabled: bool, manual_proxy: str):
    """
    Nếu người dùng không bật 1.1.1.1 và không nhập proxy tay:
    tự bật warp-cli ở chế độ SOCKS5 proxy (127.0.0.1:40000) chỉ cho các trang bị chặn,
    xong việc tự ngắt và trả lại mode Warp ban đầu (không làm chậm mạng nhà).
    """
    if manual_proxy:
        yield manual_proxy
        return
    if not enabled:
        yield ""
        return

    warp_bin = shutil.which("warp-cli") or r"C:\Program Files\Cloudflare\Cloudflare WARP\warp-cli.exe"
    if not Path(warp_bin).exists():
        yield ""
        return

    def run_warp(*args: str) -> str:
        res = subprocess.run([warp_bin, *args], capture_output=True, text=True, timeout=10)
        return (res.stdout or "") + (res.stderr or "")

    try:
        status_out = run_warp("status")
    except Exception:
        yield ""
        return

    if "Connected" in status_out:
        # Người dùng đã bật sẵn 1.1.1.1 rồi -> không đụng vào
        yield ""
        return

    print("Dang bat WARP Proxy cuc bo (127.0.0.1:40000) cho XoiLac & Antlive ...")
    activated = False
    try:
        run_warp("mode", "proxy")
        run_warp("connect")
        for _ in range(16):
            time.sleep(0.5)
            if "Connected" in run_warp("status"):
                activated = True
                break
        if activated:
            print("  -> WARP Proxy san sang (mang nha van chay truc tiep).")
            yield "socks5h://127.0.0.1:40000"
        else:
            print("  -> [Canh bao] WARP Proxy chua ket noi kip, thu quet truc tiep.")
            yield ""
    finally:
        if activated:
            try:
                run_warp("disconnect")
                run_warp("mode", "warp")
                print("Da tat WARP Proxy.")
            except Exception:
                pass


def http_get(
    url: str,
    headers: dict | None = None,
    timeout: int = 15,
    proxy_url: str = "",
) -> str:
    h = {"User-Agent": USER_AGENT}
    if headers:
        h.update(headers)
    last_exc: Exception | None = None
    for attempt in range(3):
        try:
            if proxy_url:
                import requests  # type: ignore

                resp = requests.get(
                    url,
                    headers=h,
                    proxies={"http": proxy_url, "https": proxy_url},
                    timeout=timeout,
                )
                resp.raise_for_status()
                resp.encoding = resp.encoding or "utf-8"
                return resp.text
            req = urllib.request.Request(url, headers=h)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", "ignore")
        except Exception as exc:  # thử lại khi rớt mạng / bị reset tạm thời
            last_exc = exc
            time.sleep(0.8 * (attempt + 1))
    raise last_exc  # type: ignore[misc]


def http_get_json(url: str, headers: dict | None = None, timeout: int = 15) -> dict:
    h = {"Accept": "application/json"}
    if headers:
        h.update(headers)
    return json.loads(http_get(url, headers=h, timeout=timeout))


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_FILE.exists():
        try:
            loaded = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                # Tương thích ngược với config cũ dùng site_url
                if "site_url" in loaded and "chuoichien_url" not in loaded:
                    loaded["chuoichien_url"] = loaded["site_url"]
                cfg.update(loaded)
        except Exception:
            pass
    return cfg


def save_config(cfg: dict) -> None:
    CONFIG_FILE.write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def format_vn_time_iso(iso_str: str) -> tuple[str, int]:
    if not iso_str:
        return "", 0
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        vn_dt = dt.astimezone(timezone(timedelta(hours=7)))
        return vn_dt.strftime("%H:%M %d/%m"), int(dt.timestamp())
    except ValueError:
        return "", 0


def format_vn_time_ts(ts: int) -> str:
    if not ts:
        return ""
    try:
        dt = datetime.fromtimestamp(int(ts), tz=timezone(timedelta(hours=7)))
        return dt.strftime("%H:%M %d/%m")
    except Exception:
        return ""


def parse_vn_time_to_ts(time_str: str) -> int:
    """Chuyển chuỗi 'HH:MM dd/mm' (giờ VN) sang Unix timestamp để sắp xếp đúng thứ tự."""
    if not time_str:
        return 0
    m = re.search(r"(\d{1,2}):(\d{2})\s+(\d{1,2})/(\d{1,2})", time_str)
    if not m:
        return 0
    try:
        hour, minute, day, month = map(int, m.groups())
        vn_tz = timezone(timedelta(hours=7))
        now_vn = datetime.now(vn_tz)
        year = now_vn.year
        # Xử lý chuyển năm (ví dụ tháng 12 quét lịch tháng 1)
        if month < now_vn.month - 6:
            year += 1
        elif month > now_vn.month + 6:
            year -= 1
        dt = datetime(year, month, day, hour, minute, tzinfo=vn_tz)
        return int(dt.timestamp())
    except Exception:
        return 0


def select_streams(
    streams: list[tuple[str, str, str]], quality_mode: str
) -> list[tuple[str, str, str]]:
    """
    streams: list of (blv_name, label, url)
    - quality_mode == "all": giữ toàn bộ link hợp lệ (khử trùng lặp url)
    - quality_mode == "fhd": theo từng BLV, ưu tiên FHD/1080/HD (.m3u8 trước .flv),
      nếu không có FHD thì chọn 1 link tốt nhất.
    """
    if quality_mode == "all":
        seen = set()
        out = []
        for blv, label, url in streams:
            if url and url not in seen:
                seen.add(url)
                out.append((blv, label, url))
        return out

    by_blv: dict[str, list[tuple[str, str]]] = {}
    for blv, label, url in streams:
        if not url:
            continue
        by_blv.setdefault(blv, []).append((label, url))

    seen = set()
    out = []
    for blv, items in by_blv.items():
        def score(item: tuple[str, str]) -> tuple[int, int]:
            lbl, u = item[0].lower(), item[1].lower()
            q_score = 0
            if "fhd" in lbl or "1080" in lbl or "full" in lbl:
                q_score = 4
            elif lbl == "hd1" or "hd" in lbl:
                q_score = 3
            elif lbl == "hd2":
                q_score = 2
            elif "sd" in lbl:
                q_score = 1
            fmt_score = 1 if ".m3u8" in u else 0
            return (q_score, fmt_score)

        best_label, best_url = max(items, key=score)
        if best_url not in seen:
            seen.add(best_url)
            out.append((blv, best_label, best_url))
    return out


# ---------------------------------------------------------------------------
# Nguồn 1: Chuối Chiên TV
# ---------------------------------------------------------------------------
def fetch_chuoichien(site_url: str, quality_mode: str, live_only: bool) -> list[dict]:
    api_v2 = "https://api-v2.chuoichientv.net/v2"
    referer = "https://fhd-01.cctvsignal.xyz/"

    try:
        html = http_get(site_url, timeout=12)
        m_api = re.search(r'baseUrlV2:"([^"]+)"', html)
        if m_api:
            api_v2 = m_api.group(1).rstrip("/")
        m_ref = re.search(r'liveStreamUrl:"([^"]+)"', html)
        if m_ref:
            referer = m_ref.group(1).rstrip("/") + "/"
    except Exception:
        pass

    matches: list[dict] = []
    page = 1
    while True:
        payload = http_get_json(
            f"{api_v2}/matches?page={page}&limit=100",
            headers={"Origin": site_url, "Referer": f"{site_url}/"},
        )
        batch = payload.get("matches") or []
        matches.extend(batch)
        total_pages = int((payload.get("pagination") or {}).get("totalPages") or 1)
        if page >= total_pages or not batch:
            break
        page += 1

    results: list[dict] = []
    for m in matches:
        status = (m.get("status") or "").strip().lower()
        if status in FINISHED_STATUSES:
            continue
        live = status not in NOT_STARTED_STATUSES
        if live_only and not live:
            continue

        raw_streams: list[tuple[str, str, str]] = []
        for field in ("blvs", "blvs_bonglau", "blvs_nguoitho"):
            for blv in m.get(field) or []:
                bname = (blv.get("name") or blv.get("username") or "BLV").strip()
                for s in blv.get("streams") or []:
                    u = (s.get("url") or s.get("streamUrl") or "").strip()
                    lbl = (s.get("label") or "Stream").strip()
                    if u and (".m3u8" in u.lower() or ".flv" in u.lower()):
                        raw_streams.append((bname, lbl, u))

        picked = select_streams(raw_streams, quality_mode)
        if not picked:
            continue

        teams = m.get("teams") or {}
        home = teams.get("home") or {}
        away = teams.get("away") or {}
        league = m.get("league") or {}
        vn_time, ts = format_vn_time_iso(m.get("matchTime") or "")

        results.append(
            {
                "source": "ChuoiChien",
                "id": str(m.get("externalId") or m.get("_id") or ""),
                "sport": m.get("sport") or "football",
                "league": normalize_league_name(
                    m.get("sport") or "football", league.get("name") or ""
                ),
                "home": (home.get("name") or "Home").strip(),
                "away": (away.get("name") or "Away").strip(),
                "home_logo": (home.get("logo") or "").strip(),
                "away_logo": (away.get("logo") or "").strip(),
                "logo": (home.get("logo") or away.get("logo") or league.get("logo") or "").strip(),
                "live": live,
                "time_str": vn_time,
                "ts": ts,
                "referer": referer,
                "streams": picked,
            }
        )
    return results


# ---------------------------------------------------------------------------
# Nguồn 2: Giờ Vàng TV (nhiều môn thể thao: bóng đá, bóng chuyền, bóng rổ...)
# ---------------------------------------------------------------------------
def fetch_giovang(site_url: str, quality_mode: str, live_only: bool) -> list[dict]:
    api_host = "live-api.keonhacaitp.one"
    try:
        html = http_get(site_url, timeout=12)
        m_cfg = re.search(r'"allJsonHost"\s*:\s*"([^"]+)"', html)
        if m_cfg:
            api_host = m_cfg.group(1).strip()
    except Exception:
        pass

    hdrs = {"Origin": site_url, "Referer": f"{site_url}/"}
    all_json = http_get_json(f"https://{api_host}/storage/livestream/all.json", headers=hdrs)
    items = all_json.get("response") or []

    # all.json KHÔNG chứa các trận đang live -> phải đọc thêm live.json rồi gộp vào
    live_ids: set[str] = set()
    try:
        live_json = http_get_json(f"https://{api_host}/storage/livestream/live.json", headers=hdrs)
        live_items = live_json.get("response") or []
    except Exception:
        live_items = []
    known_ids = {str(i.get("id") or i.get("fi")) for i in items}
    for li in live_items:
        lid = str(li.get("id") or li.get("fi"))
        live_ids.add(lid)
        if lid not in known_ids:
            items.append(li)
            known_ids.add(lid)

    # Lọc các trận có khả năng có stream (đang live hoặc đã gắn BLV)
    candidates = []
    for item in items:
        is_live = bool(item.get("is_live")) or str(item.get("status_code") or "").upper() in {
            "LIVE", "1H", "2H", "HT", "ET", "PEN"
        }
        status_code = str(item.get("status_code") or "").upper()
        if status_code in {"FT", "AET", "PEN", "CANC", "PST"} and not is_live:
            continue
        if live_only and not is_live:
            continue
        if not is_live and not (item.get("blv") or []):
            continue
        candidates.append((item, is_live))

    def fetch_detail(cand: tuple[dict, bool]) -> dict | None:
        item, is_live = cand
        mid = item.get("id") or item.get("fi")
        if not mid:
            return None
        try:
            detail = http_get_json(
                f"https://{api_host}/api/fixtures/{mid}", headers=hdrs, timeout=12
            )
            data = detail.get("response") or {}
        except Exception:
            return None

        raw_streams: list[tuple[str, str, str]] = []
        for blv in data.get("blv") or []:
            bname = (blv.get("blv_name") or blv.get("blv_key") or "BLV").strip()
            for lbl, key in (
                ("FHD", "pc_stream_url"),
                ("HD", "link_stream_hd"),
                ("SD", "link_stream_sd"),
                ("Mobile", "mobile_stream_url"),
            ):
                u = (blv.get(key) or "").strip()
                if u and (".m3u8" in u.lower() or ".flv" in u.lower()):
                    raw_streams.append((bname, lbl, u))

        picked = select_streams(raw_streams, quality_mode)
        if not picked:
            return None

        teams = data.get("teams") or item.get("teams") or {}
        home = teams.get("home") or {}
        away = teams.get("away") or {}
        league = data.get("league") or item.get("league") or {}
        sport = data.get("type") or item.get("type") or "football"
        ts = int(data.get("time_start") or item.get("time_start") or 0)

        return {
            "source": "GioVang",
            "id": str(mid),
            "sport": sport,
            "league": normalize_league_name(sport, league.get("title") or ""),
            "home": (home.get("name") or "Home").strip(),
            "away": (away.get("name") or "Away").strip(),
            "home_logo": (home.get("logo") or "").strip(),
            "away_logo": (away.get("logo") or "").strip(),
            "logo": (home.get("logo") or away.get("logo") or league.get("icon") or "").strip(),
            "live": is_live,
            "time_str": format_vn_time_ts(ts),
            "ts": ts,
            "referer": f"{site_url}/",
            "streams": picked,
        }

    results: list[dict] = []
    with ThreadPoolExecutor(max_workers=12) as pool:
        futs = [pool.submit(fetch_detail, c) for c in candidates]
        for fut in as_completed(futs):
            res = fut.result()
            if res:
                results.append(res)
    return results


# ---------------------------------------------------------------------------
# Nguồn 3: Xôi Lạc 86 (bóng đá + bóng chuyền + cầu lông + bóng rổ + tennis...)
# ---------------------------------------------------------------------------
def resolve_xoilac_players(
    player_urls: list[str], referer: str, proxy_url: str = ""
) -> dict[str, str]:
    """
    Trang player của Xôi Lạc (domainkqt.cc) hay bị Cloudflare chặn khi gọi bằng urllib.
    Thử HTTP thường trước; cái nào thiếu thì mở bằng Edge headless (Playwright) để vượt Cloudflare,
    sau khi có cookie thì các link còn lại gọi rất nhanh qua context.request.
    """
    grab_re = re.compile(r'var\s+urlStream\s*=\s*"([^"]+)"')
    out: dict[str, str] = {}

    def plain_one(u: str) -> tuple[str, str]:
        try:
            h = http_get(u, headers={"Referer": referer}, timeout=10, proxy_url=proxy_url)
            m = grab_re.search(h)
            return u, (m.group(1).strip() if m else "")
        except Exception:
            return u, ""

    with ThreadPoolExecutor(max_workers=20) as pool:
        for u, s in pool.map(plain_one, player_urls):
            if s:
                out[u] = s

    missing = [u for u in player_urls if u not in out]
    if not missing:
        return out

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("  -> [Xoilac] Player bi Cloudflare chan, can playwright (pip install playwright).")
        return out

    edge_ua = USER_AGENT + " Edg/131.0.0.0"
    pw_proxy = to_playwright_proxy(proxy_url)
    with sync_playwright() as pw:
        launch_kw: dict = {
            "headless": True,
            "args": ["--disable-blink-features=AutomationControlled", "--no-sandbox"],
        }
        if sys.platform == "win32":
            launch_kw["channel"] = "msedge"
        if pw_proxy:
            launch_kw["proxy"] = pw_proxy
        browser = pw.chromium.launch(**launch_kw)
        ctx = browser.new_context(user_agent=edge_ua)
        page = ctx.new_page()
        try:
            for u in missing:
                s = ""
                try:  # có cookie Cloudflare rồi thì cách này rất nhanh
                    resp = ctx.request.get(u, headers={"Referer": referer}, timeout=15000)
                    if resp.ok:
                        m = grab_re.search(resp.text())
                        s = m.group(1).strip() if m else ""
                except Exception:
                    pass
                if not s:  # chưa có cookie / bị challenge -> mở như trình duyệt thật
                    try:
                        page.goto(u, wait_until="domcontentloaded", timeout=30000, referer=referer)
                        page.wait_for_timeout(2000)
                        m = grab_re.search(page.content())
                        s = m.group(1).strip() if m else ""
                    except Exception:
                        pass
                if s:
                    out[u] = s
        finally:
            browser.close()
    return out


def resolve_final_origin(url: str, proxy_url: str = "") -> str:
    """Domain Xôi Lạc hay redirect sang domain thật; player chỉ chấp nhận Referer của domain thật."""
    try:
        if proxy_url:
            import requests  # type: ignore

            resp = requests.get(
                url,
                headers={"User-Agent": USER_AGENT},
                proxies={"http": proxy_url, "https": proxy_url},
                timeout=15,
            )
            parts = urllib.parse.urlsplit(resp.url)
        else:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=15) as resp:
                parts = urllib.parse.urlsplit(resp.geturl())
        if parts.scheme and parts.netloc:
            return f"{parts.scheme}://{parts.netloc}"
    except Exception:
        pass
    return url.rstrip("/")


def fetch_xoilac(
    site_url: str, quality_mode: str, live_only: bool, proxy_url: str = ""
) -> list[dict]:
    site_url = resolve_final_origin(site_url, proxy_url=proxy_url)
    html = http_get(site_url, timeout=15, proxy_url=proxy_url)
    grid_pos = html.find('id="grid-matches"')
    if grid_pos == -1:
        return []
    grid_html = html[grid_pos:]

    # Tách từng thẻ trận đấu theo <div class="main-grid-match ...
    blocks = re.split(r'(?=<div\s+class="main-grid-match\b)', grid_html)
    candidates = []

    for blk in blocks:
        if 'class="main-grid-match' not in blk:
            continue
        m_fid = re.search(r'data-fid="([^"]+)"', blk)
        m_league = re.search(r'data-league="([^"]*)"', blk)
        m_sport = re.search(r'data-sport="([^"]*)"', blk)
        m_status = re.search(r'data-status="([^"]*)"', blk)
        m_href = re.search(r'href="(/truc-tiep/[^"]+)"', blk)
        if not m_href:
            continue

        status_val = (m_status.group(1) if m_status else "").strip()
        # status 8..13, 100 là đã kết thúc / hoãn / hủy trên sportpulse
        if status_val in {"8", "9", "10", "11", "12", "13", "100"}:
            continue

        is_live = status_val in {"2", "3", "4", "5", "6", "7", "51", "52", "53", "54", "55", "431", "432", "433", "434"} or (
            'aria-label="Đang đá"' in blk and 'style="display:none;"' not in blk
        )
        if live_only and not is_live:
            continue

        team_names = re.findall(r'<div class="team-name-group">\s*<p>(.*?)</p>', blk, re.S)
        home_name = re.sub(r"<[^>]+>", "", team_names[0]).strip() if len(team_names) >= 1 else "Home"
        away_name = re.sub(r"<[^>]+>", "", team_names[1]).strip() if len(team_names) >= 2 else "Away"

        m_home_logo = re.search(r"src='([^']+)'\s+[^>]*class='lazy team-logo-0'", blk)
        m_away_logo = re.search(r"src='([^']+)'\s+[^>]*class='lazy team-logo-1'", blk)
        if not m_home_logo:
            m_home_logo = re.search(r"class='lazy team-logo-0'[^>]*\s+src='([^']+)'", blk)
        if not m_away_logo:
            m_away_logo = re.search(r"class='lazy team-logo-1'[^>]*\s+src='([^']+)'", blk)
        imgts_logos = re.findall(r"src='(https?://imgts\.[^']+)'", blk)
        home_logo = m_home_logo.group(1).strip() if m_home_logo else (imgts_logos[0].strip() if len(imgts_logos) >= 1 else "")
        away_logo = m_away_logo.group(1).strip() if m_away_logo else (imgts_logos[1].strip() if len(imgts_logos) >= 2 else "")
        logo = home_logo or away_logo

        m_date = re.search(r'class="grid-match__date[^"]*">\s*<span>(.*?)</span>', blk, re.S)
        time_raw = m_date.group(1).strip() if m_date else ""
        time_str = time_raw.replace(" - ", " ")

        candidates.append(
            {
                "fid": m_fid.group(1) if m_fid else "",
                "sport": m_sport.group(1) if m_sport else "football",
                "league": m_league.group(1) if m_league else "",
                "home": home_name,
                "away": away_name,
                "home_logo": home_logo,
                "away_logo": away_logo,
                "logo": logo,
                "live": is_live,
                "time_str": time_str,
                "url": f"{site_url}{m_href.group(1)}",
            }
        )

    def fetch_room(cand: dict) -> dict | None:
        try:
            room_html = http_get(
                cand["url"], headers={"Referer": f"{site_url}/"}, timeout=12, proxy_url=proxy_url
            )
        except Exception:
            return None
        m_ls = re.search(r"var\s+list_stream\s*=\s*(\[\[.*?\]\])\s*;", room_html, re.S)
        if not m_ls:
            return None
        try:
            groups = json.loads(m_ls.group(1))
        except Exception:
            return None
        servers: list[tuple[int, str]] = []
        for idx, grp in enumerate(groups):
            if isinstance(grp, list):
                for u in grp:
                    if isinstance(u, str) and u.startswith("http"):
                        servers.append((idx + 1, u))
                        break  # 1 link đại diện mỗi server
        if not servers:
            return None
        return {**cand, "servers": servers}

    rooms: list[dict] = []
    with ThreadPoolExecutor(max_workers=20) as pool:
        for res in pool.map(fetch_room, candidates):
            if res:
                rooms.append(res)

    all_player_urls = sorted({u for r in rooms for _, u in r["servers"]})
    resolved = (
        resolve_xoilac_players(all_player_urls, f"{site_url}/", proxy_url=proxy_url)
        if all_player_urls
        else {}
    )

    results: list[dict] = []
    for r in rooms:
        raw_streams: list[tuple[str, str, str]] = []
        player_referer = f"{site_url}/"
        for sv_idx, p_url in r["servers"]:
            parts = urllib.parse.urlsplit(p_url)
            if parts.scheme and parts.netloc:
                player_referer = f"{parts.scheme}://{parts.netloc}/"
            stream_u = resolved.get(p_url, "")
            if stream_u and (".m3u8" in stream_u.lower() or ".flv" in stream_u.lower()):
                lbl = "HD" if ".m3u8" in stream_u.lower() else f"SV{sv_idx}"
                raw_streams.append(("XoiLac", lbl, stream_u))

        picked = select_streams(raw_streams, quality_mode)
        if not picked:
            continue
        results.append(
            {
                "source": "XoiLac86",
                "id": r["fid"],
                "sport": r["sport"],
                "league": normalize_league_name(r["sport"], r["league"]),
                "home": r["home"],
                "away": r["away"],
                "home_logo": r.get("home_logo", ""),
                "away_logo": r.get("away_logo", ""),
                "logo": r["logo"],
                "live": r["live"],
                "time_str": r["time_str"],
                "ts": parse_vn_time_to_ts(r["time_str"]),
                "referer": player_referer,
                "streams": picked,
            }
        )
    return results


# ---------------------------------------------------------------------------
# Nguồn 4: Antlive (dùng Edge headless qua Playwright để giải mã API)
# ---------------------------------------------------------------------------
ANTLIVE_SPORT_MAP = {
    1: "football",
    2: "basketball",
    3: "tennis",
    4: "volleyball",
}


def _resolve_antlive_asset(oss_url: str, sport: str, path: str, kind: str) -> str:
    p = (path or "").strip()
    if not p:
        return ""
    if p.startswith("http"):
        return p
    p_clean = p.lstrip("/")
    if "/" in p_clean:
        return f"{oss_url}{p_clean}"
    return f"{oss_url}{sport}/{kind}/{p_clean}"


def build_antlive_logo(
    oss_url: str,
    sport: str,
    home_logo: str,
    away_logo: str,
    comp_logo: str,
    fallback: str,
) -> str:
    """Tạo URL logo đầy đủ từ img0.aiscore.com (cần thư mục {sport}/team/ hoặc {sport}/competition/)."""
    for path, kind in ((home_logo, "team"), (away_logo, "team"), (comp_logo, "competition")):
        url = _resolve_antlive_asset(oss_url, sport, path, kind)
        if url:
            return url
    return (fallback or "").strip()


def fetch_antlive(
    site_url: str, quality_mode: str, live_only: bool, proxy_url: str = ""
) -> list[dict]:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("  -> [Bo qua] Chua cai playwright (pip install playwright).")
        return []

    if sys.platform == "win32":
        browser_ua = (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"
        )
    else:
        browser_ua = (
            "Mozilla/5.0 (X11; Linux x86_64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        )
    pw_proxy = to_playwright_proxy(proxy_url)

    with sync_playwright() as p:
        launch_kw: dict = {
            "headless": True,
            "args": ["--disable-blink-features=AutomationControlled", "--no-sandbox"],
        }
        if sys.platform == "win32":
            launch_kw["channel"] = "msedge"
        if pw_proxy:
            launch_kw["proxy"] = pw_proxy
        browser = p.chromium.launch(**launch_kw)
        ctx = browser.new_context(user_agent=browser_ua, viewport={"width": 1280, "height": 800})
        page = ctx.new_page()
        try:
            page.goto(f"{site_url}/pc/home", wait_until="domcontentloaded", timeout=30000)
            page.wait_for_function(
                """() => {
                    const a = document.querySelector('#app');
                    const h = a && a.__vue__ && a.__vue__.$store && a.__vue__.$store.state.home;
                    return h && ((h.anchorLivestreams && h.anchorLivestreams.length > 0)
                        || (h.ongoingLivestreams && h.ongoingLivestreams.length > 0)
                        || (h.matchLivestreams && h.matchLivestreams.length > 0));
                }""",
                timeout=20000,
            )
            data = page.evaluate(
                """() => {
                    const s = document.querySelector('#app').__vue__.$store.state;
                    const h = s.home || {};
                    const oss = (s.config && s.config.globalConfigV2 && s.config.globalConfigV2.ossUrl) || 'https://img0.aiscore.com/';
                    return {
                        ossUrl: oss,
                        matches: h.matchLivestreams || [],
                        ongoing: h.ongoingLivestreams || [],
                        anchors: h.anchorLivestreams || [],
                    };
                }"""
            )
        finally:
            browser.close()

    oss_url = (data.get("ossUrl") or "https://img0.aiscore.com/").rstrip("/") + "/"
    cdn_base = "https://live02.sssjiwjs.app/live/"
    for r in (data.get("anchors") or []) + (data.get("ongoing") or []):
        sample_u = (r.get("playStreamAddress2") or r.get("playStreamAddress") or "").strip()
        if "/live/" in sample_u and sample_u.startswith("http"):
            cdn_base = sample_u.split("/live/", 1)[0] + "/live/"
            break

    match_by_id: dict[str, dict] = {}
    match_by_house: dict[str, dict] = {}

    for m in data.get("matches") or []:
        mid = str(m.get("matchId") or "")
        res_m = (m.get("result") or {}).get("match") or {}
        is_m_live = int(res_m.get("matchStatus") or 0) == 2
        if mid:
            match_by_id[mid] = m
        for field in ("anchorAppointmentVoList", "reservedAnchors"):
            for a in m.get(field) or []:
                hid = str(a.get("houseId") or "")
                if hid and (hid not in match_by_house or is_m_live):
                    match_by_house[hid] = m

    seen_keys: set[tuple[str, str]] = set()
    results: list[dict] = []

    for room in (data.get("anchors") or []) + (data.get("ongoing") or []):
        hid = str(room.get("houseId") or "")
        if not hid:
            continue

        raw_streams: list[tuple[str, str, str]] = []
        bname = (room.get("nickName") or "BLV").strip()

        candidates_u: list[str] = []
        for k in ("playStreamAddress2", "playStreamAddress", "playStreamAddress3", "fallbackUrl", "url"):
            val = (room.get(k) or "").strip()
            if val:
                candidates_u.append(val)
        for cand in room.get("streamSourceCandidates") or []:
            val = (cand.get("url") or "").strip()
            if val:
                candidates_u.append(val)

        for u in candidates_u:
            low = u.lower()
            if ".m3u8" in low:
                raw_streams.append((bname, "FHD", u))
            elif ".flv" in low:
                raw_streams.append((bname, "FLV", u))

        picked = select_streams(raw_streams, quality_mode)
        if not picked:
            continue

        linked_match = match_by_id.get(str(room.get("matchId") or "")) or match_by_house.get(hid)
        linked_mid = str((linked_match or {}).get("matchId") or room.get("matchId") or "")
        if (hid, linked_mid) in seen_keys:
            continue
        seen_keys.add((hid, linked_mid))

        if linked_match:
            res_m = (linked_match.get("result") or {}).get("match") or {}
            sport_id = int(linked_match.get("sportId") or res_m.get("sportId") or 1)
            sport = ANTLIVE_SPORT_MAP.get(sport_id, "football")
            comp = res_m.get("competition") or {}
            home_obj = res_m.get("homeTeam") or {}
            away_obj = res_m.get("awayTeam") or {}
            home_name = (home_obj.get("name") or "").strip()
            away_name = (away_obj.get("name") or "").strip()
            raw_league = (linked_match.get("competitionName") or comp.get("name") or "").strip()
            home_logo = _resolve_antlive_asset(oss_url, sport, home_obj.get("logo") or "", "team")
            away_logo = _resolve_antlive_asset(oss_url, sport, away_obj.get("logo") or "", "team")
            logo = build_antlive_logo(
                oss_url,
                sport,
                home_obj.get("logo") or "",
                away_obj.get("logo") or "",
                comp.get("logo") or "",
                room.get("houseImage") or room.get("userImage") or "",
            )
            ts = int(linked_match.get("matchTime") or res_m.get("matchTime") or 0)
        else:
            race_id = int(room.get("raceTypeId") or 1)
            sport = ANTLIVE_SPORT_MAP.get(race_id, "football")
            hname = (room.get("houseNameEn") or room.get("houseName") or "").strip()
            raw_league = ""
            if ":" in hname:
                raw_league, title_part = [x.strip() for x in hname.split(":", 1)]
            else:
                title_part = hname
            if " - " in title_part:
                home_name, away_name = [x.strip() for x in title_part.split(" - ", 1)]
            elif " vs " in title_part.lower():
                parts = re.split(r"\s+vs\s+", title_part, maxsplit=1, flags=re.IGNORECASE)
                home_name, away_name = parts[0].strip(), parts[1].strip()
            else:
                home_name, away_name = title_part or bname, ""
            home_logo = ""
            away_logo = ""
            logo = (room.get("houseImage") or room.get("userImage") or "").strip()
            ts = 0

        if not home_name:
            home_name = (room.get("houseName") or bname).strip()

        # liveStatus == 2 mới là đang phát thật; =1 là phòng chờ (stream chưa/không chạy)
        room_live = int(room.get("liveStatus") or 0) == 2
        if linked_match:
            room_live = room_live or int(
                ((linked_match.get("result") or {}).get("match") or {}).get("matchStatus") or 0
            ) == 2
        if not room_live and not ts:
            continue  # phòng chờ, không có giờ đá -> không biết đã kết thúc hay chưa, bỏ qua
        if live_only and not room_live:
            continue

        results.append(
            {
                "source": "Antlive",
                "id": hid,
                "sport": sport,
                "league": normalize_league_name(sport, raw_league),
                "home": home_name,
                "away": away_name,
                "home_logo": home_logo,
                "away_logo": away_logo,
                "logo": logo,
                "live": room_live,
                "time_str": format_vn_time_ts(ts),
                "ts": ts,
                "referer": f"{site_url}/",
                "streams": picked,
            }
        )

    # Quét thêm toàn bộ trận trong matchLivestreams (gồm các trận đang đá chưa hiện ở trang chủ)
    for m in data.get("matches") or []:
        mid = str(m.get("matchId") or "")
        res_m = (m.get("result") or {}).get("match") or {}
        is_match_live = int(res_m.get("matchStatus") or 0) == 2

        anchors_list = (m.get("anchorAppointmentVoList") or []) + (m.get("reservedAnchors") or [])
        for a in anchors_list:
            hid = str(a.get("houseId") or "")
            if not hid or (hid, mid) in seen_keys:
                continue
            is_anchor_live = int(a.get("liveStatus") or 0) == 2
            is_live = is_anchor_live or is_match_live
            if live_only and not is_live:
                continue

            bname = (a.get("nickName") or "BLV").strip()
            raw_streams = []
            for k, lbl in (("playStreamAddress2", "FHD"), ("playStreamAddress", "FLV")):
                val = (a.get(k) or "").strip()
                if val:
                    raw_streams.append((bname, lbl, val))
            if not raw_streams:
                raw_streams.append((bname, "FHD", f"{cdn_base}{hid}_tsc.m3u8"))
                raw_streams.append((bname, "FLV", f"{cdn_base}{hid}_tsc.flv"))

            picked = select_streams(raw_streams, quality_mode)
            if not picked:
                continue

            seen_keys.add((hid, mid))
            sport_id = int(m.get("sportId") or res_m.get("sportId") or 1)
            sport = ANTLIVE_SPORT_MAP.get(sport_id, "football")
            comp = res_m.get("competition") or {}
            home_obj = res_m.get("homeTeam") or {}
            away_obj = res_m.get("awayTeam") or {}
            home_name = (home_obj.get("name") or "Home").strip()
            away_name = (away_obj.get("name") or "Away").strip()
            raw_league = (m.get("competitionName") or comp.get("name") or "").strip()
            home_logo = _resolve_antlive_asset(oss_url, sport, home_obj.get("logo") or "", "team")
            away_logo = _resolve_antlive_asset(oss_url, sport, away_obj.get("logo") or "", "team")
            logo = build_antlive_logo(
                oss_url,
                sport,
                home_obj.get("logo") or "",
                away_obj.get("logo") or "",
                comp.get("logo") or "",
                a.get("userImage") or "",
            )
            ts = int(m.get("matchTime") or res_m.get("matchTime") or 0)

            results.append(
                {
                    "source": "Antlive",
                    "id": hid,
                    "sport": sport,
                    "league": normalize_league_name(sport, raw_league),
                    "home": home_name,
                    "away": away_name,
                    "home_logo": home_logo,
                    "away_logo": away_logo,
                    "logo": logo,
                    "live": is_live,
                    "time_str": format_vn_time_ts(ts),
                    "ts": ts,
                    "referer": f"{site_url}/",
                    "streams": picked,
                }
            )

    return results


# ---------------------------------------------------------------------------
# Nguồn 5: Hội Quán TV (hoiquantv.tech)
# ---------------------------------------------------------------------------
def fetch_hoiquan(site_url: str, quality_mode: str, live_only: bool) -> list[dict]:
    import requests  # type: ignore

    resp = requests.post(
        f"{site_url}/h5/api/api/",
        data={"service": "Home.GetHot", "limit": "100"},
        headers={
            "User-Agent": USER_AGENT,
            "Origin": site_url,
            "Referer": f"{site_url}/",
        },
        timeout=15,
    )
    resp.raise_for_status()
    payload = resp.json()
    items = ((payload.get("data") or {}).get("info")) or []

    results: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        uid = str(item.get("uid") or "").strip()
        if not uid:
            continue

        bname = (item.get("user_nicename") or "BLV").strip()
        raw_streams: list[tuple[str, str, str]] = []
        pull_h5 = (item.get("pull_h5") or "").strip()
        pull = (item.get("pull") or "").strip()
        if pull_h5:
            raw_streams.append((bname, "FHD", pull_h5))
        if pull:
            lbl = "FHD" if ".m3u8" in pull.lower() else "FLV"
            raw_streams.append((bname, lbl, pull))

        picked = select_streams(raw_streams, quality_mode)
        if not picked:
            continue

        raw_title = (item.get("title") or "").strip()
        raw_league = ""
        match_part = raw_title
        m_gg = re.match(r"^\[GG\]([^\[]+)\[([^\]]+)\]$", raw_title)
        if m_gg:
            raw_league = m_gg.group(1).strip()
            match_part = m_gg.group(2).strip()

        if re.search(r"\s+vs\s+", match_part, flags=re.IGNORECASE):
            parts = re.split(r"\s+vs\s+", match_part, maxsplit=1, flags=re.IGNORECASE)
            home_name, away_name = parts[0].strip(), parts[1].strip()
        else:
            home_name, away_name = match_part or bname, ""

        stream_code = str(item.get("stream") or "")
        league_low = raw_league.lower()
        if stream_code.startswith("201_") or "basketball" in league_low or "uba" in league_low:
            sport = "basketball"
        elif stream_code.startswith("203_") or "tennis" in league_low:
            sport = "tennis"
        elif stream_code.startswith("204_") or "volley" in league_low:
            sport = "volleyball"
        else:
            sport = "football"

        logo = (item.get("thumb") or item.get("avatar_thumb") or item.get("avatar") or "").strip()
        if "default_thumb.jpg" in logo or "default.jpg" in logo:
            alt_logo = (item.get("avatar_thumb") or item.get("avatar") or "").strip()
            if alt_logo and "default" not in alt_logo:
                logo = alt_logo

        ts = int(item.get("starttime") or 0)

        results.append(
            {
                "source": "HoiQuan",
                "id": uid,
                "sport": sport,
                "league": normalize_league_name(sport, raw_league),
                "home": home_name,
                "away": away_name,
                "logo": logo,
                "live": True,
                "time_str": format_vn_time_ts(ts),
                "ts": ts,
                "referer": f"{site_url}/",
                "streams": picked,
            }
        )

    return results


# ---------------------------------------------------------------------------
# Xuất file M3U gộp chung giải đấu
# ---------------------------------------------------------------------------
FOOTBALL_MAX_SEC = 2 * 3600 + 15 * 60  # 2h15p kể từ giờ bóng lăn -> coi như đã hết trận
OTHER_SPORT_MAX_SEC = 3 * 3600  # 3h cho bóng chuyền, tennis, bóng rổ, esport...


def _match_max_duration(m: dict) -> int:
    cat = sport_category(m.get("sport") or "football")
    if cat == "football":
        return FOOTBALL_MAX_SEC
    if cat == "tennis":
        return 5 * 3600  # tennis 5 set có thể kéo dài > 4h
    return OTHER_SPORT_MAX_SEC


def is_match_finished(m: dict) -> bool:
    """Tự động loại bỏ các trận đã quá giờ thi đấu (kể cả khi web nguồn quên tắt LIVE)."""
    ts = m.get("ts") or parse_vn_time_to_ts(m.get("time_str") or "")
    if not ts:
        return False
    return (datetime.now(timezone.utc).timestamp() - ts) > _match_max_duration(m)


def is_match_live(m: dict) -> bool:
    """LIVE theo nguồn, hoặc suy ra từ giờ đá (đã tới giờ, chưa quá thời lượng tối đa)."""
    if is_match_finished(m):
        return False
    if m.get("live"):
        return True
    ts = m.get("ts") or parse_vn_time_to_ts(m.get("time_str") or "")
    if not ts:
        return False
    return 0 <= datetime.now(timezone.utc).timestamp() - ts <= _match_max_duration(m)


def _download_image_bytes(url: str, referer: str = "", timeout: int = 8) -> bytes | None:
    headers = {"User-Agent": USER_AGENT}
    if referer:
        headers["Referer"] = referer
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if getattr(resp, "status", 200) != 200:
                return None
            return resp.read()
    except Exception:
        return None


def _compose_dual_logo(home_bytes: bytes, away_bytes: bytes, image_cls) -> bytes | None:
    try:
        h_img = image_cls.open(io.BytesIO(home_bytes)).convert("RGBA")
        a_img = image_cls.open(io.BytesIO(away_bytes)).convert("RGBA")
    except Exception:
        return None
    canvas_w, canvas_h = 224, 112
    slot = 104
    resample = getattr(getattr(image_cls, "Resampling", image_cls), "LANCZOS")
    h_img.thumbnail((slot, slot), resample)
    a_img.thumbnail((slot, slot), resample)
    canvas = image_cls.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    canvas.paste(h_img, ((slot - h_img.width) // 2, (canvas_h - h_img.height) // 2), h_img)
    away_x0 = canvas_w - slot
    canvas.paste(a_img, (away_x0 + (slot - a_img.width) // 2, (canvas_h - a_img.height) // 2), a_img)
    buf = io.BytesIO()
    canvas.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def generate_dual_logos(all_matches: list[dict]) -> None:
    """Ghép logo đội nhà + đội khách thành 1 ảnh PNG (tvg-logo chỉ nhận 1 URL)."""
    try:
        from PIL import Image
    except ImportError:
        print("[Bo qua] Chua cai Pillow (pip install pillow), giu logo 1 doi.")
        return

    pairs: dict[tuple[str, str], tuple[str, str]] = {}
    for m in all_matches:
        if is_match_finished(m):
            continue
        hl = (m.get("home_logo") or "").strip()
        al = (m.get("away_logo") or "").strip()
        if not hl or not al or hl == al:
            continue
        if not (hl.startswith("http") and al.startswith("http")):
            continue
        key = (hl, al)
        if key not in pairs:
            digest = hashlib.sha1(f"{hl}|{al}".encode("utf-8")).hexdigest()[:12]
            pairs[key] = (digest, m.get("referer") or "")

    if not pairs:
        return

    LOGOS_DIR.mkdir(parents=True, exist_ok=True)
    valid_hashes: set[str] = set()
    to_build: list[tuple[str, str, str, str]] = []
    for (hl, al), (digest, referer) in pairs.items():
        out_file = LOGOS_DIR / f"{digest}.png"
        if out_file.exists() and out_file.stat().st_size > 0:
            valid_hashes.add(digest)
        else:
            to_build.append((digest, hl, al, referer))

    def _build_one(item: tuple[str, str, str, str]) -> str | None:
        digest, hl, al, referer = item
        hb = _download_image_bytes(hl, referer)
        ab = _download_image_bytes(al, referer)
        if not hb or not ab:
            return None
        png = _compose_dual_logo(hb, ab, Image)
        if not png:
            return None
        (LOGOS_DIR / f"{digest}.png").write_bytes(png)
        return digest

    built = 0
    if to_build:
        with ThreadPoolExecutor(max_workers=10) as pool:
            for res in pool.map(_build_one, to_build):
                if res:
                    valid_hashes.add(res)
                    built += 1

    # Gán URL ảnh ghép cho các trận thành công
    for m in all_matches:
        hl = (m.get("home_logo") or "").strip()
        al = (m.get("away_logo") or "").strip()
        if (hl, al) in pairs:
            digest = pairs[(hl, al)][0]
            if digest in valid_hashes:
                m["logo"] = f"{LOGOS_RAW_BASE}/{digest}.png"

    # Dọn logo cũ không còn dùng trong danh sách trận hiện tại
    removed = 0
    if valid_hashes:
        keep_names = {f"{d}.png" for d in valid_hashes}
        for f in LOGOS_DIR.glob("*.png"):
            if f.name not in keep_names:
                try:
                    f.unlink()
                    removed += 1
                except Exception:
                    pass
    print(f"Logo 2 doi: tao moi {built} | tai su dung {len(valid_hashes) - built} | don {removed} anh cu")


def build_m3u(all_matches: list[dict]) -> tuple[str, int, int, int]:
    entries: list[tuple[tuple[int, int, int], str]] = []
    seen: set[tuple[str, str]] = set()
    group_matches: dict[str, set] = {}
    all_ids: set[tuple[str, str]] = set()

    for m in all_matches:
        if is_match_finished(m):
            continue
        live = is_match_live(m)
        main_group = m["league"] if m["league"] in GROUP_RANK else GROUP_FOOTBALL_OTHER
        ts_val = m.get("ts") or parse_vn_time_to_ts(m.get("time_str") or "") or 9999999999
        icon = sport_icon(m.get("sport") or "football")
        if live:
            prefix = f"🔴 {icon} LIVE {m['time_str']}" if m.get("time_str") else f"🔴 {icon} LIVE"
        else:
            prefix = f"⏰ {icon} {m['time_str']}" if m.get("time_str") else f"📅 {icon} Sắp đá"
        match_title = f"{m['home']} vs {m['away']}" if m["away"] else m["home"]

        # Bóng rổ KHÔNG hiện ở tab Trực Tiếp (chỉ nằm trong tab Bóng Rổ)
        show_in_live = live and main_group != GROUP_BASKETBALL
        target_groups = [main_group] + ([GROUP_LIVE] if show_in_live else [])
        for grp in target_groups:
            for blv_name, label, stream_url in m["streams"]:
                if (grp, stream_url) in seen:
                    continue
                seen.add((grp, stream_url))
                channel_name = f"{prefix} | {match_title} [{m['source']} - {blv_name} - {label}]"
                block = "\n".join(
                    [
                        (
                            f'#EXTINF:-1 tvg-id="{sanitize_attr(m["id"])}" '
                            f'tvg-name="{sanitize_attr(match_title)}" '
                            f'tvg-logo="{sanitize_attr(m["logo"])}" '
                            f'group-title="{sanitize_attr(grp)}",'
                            f"{channel_name}"
                        ),
                        f'#EXTVLCOPT:http-referrer={m["referer"]}',
                        f"#EXTVLCOPT:http-user-agent={USER_AGENT}",
                        stream_url,
                    ]
                )
                entries.append(((GROUP_RANK[grp], 0 if live else 1, ts_val), block))
                group_matches.setdefault(grp, set()).add((m["source"], str(m["id"])))
                all_ids.add((m["source"], str(m["id"])))

    entries.sort(key=lambda x: x[0])
    print("\nSo tran theo nhom (dung thu tu M3U):")
    for g in GROUP_ORDER:
        if g in group_matches:
            print(f"  - {g}: {len(group_matches[g])} tran")
    lines = ["#EXTM3U"] + [block for _, block in entries]
    return "\n".join(lines) + "\n", len(group_matches), len(all_ids), len(entries)


def run_interactive(cfg: dict) -> tuple[str, str, str, str, str, str, bool, Path]:
    print("=== TOOL TONG HOP LINK THE THAO M3U (TELEVIZO / SPORTS TV) ===")
    cc = input(f"1. Link ChuoiChienTV (Enter = [{cfg['chuoichien_url']}]): ").strip()
    gv = input(f"2. Link GioVangTV    (Enter = [{cfg['giovang_url']}]): ").strip()
    xl = input(f"3. Link XoiLac86     (Enter = [{cfg['xoilac_url']}]): ").strip()
    al = input(f"4. Link Antlive      (Enter = [{cfg['antlive_url']}]): ").strip()
    hq = input(f"5. Link HoiQuanTV    (Enter = [{cfg['hoiquan_url']}]): ").strip()

    chuoichien_url = normalize_site_url(cc, cfg["chuoichien_url"])
    giovang_url = normalize_site_url(gv, cfg["giovang_url"])
    xoilac_url = normalize_site_url(xl, cfg["xoilac_url"])
    antlive_url = normalize_site_url(al, cfg["antlive_url"])
    hoiquan_url = normalize_site_url(hq, cfg["hoiquan_url"])

    default_q = "1" if cfg.get("quality", "fhd") == "fhd" else "2"
    print("\nChon che do lay link:")
    print("  1. Chi lay FullHD (neu khong co FHD thi tu chon 1 link thay the)")
    print("  2. Lay tat ca link (HD1, HD2, FHD...)")
    q_choice = input(f"Nhap lua chon [1/2] (Enter = {default_q}): ").strip() or default_q
    quality_mode = "all" if q_choice == "2" else "fhd"

    live_ans = input("Chi lay tran dang LIVE? (y/N, Enter = lay ca sap da): ").strip().lower()
    live_only = live_ans in ("y", "yes", "1", "co")

    return (
        chuoichien_url,
        giovang_url,
        xoilac_url,
        antlive_url,
        hoiquan_url,
        quality_mode,
        live_only,
        BASE_DIR / "thethao_tonghop.m3u",
    )


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    cfg = load_config()

    parser = argparse.ArgumentParser(
        description="Tổng hợp .m3u từ Chuối Chiên TV, Giờ Vàng TV, Xôi Lạc 86, Antlive, Hội Quán TV."
    )
    parser.add_argument("--chuoichien", help="URL trang Chuối Chiên TV")
    parser.add_argument("--giovang", help="URL trang Giờ Vàng TV")
    parser.add_argument("--xoilac", help="URL trang Xôi Lạc 86")
    parser.add_argument("--antlive", help="URL trang Antlive")
    parser.add_argument("--hoiquan", help="URL trang Hội Quán TV")
    parser.add_argument("--quality", choices=["fhd", "all"], help="Chế độ link: fhd hoặc all")
    parser.add_argument("--live-only", action="store_true", help="Chỉ lấy trận đang LIVE")
    parser.add_argument(
        "-o", "--out", default=str(BASE_DIR / "thethao_tonghop.m3u"), help="File .m3u đầu ra"
    )
    parser.add_argument("--no-prompt", action="store_true", help="Chạy thẳng không hỏi")
    parser.add_argument("--proxy", help="Proxy cho XoiLac/Antlive (vd: socks5h://127.0.0.1:40000)")
    parser.add_argument("--no-warp", action="store_true", help="Không tự bật/tắt WARP proxy")
    args = parser.parse_args()

    if len(sys.argv) == 1 and not args.no_prompt:
        cc_url, gv_url, xl_url, al_url, hq_url, quality_mode, live_only, out_path = run_interactive(cfg)
    else:
        cc_url = normalize_site_url(args.chuoichien or "", cfg["chuoichien_url"])
        gv_url = normalize_site_url(args.giovang or "", cfg["giovang_url"])
        xl_url = normalize_site_url(args.xoilac or "", cfg["xoilac_url"])
        al_url = normalize_site_url(args.antlive or "", cfg["antlive_url"])
        hq_url = normalize_site_url(args.hoiquan or "", cfg["hoiquan_url"])
        quality_mode = args.quality or cfg.get("quality") or "fhd"
        live_only = args.live_only
        out_path = Path(args.out)

    cfg["chuoichien_url"] = cc_url
    cfg["giovang_url"] = gv_url
    cfg["xoilac_url"] = xl_url
    cfg["antlive_url"] = al_url
    cfg["hoiquan_url"] = hq_url
    cfg["quality"] = quality_mode
    save_config(cfg)

    manual_proxy = (args.proxy or cfg.get("proxy") or "").strip()
    warp_enabled = bool(cfg.get("warp_auto", True)) and not args.no_warp

    all_matches: list[dict] = []

    # Chuối Chiên, Giờ Vàng & Hội Quán chạy mạng trực tiếp cho nhanh
    for label, fn, url in (
        ("ChuoiChienTV", fetch_chuoichien, cc_url),
        ("GioVangTV", fetch_giovang, gv_url),
        ("HoiQuanTV", fetch_hoiquan, hq_url),
    ):
        print(f"Dang quet {label} ({url}) ...")
        try:
            items = None
            last_exc = None
            for attempt in range(1, 4):
                try:
                    items = fn(url, quality_mode, live_only)
                    break
                except Exception as e:
                    last_exc = e
                    if attempt < 3:
                        print(f"  -> Lan {attempt} loi ({str(e)[:60]}), thu lai...")
                        time.sleep(2)
            if items is None:
                raise last_exc  # type: ignore[misc]
            print(f"  -> Lay duoc {len(items)} tran co link")
            all_matches.extend(items)
        except Exception as exc:
            print(f"  -> [Loi] Khong quet duoc {label}: {exc}")

    # Xôi Lạc & Antlive đi qua WARP Proxy cục bộ (hoặc proxy cấu hình) để không làm chậm mạng nhà
    with warp_proxy_session(warp_enabled, manual_proxy) as active_proxy:
        for label, fn, url in (
            ("XoiLac86", fetch_xoilac, xl_url),
            ("Antlive", fetch_antlive, al_url),
        ):
            print(f"Dang quet {label} ({url}) ...")
            try:
                items = None
                last_exc = None
                for attempt in range(1, 4):
                    try:
                        items = fn(url, quality_mode, live_only, proxy_url=active_proxy)
                        break
                    except Exception as e:
                        last_exc = e
                        if attempt < 3:
                            print(f"  -> Lan {attempt} loi ({str(e)[:60]}), thu lai...")
                            time.sleep(2)
                if items is None:
                    raise last_exc  # type: ignore[misc]
                print(f"  -> Lay duoc {len(items)} tran co link")
                all_matches.extend(items)
            except Exception as exc:
                print(f"  -> [Loi] Khong quet duoc {label}: {exc}")
                print("     (Neu bi reset/timeout: thu kiem tra WARP hoac doi domain trong config.json)")

    generate_dual_logos(all_matches)
    m3u_content, league_count, match_count, channel_count = build_m3u(all_matches)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(m3u_content, encoding="utf-8")

    drive_out_raw = cfg.get("drive_out") or ""
    if drive_out_raw:
        drive_path = Path(drive_out_raw)
        if drive_path.parent.exists() and drive_path.resolve() != out_path.resolve():
            try:
                drive_path.write_text(m3u_content, encoding="utf-8")
                print(f"Da dong bo ghi de Google Drive: {drive_path}")
            except Exception as exc:
                print(f"[Canh bao] Khong ghi de duoc Google Drive ({drive_path}): {exc}")

    mode_text = "FullHD (hoac 1 link du phong)" if quality_mode == "fhd" else "Tat ca link"
    print(f"\nChe do: {mode_text}")
    print(f"Tong ket: {channel_count} kenh | {match_count} tran | {league_count} nhom giai dau")
    print(f"Da luu file M3U tai: {out_path}")


if __name__ == "__main__":
    main()
