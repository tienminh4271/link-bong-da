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
PC_EXTRA_FILE = BASE_DIR / "pc_extra.json"

DEFAULT_CONFIG = {
    "chuoichien_url": "https://live14.chuoichientv.me",
    "giovang_url": "https://giovang.hair",
    "xoilac_url": "https://xoilac-tructiepbongda.ca",
    "antlive_url": "https://antlive206.com",
    "hoiquan_url": "https://hoiquantv.xyz",
    "btv_url": "https://bonghub.vip",
    "tfix_url": "https://tflix.su",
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
GROUP_ENGLAND = "Bóng Đá Anh"
GROUP_ITALY = "Bóng Đá Ý"
GROUP_SPAIN = "Tây Ban Nha"
GROUP_AUSTRALIA = "Bóng Đá Úc"
GROUP_SAUDI = "Saudi Arabia"
GROUP_FOOTBALL_OTHER = "Bóng Đá Khác"
GROUP_OTHER_SPORT = "Thể Thao Khác"
GROUP_BASKETBALL = "🏀 Bóng Rổ"
GROUP_NFL = "🏈 NFL"
GROUP_NHL = "🏒 NHL"
GROUP_RACING = "🏎️ Đua Xe"
GROUP_FIGHTING = "🥊 Võ Thuật"

# Thứ tự nhóm trong file M3U (đúng thứ tự này, không có nhóm nào khác)
GROUP_ORDER = [
    GROUP_LIVE,
    GROUP_ENGLAND,
    GROUP_ITALY,
    GROUP_SPAIN,
    "Đức",
    "UEFA Champions League",
    "UEFA Europa League",
    "UEFA Conference League",
    "AFC Champions League Elite",
    "AFC Champions League Two",
    "🏐 Bóng Chuyền",
    "V-League",
    "J League (Nhật)",
    GROUP_SAUDI,
    GROUP_AUSTRALIA,
    GROUP_FOOTBALL_OTHER,
    "🏓 Bóng Bàn",
    "🏸 Cầu Lông",
    "🎾 Tennis",
    "🎮 Esport",
    GROUP_NFL,
    GROUP_NHL,
    GROUP_RACING,
    GROUP_FIGHTING,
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
NHL_SPORT_RE = re.compile(
    r"\b(?:nhl|ice hockey|khuc con cau(?: tren bang)?)\b"
)
NHL_LEAGUE_RE = re.compile(
    r"\b(?:nhl|national hockey league|stanley cup)\b"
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
FIGHTING_SPORT_RE = re.compile(
    r"\b(?:vo thuat|vothuat|dau vo|vo|quyen anh|quyen thai|boxing|mma|ufc|wwe|aew|nxt|"
    r"muay ?thai|kick ?boxing|bjj|jiu ?jitsu|grappling|wrestling|karate|judo|taekwondo|"
    r"sumo|one championship|rizin|bellator|pfl|glory|k1|k 1|fight ?night|combat)\b"
)
FIGHTING_LEAGUE_RE = re.compile(
    r"\b(?:vo thuat|dau vo|quyen anh|quyen thai|boxing|mma|ufc|wwe|wrestlemania|raw|smackdown|"
    r"aew|nxt|tna|impact wrestling|muay ?thai|kick ?boxing|bjj|jiu ?jitsu|grappling|wrestling|"
    r"one championship|one friday fights|one fight night|rizin|bellator|pfl|glory|k 1|"
    r"bare knuckle|bkfc|cage warriors|ksw|oktagon|fight ?night)\b"
)


def sport_category(sport: str) -> str:
    s = plain(sport)
    if NFL_SPORT_RE.search(s):
        return "nfl"
    if NHL_SPORT_RE.search(s):
        return "nhl"
    if RACING_SPORT_RE.search(s):
        return "racing"
    if FIGHTING_SPORT_RE.search(s):
        return "fighting"
    if s in FOOTBALL_SPORTS:
        return "football"
    if "volley" in s or "bong chuyen" in s or s == "bongchuyen":
        return "volleyball"
    if "table tennis" in s or "bong ban" in s or s == "bongban" or "ping pong" in s:
        return "table_tennis"
    if "badminton" in s or "cau long" in s or s == "caulong":
        return "badminton"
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
    if cat == "nhl":
        return "🏒"
    if cat == "racing":
        return "🏎️"
    if cat == "fighting":
        return "🥊"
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
        r"(?:(?:english|england|eng) )?(?:giai )?(?:bong da )?(?:ngoai hang anh|vdqg anh|vo dich quoc gia anh|hang nhat anh)|fa wsl|wsl|"
        r"(?:(?:english|england|eng) )?(?:(?:emirates |adobe |the )?fa cup|(?:carabao |efl |league )cup)"
        r"(?: (?:round \d+|quarter ?finals?|semi ?finals?|final|replay|qualif\w*))?|"
        r"(?:(?:english|england|eng) )?(?:giai )?(?:bong da )?(?:cup fa(?: anh)?|cup quoc gia anh|cup lien doan(?: anh)?)",
        k,
    ):
        return True
    return women and bool(re.fullmatch(r"(?:(?:english|england|barclays) )?super league", k))


def _is_serie_a(k: str, women: bool) -> bool:
    return bool(re.fullmatch(
        r"(?:(?:italian|italy|ita) )?(?:giai )?(?:bong da )?(?:(?:italian|italy|ita) )?seri[ea] [ab](?: (?:tim|enilive|kt|y|italia|italy))?|"
        r"(?:(?:italian|italy|ita) )?(?:giai )?(?:bong da )?(?:vdqg|vo dich quoc gia|hang nhat|hang 2) (?:y|italia|italy)", k
    ))


def _is_australia(k: str, women: bool) -> bool:
    if EXCLUDE_RE.search(k):
        return False
    if women and re.search(r"\b(?:australia|australian|aussie|aus|uc)\b", k) and (
        "league" in k or "bong da" in k or k.strip() in {"uc", "australia", "giai uc"}
    ):
        return True
    return bool(re.search(
        r"\b(?:(?:australia|australian|aussie|aus|uc) )?[aw] ?league(?: (?:men|women|nam|nu|w|youth))?\b|"
        r"\b(?:giai )?(?:bong da )?(?:vdqg|vo dich quoc gia|hang nhat|cup) uc\b|"
        r"\bgiai bong da uc\b|"
        r"\b(?:australia|australian) (?:cup|championship)\b",
        k,
    ))


def _is_la_liga(k: str, women: bool) -> bool:
    if re.fullmatch(
        r"(?:(?:spanish|spain) )?(?:giai )?(?:bong da )?(?:(?:spanish|spain) )?(?:la liga|laliga)(?: ea sports)?|"
        r"(?:(?:spanish|spain) )?(?:giai )?(?:bong da )?(?:vdqg|vo dich quoc gia) tay ban nha|"
        r"(?:spanish |spain )?primera division",
        k,
    ):
        return True
    return bool(re.fullmatch(r"(?:spanish |spain )?(?:liga f|primera iberdrola|liga iberdrola)", k))


def _is_germany(k: str, women: bool) -> bool:
    return bool(re.fullmatch(
        r"(?:(?:german|germany|duc) )?(?:giai )?(?:bong da )?(?:(?:german|germany|duc) )?(?:bundesliga(?: [123])?|[12] bundesliga)|"
        r"(?:german |germany )?3 liga|(?:german |germany )?dfb pokal|german cup|"
        r"(?:(?:german|germany|duc) )?(?:giai )?(?:bong da )?(?:vdqg|vo dich quoc gia|hang nhat|hang 2|hang 3|cup quoc gia) duc",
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


def _is_conference_league(k: str, women: bool) -> bool:
    return bool(re.search(
        r"\b(?:uefa )?(?:europa )?conference league\b|\buecl\b|\bcup c3(?: chau au)?\b",
        k,
    ))


def _is_afc_cl_two(k: str, women: bool) -> bool:
    if EXCLUDE_RE.search(k):
        return False
    return bool(re.search(
        r"\bafc (?:giai vo dich )?champions(?: league)? (?:two|2)\b|"
        r"\bacl ?(?:two|2)\b|\bafc cup\b|\bcup c2 chau a\b",
        k,
    ))


def _is_afc_cl_elite(k: str, women: bool) -> bool:
    if EXCLUDE_RE.search(k) or _is_afc_cl_two(k, women):
        return False
    return bool(re.search(
        r"\bafc (?:giai vo dich )?champions(?: league)?(?: elite)?\b|\bcup c1 chau a\b",
        k,
    ))


def _is_vleague(k: str, women: bool) -> bool:
    if EXCLUDE_RE.search(k) or re.search(r"\b(third|hang ba|hang 3)\b", k):
        return False
    if re.search(r"\bv ?league\b|\bvdqg viet ?nam\b|\bhang nhat viet ?nam\b", k):
        return True
    if re.search(r"\b(vietnam|viet nam)\b", k) and not re.search(r"\bcup\b", k):
        return bool(re.search(r"\b(national|first class|champion|league|vdqg|vo dich quoc gia|hang nhat)\b", k))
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
    if EXCLUDE_RE.search(k):
        return False
    return bool(re.search(
        r"\bsaudi\b|\b(?:vdqg|vo dich quoc gia|hang nhat|hang 2|cup) a rap\b|\ba rap xe ut\b",
        k,
    ))


FOOTBALL_RULES = [
    (GROUP_ENGLAND, _is_epl),
    (GROUP_ENGLAND, _is_championship),
    (GROUP_ITALY, _is_serie_a),
    (GROUP_SPAIN, _is_la_liga),
    ("Đức", _is_germany),
    ("UEFA Champions League", _is_champions_league),
    ("UEFA Europa League", _is_europa_league),
    ("UEFA Conference League", _is_conference_league),
    ("AFC Champions League Two", _is_afc_cl_two),
    ("AFC Champions League Elite", _is_afc_cl_elite),
    ("V-League", _is_vleague),
    ("J League (Nhật)", _is_jleague),
    (GROUP_SAUDI, _is_saudi),
    (GROUP_AUSTRALIA, _is_australia),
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
    if lg and NHL_LEAGUE_RE.search(lg):
        return GROUP_NHL
    if cat == "racing" or (lg and RACING_LEAGUE_RE.search(lg)):
        return GROUP_RACING
    if cat == "fighting" or (lg and FIGHTING_LEAGUE_RE.search(lg)):
        return GROUP_FIGHTING
    if cat == "football":
        return classify_football(raw_league)
    if cat == "volleyball":
        return "🏐 Bóng Chuyền"
    if cat == "table_tennis":
        return "🏓 Bóng Bàn"
    if cat == "badminton":
        return "🏸 Cầu Lông"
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
    retries: int = 3,
) -> str:
    h = {"User-Agent": USER_AGENT}
    if headers:
        h.update(headers)
    last_exc: Exception | None = None
    attempts = max(1, int(retries))
    for attempt in range(attempts):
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
                return resp.content.decode("utf-8", "ignore")
            req = urllib.request.Request(url, headers=h)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", "ignore")
        except Exception as exc:  # thử lại khi rớt mạng / bị reset tạm thời
            last_exc = exc
            if attempt + 1 < attempts:
                time.sleep(0.8 * (attempt + 1))
    raise last_exc  # type: ignore[misc]


def http_get_json(
    url: str,
    headers: dict | None = None,
    timeout: int = 15,
    retries: int = 3,
) -> dict:
    h = {"Accept": "application/json"}
    if headers:
        h.update(headers)
    return json.loads(http_get(url, headers=h, timeout=timeout, retries=retries))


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
    m = re.search(r"(\d{1,2}):(\d{2})\s+(\d{1,2})[/.-](\d{1,2})", time_str)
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


def _safe_int(val) -> int | None:
    if val is None or val == "" or isinstance(val, bool):
        return None
    try:
        return int(float(str(val).strip()))
    except Exception:
        return None


def _extract_chuoichien_score(m: dict, status_raw: str) -> dict:
    """Trích xuất tỷ số, thời gian & trạng thái an toàn từ API Chuối Chiên."""
    st = (status_raw or "").strip().lower()
    cat = sport_category(m.get("sport") or "football")
    score_obj = m.get("score") or m.get("scores") or {}
    if not isinstance(score_obj, dict):
        score_obj = {}
    ft_obj = score_obj.get("fulltime") or score_obj.get("ft") or score_obj.get("current") or {}
    ht_obj = score_obj.get("halftime") or score_obj.get("ht") or {}
    home_sc = _safe_int(
        ft_obj.get("home") if isinstance(ft_obj, dict) else None
    )
    away_sc = _safe_int(
        ft_obj.get("away") if isinstance(ft_obj, dict) else None
    )
    if home_sc is None:
        home_sc = _safe_int(score_obj.get("home") if score_obj else m.get("homeScore"))
    if away_sc is None:
        away_sc = _safe_int(score_obj.get("away") if score_obj else m.get("awayScore"))
    ht_str = ""
    if isinstance(ht_obj, dict):
        hh, ha = _safe_int(ht_obj.get("home")), _safe_int(ht_obj.get("away"))
        if hh is not None and ha is not None:
            ht_str = f"{hh}-{ha}"
    minute = _safe_int(m.get("elapsed") or m.get("minute") or (m.get("time") or {}).get("elapsed") if isinstance(m.get("time"), dict) else m.get("elapsed") or m.get("minute"))
    is_ft = st in FINISHED_STATUSES
    is_ns = st in NOT_STARTED_STATUSES
    is_ht = st in {"ht", "half", "break"}
    if is_ft:
        norm_status, label = "FT", "Kết thúc"
    elif is_ht:
        norm_status, label = "HT", "HT"
    elif is_ns:
        norm_status, label = "NS", "Sắp đá"
    else:
        norm_status = "LIVE"
        if cat == "tennis":
            label = f"SET {minute}" if minute and 1 <= minute <= 5 else st.upper() or "LIVE"
        elif minute is not None and minute > 0:
            label = f"{minute}'"
        else:
            label = st.upper() if st and st not in {"live", "inprogress"} else "LIVE"
    return {
        "status": norm_status,
        "status_label": label,
        "home_score": home_sc,
        "away_score": away_sc,
        "ht_score": ht_str,
        "minute": minute,
        "clock": f"{minute}'" if (minute is not None and cat == "football" and not is_ht and not is_ft) else "",
        "periods": [],
        "sets": [],
        "game_points": [],
        "server": "",
    }


def _extract_giovang_score(item: dict, data: dict, status_code: str, is_live: bool) -> dict:
    """Trích xuất tỷ số, thời gian & trạng thái an toàn từ API Giờ Vàng."""
    src = data or item or {}
    st = (status_code or str(src.get("status_code") or "")).strip().upper()
    sport = src.get("type") or item.get("type") or "football"
    cat = sport_category(sport)
    sc = src.get("scores") or src.get("score") or item.get("scores") or item.get("score") or {}
    home_sc: int | None = None
    away_sc: int | None = None
    ht_str = ""
    periods: list[list[int | None]] = []
    sets: list[list[int | None]] = []
    game_points: list[str] = []
    if isinstance(sc, dict):
        ft = sc.get("fulltime") or sc.get("ft") or sc.get("current") or {}
        if isinstance(ft, dict) and (ft.get("home") is not None or ft.get("away") is not None):
            home_sc = _safe_int(ft.get("home"))
            away_sc = _safe_int(ft.get("away"))
        else:
            h_val = sc.get("home")
            a_val = sc.get("away")
            if isinstance(h_val, dict) or isinstance(a_val, dict):
                h_val = h_val or {}
                a_val = a_val or {}
                home_sc = _safe_int(h_val.get("total") if h_val.get("total") is not None else h_val.get("current"))
                away_sc = _safe_int(a_val.get("total") if a_val.get("total") is not None else a_val.get("current"))
                if cat == "basketball":
                    for qk in ("quarter_1", "quarter_2", "quarter_3", "quarter_4"):
                        qh, qa = _safe_int(h_val.get(qk)), _safe_int(a_val.get(qk))
                        if qh is not None or qa is not None:
                            periods.append([qh, qa])
                elif cat == "tennis":
                    for sk in ("set_1", "set_2", "set_3", "set_4", "set_5"):
                        sh, sa = _safe_int(h_val.get(sk)), _safe_int(a_val.get(sk))
                        if sh is not None or sa is not None:
                            sets.append([sh, sa])
            else:
                home_sc = _safe_int(h_val)
                away_sc = _safe_int(a_val)
        ht = sc.get("ht") or sc.get("halftime") or {}
        if isinstance(ht, dict):
            hh, ha = _safe_int(ht.get("home")), _safe_int(ht.get("away"))
            if hh is not None and ha is not None:
                ht_str = f"{hh}-{ha}"
    elif isinstance(sc, str) and "-" in sc:
        parts = sc.split("-", 1)
        home_sc, away_sc = _safe_int(parts[0]), _safe_int(parts[1])

    if home_sc is None:
        home_sc = _safe_int(src.get("home_score") or item.get("home_score"))
    if away_sc is None:
        away_sc = _safe_int(src.get("away_score") or item.get("away_score"))

    live_time_str = str(src.get("live_time") or item.get("live_time") or "").strip()
    minute = _safe_int(src.get("time_elapsed") or src.get("minute") or src.get("elapsed") or item.get("time_elapsed") or item.get("minute"))
    clock_str = str(src.get("timer") or src.get("clock") or live_time_str or "").strip()
    is_ft = st in {"FT", "AET", "PEN", "CANC", "PST", "ENDED", "FINISHED"} and not is_live
    is_ht = st in {"HT", "HALF", "BREAK"}
    if is_ft:
        norm_status, label = "FT", "Kết thúc"
    elif is_ht:
        norm_status, label = "HT", "HT"
    elif not is_live and st in {"", "NS", "TBD"}:
        norm_status, label = "NS", "Sắp đá"
        if not (home_sc or away_sc):
            home_sc, away_sc = None, None
    else:
        norm_status = "LIVE"
        if cat == "basketball" and st.startswith("Q"):
            label = f"{st} • {clock_str}" if clock_str else st
        elif cat == "tennis" and (st.startswith("S") or st.startswith("SET")):
            label = st.replace("S", "SET ") if re.fullmatch(r"S\d", st) else st
        elif minute is not None and minute > 0 and cat == "football":
            label = f"{minute}'"
        elif clock_str:
            label = clock_str
        else:
            label = st if st and st not in {"LIVE", "INPROGRESS"} else "LIVE"

    return {
        "status": norm_status,
        "status_label": label,
        "home_score": home_sc,
        "away_score": away_sc,
        "ht_score": ht_str,
        "minute": minute,
        "clock": clock_str or (f"{minute}'" if (minute is not None and cat == "football" and not is_ht and not is_ft) else ""),
        "periods": periods,
        "sets": sets,
        "game_points": game_points,
        "server": str(src.get("server") or "").strip().lower(),
    }


def _extract_antlive_score(res_m: dict, sport: str, is_live: bool) -> dict:
    """Trích xuất tỷ số, hiệp/set & giao bóng từ dữ liệu matchStatus/homeScores kiểu AiScore (Antlive)."""
    cat = sport_category(sport)
    ms = _safe_int(res_m.get("matchStatus")) or 0
    st_id = _safe_int(res_m.get("statusId")) or 0
    h_arr = res_m.get("homeScores") if isinstance(res_m.get("homeScores"), list) else []
    a_arr = res_m.get("awayScores") if isinstance(res_m.get("awayScores"), list) else []

    home_sc: int | None = None
    away_sc: int | None = None
    ht_str = ""
    periods: list[list[int | None]] = []
    sets: list[list[int | None]] = []
    game_points: list[str] = []
    server = ""

    if cat == "football" and len(h_arr) >= 1 and len(a_arr) >= 1:
        home_sc = _safe_int(h_arr[0])
        away_sc = _safe_int(a_arr[0])
        if len(h_arr) >= 2 and len(a_arr) >= 2:
            hh, ha = _safe_int(h_arr[1]), _safe_int(a_arr[1])
            if hh is not None and ha is not None:
                ht_str = f"{hh}-{ha}"
    elif cat == "basketball" and len(h_arr) >= 1 and len(a_arr) >= 1:
        for i in range(min(4, len(h_arr), len(a_arr))):
            periods.append([_safe_int(h_arr[i]), _safe_int(a_arr[i])])
        # AiScore basketball: tổng điểm thường là tổng 4 hiệp (+OT nếu có)
        hs_vals = [_safe_int(x) for x in h_arr if _safe_int(x) is not None]
        as_vals = [_safe_int(x) for x in a_arr if _safe_int(x) is not None]
        if hs_vals and as_vals:
            home_sc = sum(hs_vals)
            away_sc = sum(as_vals)
    elif cat == "tennis" and len(h_arr) >= 1 and len(a_arr) >= 1:
        # AiScore tennis: mảng phần tử là từng set
        sets_won_h = 0
        sets_won_a = 0
        for i in range(min(5, len(h_arr), len(a_arr))):
            sh, sa = _safe_int(h_arr[i]), _safe_int(a_arr[i])
            if sh is not None or sa is not None:
                sets.append([sh, sa])
                if (sh or 0) > (sa or 0) and (sh or 0) >= 6:
                    sets_won_h += 1
                elif (sa or 0) > (sh or 0) and (sa or 0) >= 6:
                    sets_won_a += 1
        home_sc = _safe_int(res_m.get("homeScore")) if res_m.get("homeScore") is not None else sets_won_h
        away_sc = _safe_int(res_m.get("awayScore")) if res_m.get("awayScore") is not None else sets_won_a
        srv = _safe_int(res_m.get("serve") or res_m.get("serving"))
        if srv == 1:
            server = "home"
        elif srv == 2:
            server = "away"
        if isinstance(res_m.get("gamePoints"), list) and len(res_m["gamePoints"]) == 2:
            game_points = [str(res_m["gamePoints"][0]), str(res_m["gamePoints"][1])]

    is_ft = ms in {3, 4, 8} or st_id in {8, 9, 10, 11, 12, 13, 100}
    is_ht = (cat == "football" and st_id == 3)
    match_ts = _safe_int(res_m.get("matchTime")) or 0
    not_started_by_time = match_ts > 0 and match_ts > int(time.time()) + 120
    minute = _safe_int(res_m.get("minute") or res_m.get("elapsed"))
    if is_ft:
        norm_status, label = "FT", "Kết thúc"
    elif is_ht:
        norm_status, label = "HT", "HT"
    elif not_started_by_time or (ms in {0, 1} and not (home_sc or away_sc)):
        norm_status, label = "NS", "Sắp đá"
        home_sc, away_sc = None, None
        periods, sets, game_points = [], [], []
        ht_str = ""
    elif ms == 2 or (is_live and not not_started_by_time):
        norm_status = "LIVE"
        if cat == "tennis":
            label = f"SET {max(1, len(sets))}"
        elif cat == "basketball":
            q_num = max(1, min(4, sum(1 for p in periods if (p[0] or 0) + (p[1] or 0) > 0)))
            label = f"Q{q_num}"
        elif minute is not None and minute > 0:
            label = f"{minute}'"
        else:
            label = "LIVE"
    else:
        norm_status, label = "NS", "Sắp đá"

    return {
        "status": norm_status,
        "status_label": label,
        "home_score": home_sc,
        "away_score": away_sc,
        "ht_score": ht_str,
        "minute": minute,
        "clock": f"{minute}'" if (minute is not None and cat == "football" and not is_ht and not is_ft) else "",
        "periods": periods,
        "sets": sets,
        "game_points": game_points,
        "server": server,
    }


def _match_score_key(home: str, away: str) -> str:
    h = plain(home or "")
    a = plain(away or "")
    return f"{h}__{a}" if a else h


def build_live_scores_payload(all_matches: list[dict], extra_finished: list[dict] | None = None) -> dict:
    """Xây dựng payload live_scores.json nhẹ cho MPV Studio (tự động cập nhật & ẩn FT sau 60s)."""
    now_ts = int(time.time())
    by_id: dict[str, dict] = {}
    by_key: dict[str, dict] = {}
    items: list[dict] = []

    def push_record(m: dict, force_ft: bool = False) -> None:
        sc = dict(m.get("score_info") or {})
        home = (m.get("home") or "").strip()
        away = (m.get("away") or "").strip()
        if not home:
            return
        cat = sport_category(m.get("sport") or "football")
        status = sc.get("status") or ("FT" if force_ft or is_match_finished(m) else ("LIVE" if is_match_live(m) else "NS"))
        if force_ft or is_match_finished(m):
            status = "FT"
        status_label = sc.get("status_label") or ("Kết thúc" if status == "FT" else ("LIVE" if status == "LIVE" else "Sắp đá"))
        rec = {
            "id": str(m.get("id") or ""),
            "source": m.get("source") or "",
            "sport": cat,
            "league": (m.get("raw_league") or m.get("league") or "").strip(),
            "home": home,
            "away": away,
            "home_logo": (m.get("home_logo") or "").strip(),
            "away_logo": (m.get("away_logo") or "").strip(),
            "time_str": (m.get("time_str") or "").strip(),
            "ts": int(m.get("ts") or 0),
            "status": status,
            "status_label": status_label,
            "home_score": sc.get("home_score"),
            "away_score": sc.get("away_score"),
            "ht_score": sc.get("ht_score") or "",
            "minute": sc.get("minute"),
            "clock": sc.get("clock") or "",
            "periods": sc.get("periods") or [],
            "sets": sc.get("sets") or [],
            "game_points": sc.get("game_points") or [],
            "server": sc.get("server") or "",
            "finished_at": now_ts if status == "FT" else 0,
            "updated_at": now_ts,
        }
        key = _match_score_key(home, away)
        prev = by_key.get(key)
        # Ưu tiên bản ghi có tỷ số thực tế, chi tiết set/quarter, và thứ tự nguồn: XoiLac86 > GioVang > Antlive/ChuoiChien
        def _rank(r: dict) -> tuple[int, int, int, int]:
            has_sc = 1 if (r.get("home_score") is not None and r.get("away_score") is not None) else 0
            has_detail = 1 if (r.get("periods") or r.get("sets") or r.get("clock")) else 0
            live_rank = 2 if r.get("status") in {"LIVE", "HT"} else (1 if r.get("status") == "FT" else 0)
            src_rank = {"XoiLac86": 3, "GioVang": 2, "Antlive": 1, "ChuoiChien": 1}.get(r.get("source") or "", 0)
            return (has_sc, has_detail, src_rank, live_rank)
        if prev is None or _rank(rec) >= _rank(prev):
            by_key[key] = rec
            if rec["id"]:
                by_id[rec["id"]] = rec

    for m in all_matches:
        push_record(m, force_ft=False)
    for fm in extra_finished or []:
        push_record(fm, force_ft=True)

    items = list(by_key.values())
    return {
        "updated_at": now_ts,
        "updated_vn": format_vn_time_ts(now_ts),
        "count": len(items),
        "by_id": by_id,
        "by_key": by_key,
    }


def _save_live_scores(payload: dict, out_path: Path, drive_out_raw: str = "") -> None:
    scores_local = out_path.with_name("live_scores.json")
    try:
        scores_local.parent.mkdir(parents=True, exist_ok=True)
        scores_local.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        print(f"Da luu file ty so live tai: {scores_local} ({payload.get('count', 0)} tran)")
    except Exception as exc:
        print(f"[Canh bao] Khong ghi duoc live_scores.json ({scores_local}): {exc}")

    if drive_out_raw:
        drive_scores = Path(drive_out_raw).with_name("live_scores.json")
        if drive_scores.parent.exists() and drive_scores.resolve() != scores_local.resolve():
            try:
                drive_scores.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                print(f"Da dong bo live_scores.json len Google Drive: {drive_scores}")
            except Exception as exc:
                print(f"[Canh bao] Khong ghi de duoc live_scores.json tren Drive ({drive_scores}): {exc}")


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
        lg_name = (league.get("name") or "").strip()
        lg_country = (league.get("country") or "").strip()
        if (
            lg_country
            and lg_country.lower() not in {"world", "international", "europe"}
            and lg_country.lower() not in lg_name.lower()
        ):
            raw_lg_full = f"{lg_country} {lg_name}".strip()
        else:
            raw_lg_full = lg_name
        vn_time, ts = format_vn_time_iso(m.get("matchTime") or "")

        results.append(
            {
                "source": "ChuoiChien",
                "id": str(m.get("externalId") or m.get("_id") or ""),
                "sport": m.get("sport") or "football",
                "league": normalize_league_name(
                    m.get("sport") or "football", raw_lg_full
                ),
                "raw_league": raw_lg_full,
                "home": (home.get("name") or "Home").strip(),
                "away": (away.get("name") or "Away").strip(),
                "home_logo": (home.get("logo") or "").strip(),
                "away_logo": (away.get("logo") or "").strip(),
                "logo": (home.get("logo") or away.get("logo") or league.get("logo") or "").strip(),
                "live": live,
                "time_str": vn_time,
                "ts": ts,
                "score_info": _extract_chuoichien_score(m, status),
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
            "raw_league": (league.get("title") or "").strip(),
            "home": (home.get("name") or "Home").strip(),
            "away": (away.get("name") or "Away").strip(),
            "home_logo": (home.get("logo") or "").strip(),
            "away_logo": (away.get("logo") or "").strip(),
            "logo": (home.get("logo") or away.get("logo") or league.get("icon") or "").strip(),
            "live": is_live,
            "time_str": format_vn_time_ts(ts),
            "ts": ts,
            "score_info": _extract_giovang_score(item, data, str(data.get("status_code") or item.get("status_code") or ""), is_live),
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


def _fmt_mmss(sec: int | None) -> str:
    if sec is None or sec < 0:
        return ""
    m, s = divmod(int(sec), 60)
    return f"{m:02d}:{s:02d}"


def _fetch_xoilac_detail_live(html: str, site_url: str, proxy_url: str = "") -> dict[str, dict]:
    """Lấy tỷ số, đồng hồ, hiệp/set, điểm game & người giao bóng trực tiếp từ API detail_live của Xôi Lạc."""
    m = re.search(r"var\s+sport_data\s*=\s*(\{.*?\});", html, re.S)
    apis: dict[str, str] = {
        "football": "https://fb-api.sportliveapiz.com/football",
        "basketball": "https://bkb.sportflowlivez.com/basketball",
        "tennis": "https://tn.sportflowlivez.com/tennis",
    }
    if m:
        try:
            sd = json.loads(m.group(1))
            for sp_name, obj in sd.items():
                if isinstance(obj, dict) and obj.get("api") and sp_name in ("football", "basketball", "tennis", "volleyball"):
                    apis[sp_name] = str(obj["api"]).rstrip("/")
        except Exception:
            pass

    hdrs = {"Referer": f"{site_url}/", "Accept": "application/json"}
    out: dict[str, dict] = {}

    for sp_name, base_url in apis.items():
        try:
            raw = http_get(f"{base_url}/match/detail_live", headers=hdrs, timeout=8, proxy_url=proxy_url)
            payload = json.loads(raw)
            rows = payload.get("results") or []
        except Exception:
            continue

        for row in rows:
            if not isinstance(row, dict):
                continue
            fid = str(row.get("id") or "").strip()
            sc = row.get("score")
            if not fid or not isinstance(sc, list) or len(sc) < 3:
                continue

            st_id = _safe_int(sc[1]) or 0

            if sp_name == "tennis" and len(sc) >= 4 and isinstance(sc[3], dict):
                obj = sc[3]
                srv_num = _safe_int(sc[2]) or 0
                server = "home" if srv_num == 1 else ("away" if srv_num == 2 else "")
                ft = obj.get("ft") if isinstance(obj.get("ft"), list) and len(obj["ft"]) >= 2 else [0, 0]
                sets: list[list[int | None]] = []
                for pk in ("p1", "p2", "p3", "p4", "p5"):
                    pv = obj.get(pk)
                    if isinstance(pv, list) and len(pv) >= 2:
                        sets.append([_safe_int(pv[0]), _safe_int(pv[1])])
                pt = obj.get("pt") if isinstance(obj.get("pt"), list) and len(obj["pt"]) >= 2 else []
                game_pts = [str(pt[0]), str(pt[1])] if pt else []
                is_ft = st_id in {100, 10, 11, 12, 13}
                if is_ft:
                    norm_st, lbl = "FT", "Kết thúc"
                elif 51 <= st_id <= 55:
                    norm_st, lbl = "LIVE", f"SET {st_id - 50}"
                elif st_id >= 2:
                    norm_st, lbl = "LIVE", f"SET {max(1, len(sets))}"
                else:
                    norm_st, lbl = "NS", "Sắp đá"
                out[fid] = {
                    "status": norm_st,
                    "status_label": lbl,
                    "home_score": _safe_int(ft[0]),
                    "away_score": _safe_int(ft[1]),
                    "ht_score": "",
                    "minute": None,
                    "clock": "",
                    "periods": [],
                    "sets": sets,
                    "game_points": game_pts,
                    "server": server,
                }

            elif sp_name == "basketball" and len(sc) >= 5 and isinstance(sc[3], list) and isinstance(sc[4], list):
                rem_sec = _safe_int(sc[2])
                h_arr, a_arr = sc[3], sc[4]
                periods: list[list[int | None]] = []
                for i in range(min(4, len(h_arr), len(a_arr))):
                    periods.append([_safe_int(h_arr[i]), _safe_int(a_arr[i])])
                home_sc = sum(_safe_int(x) or 0 for x in h_arr)
                away_sc = sum(_safe_int(x) or 0 for x in a_arr)
                is_ft = st_id in {10, 11, 12, 13, 100}
                q_map = {2: "Q1", 4: "Q2", 6: "Q3", 8: "Q4", 9: "OT"}
                clock_str = _fmt_mmss(rem_sec) if (rem_sec is not None and not is_ft) else ""
                if is_ft:
                    norm_st, lbl = "FT", "Kết thúc"
                elif st_id in q_map:
                    q_lbl = q_map[st_id]
                    norm_st, lbl = "LIVE", (f"{q_lbl} • {clock_str}" if clock_str else q_lbl)
                elif st_id in {3, 5, 7}:
                    norm_st, lbl = "HT", "HT"
                elif st_id >= 2:
                    norm_st, lbl = "LIVE", (f"Q4 • {clock_str}" if clock_str else "LIVE")
                else:
                    norm_st, lbl = "NS", "Sắp đá"
                out[fid] = {
                    "status": norm_st,
                    "status_label": lbl,
                    "home_score": home_sc,
                    "away_score": away_sc,
                    "ht_score": "",
                    "minute": None,
                    "clock": clock_str,
                    "periods": periods,
                    "sets": [],
                    "game_points": [],
                    "server": "",
                }

            elif sp_name == "football" and len(sc) >= 4 and isinstance(sc[2], list) and isinstance(sc[3], list):
                h_arr, a_arr = sc[2], sc[3]
                home_sc = _safe_int(h_arr[0]) if h_arr else None
                away_sc = _safe_int(a_arr[0]) if a_arr else None
                hh = _safe_int(h_arr[1]) if len(h_arr) >= 2 else None
                ha = _safe_int(a_arr[1]) if len(a_arr) >= 2 else None
                ht_str = f"{hh}-{ha}" if (hh is not None and ha is not None) else ""
                kick_ts = _safe_int(sc[4]) if len(sc) >= 5 else None
                now_sec = int(time.time())
                minute: int | None = None
                clock_str = ""
                is_ft = st_id in {8, 9, 10, 11, 12, 13, 100}
                is_ht = st_id == 3
                if is_ft:
                    norm_st, lbl = "FT", "Kết thúc"
                elif is_ht:
                    norm_st, lbl = "HT", "HT"
                elif st_id in {2, 4, 5, 6, 7}:
                    norm_st = "LIVE"
                    if kick_ts and kick_ts > 1_000_000_000 and now_sec >= kick_ts:
                        elapsed_min = int((now_sec - kick_ts) // 60)
                        if st_id == 2:
                            minute = elapsed_min + 1
                            clock_str = f"45+{minute - 45}'" if minute > 45 else f"{minute}'"
                        elif st_id == 4:
                            minute = elapsed_min + 46
                            clock_str = f"90+{minute - 90}'" if minute > 90 else f"{minute}'"
                        elif st_id == 5:
                            minute = elapsed_min + 91
                            clock_str = f"{minute}'"
                        elif st_id == 6:
                            minute = elapsed_min + 106
                            clock_str = f"{minute}'"
                    lbl = clock_str or {2: "H1", 4: "H2", 5: "HP1", 6: "HP2", 7: "PEN"}.get(st_id, "LIVE")
                else:
                    norm_st, lbl = "NS", "Sắp đá"
                out[fid] = {
                    "status": norm_st,
                    "status_label": lbl,
                    "home_score": home_sc,
                    "away_score": away_sc,
                    "ht_score": ht_str,
                    "minute": minute,
                    "clock": clock_str,
                    "periods": [],
                    "sets": [],
                    "game_points": [],
                    "server": "",
                }
    return out


def fetch_xoilac(
    site_url: str, quality_mode: str, live_only: bool, proxy_url: str = ""
) -> list[dict]:
    site_url = resolve_final_origin(site_url, proxy_url=proxy_url)
    html = http_get(site_url, timeout=15, proxy_url=proxy_url)
    grid_pos = html.find('id="grid-matches"')
    if grid_pos == -1:
        grid_pos = html.find('class="grid-matches"')
    if grid_pos == -1:
        return []
    grid_html = html[grid_pos:]

    # Hỗ trợ cả layout mới (grid-matches__item) lẫn layout cũ (main-grid-match)
    if 'class="grid-matches__item' in grid_html:
        blocks = re.split(r'(?=<div\s+class="grid-matches__item\b)', grid_html)
        card_marker = 'class="grid-matches__item'
    else:
        blocks = re.split(r'(?=<div\s+class="main-grid-match\b)', grid_html)
        card_marker = 'class="main-grid-match'
    candidates = []

    for blk in blocks:
        if card_marker not in blk:
            continue
        m_fid = re.search(r'data-fid=["\']?([^"\'\s>]+)', blk)
        m_league = re.search(r'data-league=["\']([^"\']*)["\']', blk)
        m_sport = re.search(r'data-sport=["\']?([^"\'\s>]+)', blk)
        m_status = re.search(r'data-status=["\']?([^"\'\s>]+)', blk)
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

        league_name = m_league.group(1).strip() if m_league else ""
        if not league_name:
            m_lg_span = re.search(
                r'class="grid-match__league"[^>]*>.*?<span[^>]*>(.*?)</span>', blk, re.S
            )
            if m_lg_span:
                league_name = re.sub(r"<[^>]+>", "", m_lg_span.group(1)).strip()

        m_home_name = re.search(r'class="[^"]*grid-match__team--home-name[^"]*"[^>]*>(.*?)</div>', blk, re.S)
        m_away_name = re.search(r'class="[^"]*grid-match__team--away-name[^"]*"[^>]*>(.*?)</div>', blk, re.S)
        if m_home_name and m_away_name:
            home_name = re.sub(r"<[^>]+>", "", m_home_name.group(1)).strip() or "Home"
            away_name = re.sub(r"<[^>]+>", "", m_away_name.group(1)).strip() or "Away"
        else:
            team_names = re.findall(r'<div class="team-name-group">\s*<p>(.*?)</p>', blk, re.S)
            home_name = re.sub(r"<[^>]+>", "", team_names[0]).strip() if len(team_names) >= 1 else "Home"
            away_name = re.sub(r"<[^>]+>", "", team_names[1]).strip() if len(team_names) >= 2 else "Away"

        # Ưu tiên lấy logo trong vùng grid-match__body để không dính logo giải/H2H
        body_pos = blk.find('class="grid-match__body"')
        footer_pos = blk.find('class="grid-match-item__footer', body_pos if body_pos != -1 else 0)
        body_html = blk[body_pos:footer_pos] if (body_pos != -1 and footer_pos != -1) else (blk[body_pos:] if body_pos != -1 else blk)

        m_home_logo = re.search(r"team-logo-group-home-logo[^>]*>.*?src=['\"]([^'\"]+)['\"]", body_html, re.S)
        m_away_logo = re.search(r"team-logo-group-away-logo[^>]*>.*?src=['\"]([^'\"]+)['\"]", body_html, re.S)
        if not m_home_logo:
            m_home_logo = re.search(r"src=['\"]([^'\"]+)['\"]\s+[^>]*class=['\"]lazy team-logo-0['\"]", body_html)
        if not m_away_logo:
            m_away_logo = re.search(r"src=['\"]([^'\"]+)['\"]\s+[^>]*class=['\"]lazy team-logo-1['\"]", body_html)
        if not m_home_logo:
            m_home_logo = re.search(r"class=['\"]lazy team-logo-0['\"][^>]*\s+src=['\"]([^'\"]+)['\"]", body_html)
        if not m_away_logo:
            m_away_logo = re.search(r"class=['\"]lazy team-logo-1['\"][^>]*\s+src=['\"]([^'\"]+)['\"]", body_html)
        imgts_logos = re.findall(r"src=['\"](https?://imgts\.[^'\"]+)['\"]", body_html)
        home_logo = m_home_logo.group(1).strip() if m_home_logo else (imgts_logos[0].strip() if len(imgts_logos) >= 1 else "")
        away_logo = m_away_logo.group(1).strip() if m_away_logo else (imgts_logos[1].strip() if len(imgts_logos) >= 2 else "")
        logo = home_logo or away_logo

        m_date = re.search(r'class="grid-match__date[^"]*">\s*<span>(.*?)</span>', blk, re.S)
        if not m_date:
            m_date = re.search(r'class="grid-match__date[^"]*">\s*([^<]+)', blk, re.S)
        time_raw = m_date.group(1).strip() if m_date else ""
        time_str = time_raw.replace(" - ", " ")

        candidates.append(
            {
                "fid": m_fid.group(1) if m_fid else "",
                "sport": m_sport.group(1) if m_sport else "football",
                "league": league_name,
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
    live_scores_map = _fetch_xoilac_detail_live(html, site_url, proxy_url=proxy_url)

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
                "raw_league": (r.get("league") or "").strip(),
                "home": r["home"],
                "away": r["away"],
                "home_logo": r.get("home_logo", ""),
                "away_logo": r.get("away_logo", ""),
                "logo": r["logo"],
                "live": r["live"],
                "time_str": r["time_str"],
                "ts": parse_vn_time_to_ts(r["time_str"]),
                "score_info": live_scores_map.get(r["fid"]) or {},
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
                "raw_league": (raw_league or "").strip(),
                "home": home_name,
                "away": away_name,
                "home_logo": home_logo,
                "away_logo": away_logo,
                "logo": logo,
                "live": room_live,
                "time_str": format_vn_time_ts(ts),
                "ts": ts,
                "score_info": _extract_antlive_score(((linked_match.get("result") or {}).get("match") or {}) if linked_match else {}, sport, room_live),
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
                    "raw_league": (raw_league or "").strip(),
                    "home": home_name,
                    "away": away_name,
                    "home_logo": home_logo,
                    "away_logo": away_logo,
                    "logo": logo,
                    "live": is_live,
                    "time_str": format_vn_time_ts(ts),
                    "ts": ts,
                    "score_info": _extract_antlive_score(res_m, sport, is_live),
                    "referer": f"{site_url}/",
                    "streams": picked,
                }
            )

    return results


# ---------------------------------------------------------------------------
# Nguồn 5: Hội Quán TV (tự theo redirect sang domain mới, vd hoiquantv.xyz)
# ---------------------------------------------------------------------------
def fetch_hoiquan(site_url: str, quality_mode: str, live_only: bool) -> list[dict]:
    import requests  # type: ignore

    site_url = resolve_final_origin(site_url)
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
                "raw_league": (raw_league or "").strip(),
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


# ---------------------------------------------------------------------------
# Nguồn 6: BTV (bonghub.vip — dữ liệu Next.js RSC nhúng sẵn .m3u8 & logo)
# ---------------------------------------------------------------------------
BTV_SPORT_MAP = {
    1: "football",
    2: "basketball",
    3: "tennis",
    4: "volleyball",
}


def _extract_btv_rsc_matches(html: str) -> list[dict]:
    """Giải mã các mảng self.__next_f.push(...) để lấy object trận đấu có videos."""
    chunks = re.findall(r'self\.__next_f\.push\(\[1,"((?:\\.|[^"\\])*)"\]\)', html)
    decoded: list[str] = []
    for c in chunks:
        try:
            decoded.append(json.loads(f'"{c}"'))
        except Exception:
            pass
    joined = "".join(decoded)
    items: list[dict] = []
    for m in re.finditer(r'\{[^{}]*"homeTeamName"[^{}]*"videos":\[[^\]]*\][^{}]*\}', joined):
        try:
            obj = json.loads(m.group(0))
            if isinstance(obj, dict):
                items.append(obj)
        except Exception:
            pass
    return items


def fetch_btv(
    site_url: str, quality_mode: str, live_only: bool
) -> list[dict]:
    base = site_url.rstrip("/")
    seen: dict[str, dict] = {}
    headers = {
        "Referer": f"{base}/",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "vi-VN,vi;q=0.9,en-US;q=0.8,en;q=0.7",
    }
    for i, path in enumerate(("/onlive", "/match", "/")):
        if i > 0:
            time.sleep(0.5)
        url = f"{base}{path}"
        try:
            html = http_get(url, headers=headers, timeout=20)
        except Exception as exc:
            print(f"  -> [BTV] Loi tai {path}: {str(exc)[:80]}")
            continue
        for obj in _extract_btv_rsc_matches(html):
            oid = str(obj.get("id") or "").strip()
            if not oid:
                continue
            prev = seen.get(oid)
            if not prev or (not prev.get("videos") and obj.get("videos")):
                seen[oid] = obj

    results: list[dict] = []
    for obj in seen.values():
        try:
            st = int(obj.get("matchStatus") or 0)
        except Exception:
            st = 0
        # 8..13 là đã kết thúc / hoãn / hủy
        if st in {8, 9, 10, 11, 12, 13}:
            continue
        is_live = st in {2, 3, 4, 5, 6, 7}
        if live_only and not is_live:
            continue

        videos = obj.get("videos") or []
        raw_streams: list[tuple[str, str, str]] = []
        seen_urls: set[str] = set()
        for idx, v in enumerate(videos):
            if not isinstance(v, dict):
                continue
            u = (v.get("url") or "").strip()
            if not u.startswith("http") or u in seen_urls:
                continue
            if ".m3u8" not in u.lower() and ".flv" not in u.lower():
                continue
            seen_urls.add(u)
            key = (v.get("key") or "").strip()
            if not key or key.lower() == "default":
                lbl = "HD" if ".m3u8" in u.lower() else f"SV{idx + 1}"
            else:
                lbl = key
            raw_streams.append(("BTV", lbl, u))

        picked = select_streams(raw_streams, quality_mode)
        if not picked:
            continue

        try:
            ts = int(obj.get("matchTimeUnix") or 0)
        except Exception:
            ts = 0
        time_str = format_vn_time_ts(ts) if ts > 0 else ""

        try:
            mtype = int(obj.get("matchType") or 1)
        except Exception:
            mtype = 1
        sport = BTV_SPORT_MAP.get(mtype, "football")

        home_name = (obj.get("homeTeamName") or "Home").strip()
        away_name = (obj.get("awayTeamName") or "Away").strip()
        home_logo = (obj.get("homeTeamLogo") or "").strip()
        away_logo = (obj.get("awayTeamLogo") or "").strip()
        league_raw = (obj.get("matchName") or obj.get("matchShortName") or "").strip()
        logo = home_logo or away_logo or (obj.get("leagueLogo") or "").strip()

        results.append(
            {
                "source": "BTV",
                "id": str(obj.get("id") or ""),
                "sport": sport,
                "league": normalize_league_name(sport, league_raw),
                "raw_league": league_raw,
                "home": home_name,
                "away": away_name,
                "home_logo": home_logo,
                "away_logo": away_logo,
                "logo": logo,
                "live": is_live,
                "time_str": time_str,
                "ts": ts,
                "referer": f"{base}/",
                "streams": picked,
            }
        )
    return results


# ---------------------------------------------------------------------------
# Nguồn 7: TFIX (tflix.su — JSON API /api/public + kpores.ru HLS 1080p)
# ---------------------------------------------------------------------------
def _map_tfix_sport(raw_sport: str) -> str:
    s = (raw_sport or "").strip().lower()
    if s in ("football", "soccer"):
        return "football"
    if s in ("nba", "basketball", "wnba"):
        return "basketball"
    if s in ("nfl", "american football"):
        return "nfl"
    return s or "other"


def fetch_tfix(
    site_url: str, quality_mode: str, live_only: bool
) -> list[dict]:
    base = site_url.rstrip("/")
    headers = {"Referer": f"{base}/", "Accept": "application/json"}
    data = http_get_json(f"{base}/api/public?scope=home", headers=headers, timeout=20)
    events = data.get("events") or []
    now = time.time()

    candidates: list[tuple[dict, int, str, bool]] = []
    for ev in events:
        if not isinstance(ev, dict):
            continue
        if not ev.get("channels") or not ev.get("watch_url"):
            continue
        if (ev.get("status") or "").lower() in ("finished", "ended", "cancelled", "postponed"):
            continue
        vn_time, ts = format_vn_time_iso(ev.get("starts_at") or "")
        if not ts:
            continue
        # Chỉ lấy trận đang diễn ra (-3h) hoặc sắp đá trong 48h tới
        ev_live = (ev.get("status") or "").lower() == "live"
        if not ev_live and (ts < now - 3 * 3600 or ts > now + 48 * 3600):
            continue
        is_live = ev_live or ts <= now
        if live_only and not is_live:
            continue
        candidates.append((ev, ts, vn_time, is_live))

    if not candidates:
        return []

    def _fetch_watch_channels(item: tuple[dict, int, str, bool]) -> tuple[dict, int, str, bool, list[dict]]:
        ev, ts, vn_time, is_live = item
        watch_url = f"{base}{ev['watch_url']}"
        try:
            html = http_get(watch_url, headers={"Referer": f"{base}/"}, timeout=15)
            m = re.search(r'id="public-bootstrap"[^>]*>(.*?)</script>', html, re.S)
            if not m:
                return ev, ts, vn_time, is_live, []
            boot = json.loads(m.group(1))
            evs = boot.get("events") or []
            chs = (evs[0].get("channels") or []) if evs else []
            return ev, ts, vn_time, is_live, chs
        except Exception:
            return ev, ts, vn_time, is_live, []

    watch_rows: list[tuple[dict, int, str, bool, list[dict]]] = []
    with ThreadPoolExecutor(max_workers=10) as pool:
        for row in pool.map(_fetch_watch_channels, candidates):
            if row[4]:
                watch_rows.append(row)

    # Giải mã các kênh AQ ClearKey (/player/...) duy nhất để lấy DASH .mpd + ClearKey
    unique_players: set[str] = set()
    for _, _, _, _, chs in watch_rows:
        for c in chs:
            eu = (c.get("embed_url") or "").strip()
            if eu.startswith("/player/"):
                unique_players.add(eu)

    def _resolve_aq(eu: str) -> tuple[str, str, str]:
        player_url = f"{base}{eu}"
        try:
            html = http_get(player_url, headers={"Referer": f"{base}/"}, timeout=6, retries=1)
            m_auth = re.search(r'PLAYBACK_AUTHORIZATION="([^"]+)"', html)
            m_api = re.search(r'CHANNEL_API="([^"]+)"', html)
            if not m_auth or not m_api:
                return eu, "", ""
            data = http_get_json(
                f"{base}{m_api.group(1)}",
                headers={
                    "Referer": player_url,
                    "X-TFLIX-Playback": m_auth.group(1),
                    "Accept": "application/json",
                },
                timeout=6,
                retries=1,
            )
            src = (data.get("url") or "").strip()
            ck = (data.get("clearKey") or "").strip()
            if src.startswith("http"):
                return eu, src, ck
        except Exception:
            pass
        return eu, "", ""

    aq_map: dict[str, tuple[str, str]] = {}
    if unique_players:
        sorted_players = sorted(unique_players)
        # Thử trước 1 kênh AQ: nếu /player/ bị timeout/chặn thì bỏ qua nhanh,
        # vẫn giữ đầy đủ các link kpores.ru/embed/... để không làm treo cả lượt quét.
        first_eu, first_src, first_ck = _resolve_aq(sorted_players[0])
        if first_src:
            aq_map[first_eu] = (first_src, first_ck)
            remaining = sorted_players[1:]
            if remaining:
                aq_deadline = time.time() + 25
                with ThreadPoolExecutor(max_workers=8) as pool:
                    futures = [pool.submit(_resolve_aq, eu) for eu in remaining]
                    for fut in as_completed(futures):
                        if time.time() > aq_deadline:
                            break
                        try:
                            eu, src, ck = fut.result(timeout=1)
                            if src:
                                aq_map[eu] = (src, ck)
                        except Exception:
                            pass
        else:
            print("  -> [TFIX] /player/ AQ khong phan hoi, bo qua nhanh (giu link embed kpores).")

    def _q_rank(label: str, is_aq: bool) -> int:
        u = label.upper()
        if is_aq and ("1080" in u or "UHD" in u or "4K" in u or "FHD" in u):
            return 0
        if is_aq and "720" in u:
            return 1
        if is_aq:
            return 2
        if "1080" in u or "UHD" in u or "4K" in u or "FHD" in u:
            return 3
        return 4

    def _abs_logo(raw: str) -> str:
        u = (raw or "").strip()
        if not u:
            return ""
        if u.startswith("http"):
            return u
        return f"{base}{u if u.startswith('/') else '/' + u}"

    results: list[dict] = []
    for ev, ts, vn_time, is_live, chs in watch_rows:
        candidates_streams: list[tuple[int, str, str, str]] = []
        drm_keys: dict[str, str] = {}
        seen_urls: set[str] = set()
        ref = f"{base}/"
        for c in chs:
            eu = (c.get("embed_url") or "").strip()
            ch_name = (c.get("name") or "TFIX").strip()
            q = (c.get("quality") or "HD").strip().upper()
            lbl = q if q else "HD"

            if eu.startswith("/player/") and eu in aq_map:
                src, ck = aq_map[eu]
                if src in seen_urls:
                    continue
                seen_urls.add(src)
                if ck:
                    drm_keys[src] = ck
                candidates_streams.append((_q_rank(lbl, True), ch_name, lbl, src))
            elif eu.startswith("http") and "/embed/" in eu:
                if eu in seen_urls:
                    continue
                seen_urls.add(eu)
                parts = urllib.parse.urlsplit(eu)
                if parts.scheme and parts.netloc:
                    ref = f"{parts.scheme}://{parts.netloc}/"
                # Lưu link kpores.ru/embed/... ổn định (tránh token khóa IP VPS -> 403 trên máy xem)
                candidates_streams.append((_q_rank(lbl, False), ch_name, lbl, eu))

        # Ưu tiên chất lượng cao nhất lên đầu (AQ ClearKey 1080p -> 720p -> HD -> HLS)
        candidates_streams.sort(key=lambda x: x[0])
        raw_streams: list[tuple[str, str, str]] = [(n, l, u) for _, n, l, u in candidates_streams]
        picked = select_streams(raw_streams, quality_mode)
        if not picked:
            continue

        sport = _map_tfix_sport(ev.get("sport") or "")
        raw_lg = (ev.get("competition") or ev.get("sport") or "").strip()
        home_logo = _abs_logo(ev.get("home_logo") or "")
        away_logo = _abs_logo(ev.get("away_logo") or "")
        logo = home_logo or away_logo or _abs_logo(ev.get("competition_logo") or "")

        results.append(
            {
                "source": "TFIX",
                "id": str(ev.get("id") or ""),
                "sport": sport,
                "league": normalize_league_name(sport, raw_lg),
                "raw_league": raw_lg,
                "home": (ev.get("home_name") or "Home").strip(),
                "away": (ev.get("away_name") or "Away").strip(),
                "home_logo": home_logo,
                "away_logo": away_logo,
                "logo": logo,
                "live": is_live,
                "time_str": vn_time,
                "ts": ts,
                "referer": ref,
                "streams": picked,
                "drm_keys": drm_keys,
            }
        )
    return results


def load_pc_extra_matches(extra_file: Path, live_only: bool, max_age_hours: float = 4.0) -> list[dict]:
    """Đọc các trận BTV + Antlive do PC đồng bộ lên qua pc_extra.json."""
    if not extra_file.exists():
        return []
    try:
        data = json.loads(extra_file.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"  -> [pc_extra] Loi doc file: {exc}")
        return []
    if not isinstance(data, dict):
        return []
    updated_at = float(data.get("updated_at") or 0)
    age_h = (time.time() - updated_at) / 3600.0 if updated_at > 0 else 999.0
    if age_h > max_age_hours:
        print(f"Dang bo qua pc_extra.json (da cu {age_h:.1f} gio > {max_age_hours:.0f} gio)")
        return []
    raw_items = data.get("matches") or []
    kept: list[dict] = []
    for m in raw_items:
        if not isinstance(m, dict) or not m.get("streams"):
            continue
        if is_match_finished(m):
            continue
        if live_only and not is_match_live(m):
            continue
        raw_lg = (m.get("raw_league") or "").strip()
        if raw_lg:
            m["league"] = normalize_league_name(m.get("sport") or "football", raw_lg)
        kept.append(m)
    print(f"Dang gop pc_extra.json ({age_h * 60:.0f} phut truoc): +{len(kept)} tran (BTV/Antlive)")
    return kept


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


_TEAM_NOISE_RE = re.compile(
    r"\b(?:fc|cf|sc|clb|cau lac bo|bong da|phu nu|nu|women|woman|womens|ladies|w|"
    r"united|utd|city|town|athletic|sporting|club|afc|ac|as|cd|sd|fk|sv|bk|"
    r"mien trung|mien nam|mien bac)\b"
)


_TEAM_WOMEN_RE = re.compile(
    r"(?:^\s*(?:phụ nữ|phu nu|nữ|nu|women'?s?|woman|ladies)\s+|\s+(?:phụ nữ|phu nu|nữ|nu|women'?s?|woman|ladies|w)\s*$|\(\s*(?:w|women|nữ|nu)\s*\))",
    re.I,
)


def _normalize_women_label(name: str) -> str:
    """Chuẩn hóa hậu tố/tiền tố đội nữ (W / Women / Phụ nữ / Nữ) về '... Nữ' thống nhất."""
    s = (name or "").strip()
    if not s:
        return s
    if not _TEAM_WOMEN_RE.search(s):
        return s
    cleaned = _TEAM_WOMEN_RE.sub(" ", s)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" -·,/")
    return f"{cleaned} Nữ" if cleaned else s


def _team_tokens(name: str) -> set[str]:
    t = plain(name or "")
    t = re.sub(r"\s+", " ", _TEAM_NOISE_RE.sub(" ", t)).strip()
    return {w for w in t.split() if len(w) >= 4}


def _team_compact(name: str) -> str:
    t = plain(name or "")
    t = re.sub(r"\s+", " ", _TEAM_NOISE_RE.sub(" ", t)).strip()
    return t.replace(" ", "")


def _tokens_match(a: set[str], b: set[str], ca: str = "", cb: str = "") -> bool:
    if ca and cb and len(ca) >= 6 and len(cb) >= 6:
        if ca == cb or ca in cb or cb in ca:
            return True
    if not a or not b:
        return False
    for wa in a:
        for wb in b:
            if wa == wb:
                return True
            if len(wa) >= 5 and len(wb) >= 5 and (wa in wb or wb in wa):
                return True
    # Bắt trường hợp viết dính/tách như "greenwings" vs "green wings"
    if ca and cb:
        for wa in a:
            if len(wa) >= 6 and wa in cb:
                return True
        for wb in b:
            if len(wb) >= 6 and wb in ca:
                return True
    return False


def _has_vn_diacritics(text: str) -> bool:
    # Bỏ qua chữ "Nữ" chuẩn hóa để không coi đội tiếng Anh có hậu tố "Nữ" là bản dịch máy
    cleaned = re.sub(r"\bNữ\b", "", text or "")
    return bool(re.search(r"[^\x00-\x7f]", cleaned))


def _canonical_score(m: dict) -> tuple[int, int, int]:
    """Điểm ưu tiên tên đội/giải tiếng Anh chuẩn để gộp các bản dịch máy (vd BTV)."""
    src_rank = {
        "TFIX": 0,
        "ChuoiChien": 1,
        "XoiLac86": 2,
        "Antlive": 3,
        "GioVang": 4,
        "HoiQuan": 5,
        "BTV": 6,
    }.get(m.get("source") or "", 5)
    vn_penalty = 1 if (
        _has_vn_diacritics(m.get("home") or "")
        or _has_vn_diacritics(m.get("away") or "")
        or _has_vn_diacritics(m.get("raw_league") or "")
    ) else 0
    return (vn_penalty, src_rank, len(m.get("home") or "") + len(m.get("away") or ""))


def _canonicalize_match_names(all_matches: list[dict]) -> None:
    """Chuẩn hóa tên đội & tên giải về tiếng Anh (giữ hậu tố 'Nữ' thống nhất cho tất cả các giải)."""
    # Bước 1: Chuẩn hóa W / Women / Ladies / Phụ nữ / Nữ -> "Nữ" trên mọi trận
    for m in all_matches:
        if m.get("home"):
            m["home"] = _normalize_women_label(m["home"])
        if m.get("away"):
            m["away"] = _normalize_women_label(m["away"])

    # Bước 2: Gộp tên đội/giải cho trận trùng (cùng nhóm, lệch <= 15p), trừ V-League
    active = [
        m for m in all_matches
        if not is_match_finished(m)
        and (m.get("league") or "") != "V-League"
        and (m.get("away") or "").strip()
    ]
    if len(active) < 2:
        return

    canon_pool = sorted(active, key=_canonical_score)
    meta: list[tuple[dict, str, int, set[str], set[str], str, str]] = []
    for m in canon_pool:
        grp = m["league"] if m["league"] in GROUP_RANK else GROUP_FOOTBALL_OTHER
        ts_val = m.get("ts") or parse_vn_time_to_ts(m.get("time_str") or "") or 0
        ht = _team_tokens(m.get("home") or "")
        at = _team_tokens(m.get("away") or "")
        hc = _team_compact(m.get("home") or "")
        ac = _team_compact(m.get("away") or "")
        if ht and at:
            meta.append((m, grp, ts_val, ht, at, hc, ac))

    renamed = 0
    for m, grp, ts_val, ht, at, hc, ac in meta:
        for c, c_grp, c_ts, c_ht, c_at, c_hc, c_ac in meta:
            if c is m or c_grp != grp:
                continue
            if _canonical_score(c) >= _canonical_score(m):
                continue
            if ts_val and c_ts and abs(ts_val - c_ts) > 900:
                continue
            if _tokens_match(ht, c_ht, hc, c_hc) and _tokens_match(at, c_at, ac, c_ac):
                m["home"] = c["home"]
                m["away"] = c["away"]
                if c.get("raw_league"):
                    m["raw_league"] = c["raw_league"]
                renamed += 1
                break
    if renamed:
        print(f"Chuan hoa ten tieng Anh (gop trung): {renamed} tran")


def build_m3u(all_matches: list[dict]) -> tuple[str, int, int, int]:
    _canonicalize_match_names(all_matches)
    entries: list[tuple[tuple[int, str, int, int], str]] = []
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
        raw_lg = sanitize_attr((m.get("raw_league") or "").strip())
        # Chuẩn hóa nhãn giải cho 5 tab cúp châu Âu / châu Á sang tiếng Anh gọn nhất (không đụng V-League)
        if main_group in (
            "UEFA Champions League",
            "UEFA Europa League",
            "UEFA Conference League",
            "AFC Champions League Elite",
            "AFC Champions League Two",
        ):
            raw_lg = main_group
        elif main_group == GROUP_AUSTRALIA:
            lg_plain = plain(raw_lg)
            if "cup" in lg_plain:
                raw_lg = "Australia Cup"
            elif (
                WOMEN_RE.search(lg_plain)
                or re.search(r"\bw ?league\b", lg_plain)
                or m.get("home", "").endswith(" Nữ")
                or m.get("away", "").endswith(" Nữ")
            ):
                raw_lg = "A-League Women"
            else:
                raw_lg = "A-League Men"
        # Hiển thị tên giải đấu trên góc trái thẻ cho mọi môn/nhóm (tránh lặp nếu trùng y hệt tên tab)
        plain_grp = plain(main_group)
        plain_lg = plain(raw_lg)
        if raw_lg and plain_lg and plain_lg != plain_grp:
            display_title = f"{raw_lg} | {match_title}"
            sort_lg = raw_lg.lower()
        else:
            display_title = match_title
            sort_lg = ""

        # Bóng rổ KHÔNG hiện ở tab Trực Tiếp (chỉ nằm trong tab Bóng Rổ)
        show_in_live = live and main_group != GROUP_BASKETBALL
        target_groups = [main_group] + ([GROUP_LIVE] if show_in_live else [])

        for grp in target_groups:
            for blv_name, label, stream_url in m["streams"]:
                if (grp, stream_url) in seen:
                    continue
                seen.add((grp, stream_url))
                channel_name = f"{prefix} | {display_title} [{m['source']} - {blv_name} - {label}]"
                drm_key = (m.get("drm_keys") or {}).get(stream_url, "")
                block_lines = [
                    (
                        f'#EXTINF:-1 tvg-id="{sanitize_attr(m["id"])}" '
                        f'tvg-name="{sanitize_attr(match_title)}" '
                        f'tvg-logo="{sanitize_attr(m["logo"])}" '
                        f'group-title="{sanitize_attr(grp)}",'
                        f"{channel_name}"
                    ),
                ]
                if drm_key:
                    block_lines.append("#KODIPROP:inputstream.adaptive.license_type=clearkey")
                    block_lines.append(f"#KODIPROP:inputstream.adaptive.license_key={drm_key}")
                block_lines.append(f'#EXTVLCOPT:http-referrer={m["referer"]}')
                block_lines.append(f"#EXTVLCOPT:http-user-agent={USER_AGENT}")
                block_lines.append(stream_url)
                block = "\n".join(block_lines)
                entries.append(((GROUP_RANK[grp], 0 if live else 1, ts_val, sort_lg), block))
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
    parser.add_argument("--btv", help="URL trang BTV (bonghub.vip)")
    parser.add_argument("--tfix", help="URL trang TFIX (tflix.su)")
    parser.add_argument("--quality", choices=["fhd", "all"], help="Chế độ link: fhd hoặc all")
    parser.add_argument("--live-only", action="store_true", help="Chỉ lấy trận đang LIVE")
    parser.add_argument(
        "--only-extra",
        action="store_true",
        help="Chỉ quét BTV + Antlive (trên PC) và xuất ra pc_extra.json",
    )
    parser.add_argument(
        "--skip-extra",
        action="store_true",
        help="Bỏ qua quét BTV + Antlive (trên VPS), chỉ quét 4 nguồn chính + gộp pc_extra.json",
    )
    parser.add_argument(
        "--extra-file",
        default=str(PC_EXTRA_FILE),
        help="Đường dẫn file pc_extra.json để xuất/gộp",
    )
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
        btv_url = normalize_site_url(args.btv or "", cfg.get("btv_url") or cfg.get("bty_url") or DEFAULT_CONFIG["btv_url"])
        tfix_url = normalize_site_url(args.tfix or "", cfg.get("tfix_url") or DEFAULT_CONFIG["tfix_url"])
        quality_mode = args.quality or cfg.get("quality") or "fhd"
        live_only = args.live_only
        out_path = Path(args.out)

    cfg["chuoichien_url"] = cc_url
    cfg["giovang_url"] = gv_url
    cfg["xoilac_url"] = xl_url
    cfg["antlive_url"] = al_url
    cfg["hoiquan_url"] = hq_url
    cfg["btv_url"] = btv_url if "btv_url" in locals() else cfg.get("btv_url", cfg.get("bty_url", DEFAULT_CONFIG["btv_url"]))
    cfg["tfix_url"] = tfix_url if "tfix_url" in locals() else cfg.get("tfix_url", DEFAULT_CONFIG["tfix_url"])
    cfg.pop("bty_url", None)
    cfg["quality"] = quality_mode
    save_config(cfg)

    manual_proxy = (args.proxy or cfg.get("proxy") or "").strip()
    warp_enabled = bool(cfg.get("warp_auto", True)) and not args.no_warp
    extra_path = Path(args.extra_file)
    btv_final_url = cfg["btv_url"]

    all_matches: list[dict] = []

    if args.only_extra:
        # Chế độ PC: chỉ quét 2 nguồn khó (BTV trực tiếp + Antlive qua WARP nếu cần)
        print(f"Dang quet BTV ({btv_final_url}) ...")
        try:
            items = None
            last_exc = None
            for attempt in range(1, 4):
                try:
                    items = fetch_btv(btv_final_url, quality_mode, live_only)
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
            print(f"  -> [Loi] Khong quet duoc BTV: {exc}")

        with warp_proxy_session(warp_enabled, manual_proxy) as active_proxy:
            print(f"Dang quet Antlive ({al_url}) ...")
            try:
                items = None
                last_exc = None
                for attempt in range(1, 4):
                    try:
                        items = fetch_antlive(al_url, quality_mode, live_only, proxy_url=active_proxy)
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
                print(f"  -> [Loi] Khong quet duoc Antlive: {exc}")

        payload = {
            "updated_at": int(time.time()),
            "updated_vn": format_vn_time_ts(int(time.time())),
            "matches": all_matches,
        }
        extra_path.parent.mkdir(parents=True, exist_ok=True)
        extra_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nDa xuat {len(all_matches)} tran (BTV + Antlive) tai: {extra_path}")

        scores_payload = build_live_scores_payload(all_matches)
        _save_live_scores(scores_payload, out_path, cfg.get("drive_out") or "")
        return

    # Chuối Chiên, Giờ Vàng, Hội Quán, TFIX (+ BTV nếu không bật --skip-extra)
    tfix_final_url = cfg["tfix_url"]
    direct_sources: list[tuple[str, object, str]] = [
        ("ChuoiChienTV", fetch_chuoichien, cc_url),
        ("GioVangTV", fetch_giovang, gv_url),
        ("HoiQuanTV", fetch_hoiquan, hq_url),
        ("TFIX", fetch_tfix, tfix_final_url),
    ]
    if not args.skip_extra:
        direct_sources.append(("BTV", fetch_btv, btv_final_url))
    for label, fn, url in direct_sources:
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

    # Xôi Lạc (+ Antlive nếu không bật --skip-extra)
    proxy_sources: list[tuple[str, object, str]] = [("XoiLac86", fetch_xoilac, xl_url)]
    if not args.skip_extra:
        proxy_sources.append(("Antlive", fetch_antlive, al_url))
    with warp_proxy_session(warp_enabled, manual_proxy) as active_proxy:
        for label, fn, url in proxy_sources:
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

    # Tự động gộp thêm các trận BTV + Antlive do PC đồng bộ lên (nếu có)
    if args.skip_extra:
        all_matches.extend(load_pc_extra_matches(extra_path, live_only))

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

    # Xuất thêm live_scores.json nhẹ cho MPV Studio (cập nhật tỷ số/thời gian & tự ẩn FT sau 60s)
    scores_payload = build_live_scores_payload(all_matches)
    _save_live_scores(scores_payload, out_path, drive_out_raw)

    mode_text = "FullHD (hoac 1 link du phong)" if quality_mode == "fhd" else "Tat ca link"
    print(f"\nChe do: {mode_text}")
    print(f"Tong ket: {channel_count} kenh | {match_count} tran | {league_count} nhom giai dau")
    print(f"Da luu file M3U tai: {out_path}")


if __name__ == "__main__":
    main()
