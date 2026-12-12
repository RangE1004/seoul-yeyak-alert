"""서울시 공공서비스예약 알림 수집기.

하는 일
1. 서울 열린데이터광장 통합 API(tvYeyakCOllect)에서 예약 서비스 전체를 받는다.
2. 지난번 상태(data/state.json)와 비교해서 이벤트를 찾는다.
   - NEW      : 새로 등록된 서비스
   - REOPEN   : 예약마감 -> 접수중 으로 바뀜 (취소분/재오픈)
   - SOON     : 접수 시작이 곧 다가옴 (subscriptions.json 의 remind_hours 기준)
3. subscriptions.json 의 조건(키워드/분류/구)에 맞는 이벤트만 디스코드 웹훅으로 보낸다.
4. 웹페이지용 docs/data.json 을 만든다.

환경변수
  SEOUL_API_KEY        서울 열린데이터광장 인증키 (없으면 sample 키로 5건만 조회)
  DISCORD_WEBHOOK_URL  알림을 보낼 디스코드 웹훅 주소 (없으면 화면에만 출력)
  FIXTURE              테스트용: API 대신 읽을 JSON 파일 경로
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STATE_PATH = ROOT / "data" / "state.json"
SENT_PATH = ROOT / "data" / "sent.json"
SUBS_PATH = ROOT / "subscriptions.json"
SITE_DATA_PATH = ROOT / "docs" / "data.json"

KST = timezone(timedelta(hours=9))
SERVICE = "tvYeyakCOllect"
PAGE_SIZE = 1000  # 서울 API 1회 최대 1000건

KEEP_FIELDS = [
    "SVCID", "DIV", "MAXCLASSNM", "MINCLASSNM", "SVCSTATNM", "SVCNM",
    "PAYATNM", "PLACENM", "USETGTINFO", "SVCURL", "AREANM", "IMGURL",
    "SVCOPNBGNDT", "SVCOPNENDDT", "RCPTBGNDT", "RCPTENDDT", "X", "Y", "TELNO",
]


# ---------------------------------------------------------------- 수집

def mask(text: str) -> str:
    """로그·오류 메시지에서 비밀값을 지운다."""
    text = str(text)
    for name in ("SEOUL_API_KEY", "COUPANG_ACCESS_KEY", "COUPANG_SECRET_KEY", "DISCORD_WEBHOOK_URL"):
        v = os.environ.get(name, "").strip()
        if len(v) >= 6:
            text = text.replace(v, "***")
    return text


def fetch_page(key: str, start: int, end: int) -> dict:
    # 서울 열린데이터광장 API는 https를 지원하지 않는다(키는 Secrets에만 두고 로그에 남기지 않음)
    url = f"http://openapi.seoul.go.kr:8088/{key}/json/{SERVICE}/{start}/{end}/"
    req = urllib.request.Request(url, headers={"User-Agent": "seoul-yeyak-alert/0.2"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as res:
                return json.loads(res.read().decode("utf-8"))
        except Exception as exc:  # 네트워크 일시 오류는 재시도
            if attempt == 2:
                raise RuntimeError(f"API 요청 실패: {mask(exc)}") from None
            print(f"재시도 {attempt + 1}: {mask(exc)}", file=sys.stderr)
            time.sleep(3)
    return {}


def fetch_all() -> list[dict]:
    fixture = os.environ.get("FIXTURE")
    if fixture:
        payload = json.loads(Path(fixture).read_text(encoding="utf-8"))
        return payload[SERVICE]["row"]

    key = os.environ.get("SEOUL_API_KEY", "").strip() or "sample"
    page_size = 5 if key == "sample" else PAGE_SIZE
    rows: list[dict] = []
    start = 1
    while True:
        payload = fetch_page(key, start, start + page_size - 1)
        body = payload.get(SERVICE)
        result = (body or payload).get("RESULT", {}) or {}
        code = result.get("CODE", "")
        if code == "INFO-200":  # 해당 데이터 없음
            break
        if not body or code != "INFO-000":
            raise RuntimeError(f"API 오류: {code} {mask(result.get('MESSAGE', ''))}")
        rows.extend(body.get("row", []))
        total = int(body.get("list_total_count", 0))
        if key == "sample" or start + page_size > total:
            break
        start += page_size
    return rows


# ---------------------------------------------------------------- 정리

def parse_dt(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        return datetime.strptime(text[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=KST)
    except ValueError:
        return None


def normalize(row: dict) -> dict:
    item = {k: (row.get(k) or "") for k in KEEP_FIELDS}
    item = {k: v.strip() if isinstance(v, str) else v for k, v in item.items()}
    return item


# ---------------------------------------------------------------- 이벤트

def detect_events(prev: dict[str, dict], curr: dict[str, dict], now: datetime,
                  remind_hours: list[int], first_run: bool) -> list[dict]:
    events: list[dict] = []
    for sid, item in curr.items():
        old = prev.get(sid)
        if old is None:
            if not first_run:  # 첫 실행 때 2천 건을 전부 '신규'로 보내지 않도록
                events.append({"type": "NEW", "item": item})
        elif old.get("SVCSTATNM") != "접수중" and item.get("SVCSTATNM") == "접수중":
            events.append({"type": "REOPEN", "item": item, "from": old.get("SVCSTATNM")})

        open_at = parse_dt(item.get("RCPTBGNDT"))
        if open_at and open_at > now:
            left = (open_at - now).total_seconds() / 3600
            for h in sorted(remind_hours):
                if left <= h:
                    events.append({"type": "SOON", "item": item, "hours": h})
                    break
    return events


def matches(item: dict, sub: dict) -> bool:
    text = " ".join([item.get("SVCNM", ""), item.get("PLACENM", ""), item.get("MINCLASSNM", "")])
    kws = sub.get("keywords") or []
    if kws and not any(k in text for k in kws):
        return False
    cats = sub.get("categories") or []
    if cats and item.get("MINCLASSNM") not in cats and item.get("MAXCLASSNM") not in cats:
        return False
    areas = sub.get("areas") or []
    if areas and item.get("AREANM") not in areas:
        return False
    excl = sub.get("exclude") or []
    if any(k in text for k in excl):
        return False
    return True


def event_key(ev: dict) -> str:
    item = ev["item"]
    if ev["type"] == "SOON":
        return f"SOON:{item['SVCID']}:{item.get('RCPTBGNDT')}:{ev['hours']}"
    if ev["type"] == "REOPEN":
        return f"REOPEN:{item['SVCID']}:{item.get('RCPTENDDT', '')}"
    return f"NEW:{item['SVCID']}"


# ---------------------------------------------------------------- 알림

TITLES = {
    "NEW": "🆕 새 예약 서비스 등록",
    "REOPEN": "🔓 다시 접수중으로 바뀌었어요",
    "SOON": "⏰ 접수 시작 {hours}시간 이내",
}
COLORS = {"NEW": 0x1F4FB8, "REOPEN": 0x2F9E44, "SOON": 0xE8590C}


def build_embed(ev: dict) -> dict:
    item = ev["item"]
    title = TITLES[ev["type"]].format(hours=ev.get("hours", ""))
    fields = [
        {"name": "장소", "value": f"{item['PLACENM']} ({item['AREANM']})" or "-", "inline": True},
        {"name": "상태", "value": item["SVCSTATNM"] or "-", "inline": True},
        {"name": "요금", "value": item["PAYATNM"] or "-", "inline": True},
        {"name": "접수 기간", "value": f"{item['RCPTBGNDT'][:16]} ~ {item['RCPTENDDT'][:16]}", "inline": False},
        {"name": "이용 기간", "value": f"{item['SVCOPNBGNDT'][:10]} ~ {item['SVCOPNENDDT'][:10]}", "inline": False},
    ]
    embed = {
        "title": f"{title}\n{item['SVCNM']}"[:256],
        "color": COLORS[ev["type"]],
        "fields": fields,
        "footer": {"text": "출처: 서울 열린데이터광장 · 실제 예약은 링크에서 직접 해 주세요"},
    }
    if item.get("SVCURL", "").startswith("http"):
        embed["url"] = item["SVCURL"]
    return embed


def send_discord(webhook: str, embeds: list[dict], mention: str = "") -> None:
    for i in range(0, len(embeds), 10):  # 디스코드 메시지당 embed 최대 10개
        body = {"embeds": embeds[i:i + 10]}
        if mention and i == 0:
            body["content"] = mention
        req = urllib.request.Request(
            webhook, data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json", "User-Agent": "seoul-yeyak-alert/0.1"},
        )
        try:
            urllib.request.urlopen(req, timeout=15).read()
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                wait = float(json.loads(exc.read() or b"{}").get("retry_after", 2))
                time.sleep(min(wait, 30))
                urllib.request.urlopen(req, timeout=15).read()
            else:
                raise RuntimeError(f"디스코드 전송 실패: {exc.code}") from None
        time.sleep(1)  # 웹훅 속도 제한 여유


# ---------------------------------------------------------------- 저장

def load_json(path: Path, default):
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return default


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def build_site_data(curr: dict[str, dict], now: datetime) -> dict:
    items = []
    for item in curr.values():
        items.append({
            "id": item["SVCID"], "name": item["SVCNM"], "div": item["DIV"],
            "cat": item["MINCLASSNM"], "big": item["MAXCLASSNM"], "status": item["SVCSTATNM"],
            "place": item["PLACENM"], "area": item["AREANM"], "pay": item["PAYATNM"],
            "url": item["SVCURL"], "rcptBegin": item["RCPTBGNDT"][:16],
            "rcptEnd": item["RCPTENDDT"][:16], "useBegin": item["SVCOPNBGNDT"][:10],
            "useEnd": item["SVCOPNENDDT"][:10],
            "tgt": item.get("USETGTINFO", "")[:80],
        })
    items.sort(key=lambda x: x["rcptBegin"])
    return {"updatedAt": now.strftime("%Y-%m-%d %H:%M"), "count": len(items), "items": items}


# ---------------------------------------------------------------- 쿠팡 파트너스

PRODUCTS_PATH = ROOT / "docs" / "products.json"
# 활동별 가격 상한(원): 너무 비싼 상품은 추천하지 않음
PRICE_CAP = {"camp": 50000, "petcamp": 50000, "bbq": 40000, "yoga": 30000, "swim": 30000,
             "tennis": 40000, "soccer": 60000, "golf": 100000, "pingpong": 50000, "badminton": 50000,
             "basket": 40000, "dance": 50000, "art": 30000, "craft": 20000, "birding": 60000, "star": 150000}

# 사이트 활동 → 쿠팡 검색어 + 상품명 필수 단어(엉뚱한 상품 걸러내기)
GEAR = {
    "camp":      {"kw": "캠핑용품",       "must": r"캠핑|텐트|타프|랜턴|침낭|에어매트|자충매트|코펠|아이스박스|그늘막|버너", "no": r"요가|필라테스|등반|클라이밍|수영"},
    "petcamp":   {"kw": "애견 캠핑용품",   "must": r"애견|강아지|반려|펫"},
    "bbq":       {"kw": "바베큐 그릴",     "must": r"바베큐|그릴|숯|집게|석쇠|화로"},
    "yoga":      {"kw": "요가매트",       "must": r"요가|필라테스|폼롤러|스트레칭", "no": r"캠핑|등반|클라이밍|장갑"},
    "swim":      {"kw": "수영용품",       "must": r"수영|수경|수모|수영복|물안경|오리발"},
    "tennis":    {"kw": "테니스용품",     "must": r"테니스"},
    "soccer":    {"kw": "풋살화",         "must": r"풋살|축구"},
    "golf":      {"kw": "파크골프채",     "must": r"파크골프|골프"},
    "pingpong":  {"kw": "탁구라켓",       "must": r"탁구"},
    "badminton": {"kw": "배드민턴라켓",   "must": r"배드민턴|셔틀콕"},
    "basket":    {"kw": "농구공",         "must": r"농구"},
    "dance":     {"kw": "댄스화",         "must": r"댄스|라인댄스|운동화|에어로빅"},
    "art":       {"kw": "수채화 물감 세트", "must": r"수채|물감|붓|스케치북|색연필|드로잉"},
    "craft":     {"kw": "공예 DIY 키트",   "must": r"공예|DIY|만들기|키트|자개|가죽|비즈"},
    "birding":   {"kw": "쌍안경",         "must": r"쌍안경|망원경"},
    "star":      {"kw": "천체망원경",     "must": r"천체|망원경"},
}


def coupang_get(path_with_query: str, access: str, secret: str) -> dict:
    import hashlib, hmac
    signed = datetime.now(timezone.utc).strftime("%y%m%dT%H%M%SZ")
    path, _, query = path_with_query.partition("?")
    msg = signed + "GET" + path + query
    sig = hmac.new(secret.encode(), msg.encode(), hashlib.sha256).hexdigest()
    auth = f"CEA algorithm=HmacSHA256, access-key={access}, signed-date={signed}, signature={sig}"
    req = urllib.request.Request("https://api-gateway.coupang.com" + path_with_query,
                                 headers={"Authorization": auth, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as res:
        return json.loads(res.read().decode("utf-8"))


def update_products(now: datetime) -> None:
    """키가 있을 때만, 하루 한 번 카테고리별 상품을 받아 docs/products.json 에 저장.
    호출량 제한(시간당 30회 미만)을 지키려고 하루 16회만, 2초 간격으로 호출한다."""
    access = os.environ.get("COUPANG_ACCESS_KEY", "").strip()
    secret = os.environ.get("COUPANG_SECRET_KEY", "").strip()
    if not (access and secret):
        return
    old = load_json(PRODUCTS_PATH, {})
    today = now.strftime("%Y-%m-%d")
    attempt_path = ROOT / "data" / "coupang_attempt.json"
    if old.get("updatedAt", "")[:10] == today or load_json(attempt_path, {}).get("date") == today:
        return
    save_json(attempt_path, {"date": today})  # 실패해도 오늘은 다시 부르지 않음
    from urllib.parse import quote
    items, ok = {}, 0
    import re as _re
    for key, cfg in GEAR.items():
        kw = cfg["kw"]
        try:
            data = coupang_get(
                f"/v2/providers/affiliate_open_api/apis/openapi/v1/products/search?keyword={quote(kw)}&limit=10",
                access, secret)
            rows = (data.get("data") or {}).get("productData") or []
            must = _re.compile(cfg["must"]); no = _re.compile(cfg["no"]) if cfg.get("no") else None
            cap = PRICE_CAP.get(key, 50000)
            picked = []
            for i, r in enumerate(rows):
                name, price = r.get("productName", ""), r.get("productPrice") or 0
                if not r.get("productUrl") or not must.search(name) or (no and no.search(name)):
                    continue
                if not price or price > cap:  # 비싼 상품 제외
                    continue
                picked.append({"name": name, "price": price, "image": r.get("productImage", ""),
                               "url": r.get("productUrl", ""), "rank": r.get("rank", i + 1),
                               "rocket": bool(r.get("isRocket"))})
            # 쿠팡 검색 순위순, 같은 순위대면 로켓배송(검증된 판매처) 먼저
            picked.sort(key=lambda x: (not x["rocket"], x["rank"]))
            items[key] = picked[:6]
            ok += 1
        except Exception as exc:
            print(f"쿠팡 {kw} 실패: {mask(exc)}", file=sys.stderr)
            items[key] = (old.get("items") or {}).get(key, [])
        time.sleep(2)
    if not ok:  # 전부 실패하면 저장하지 않고 다음 실행 때 다시 시도
        print("쿠팡 상품 갱신 실패 — 다음에 재시도", file=sys.stderr)
        return
    save_json(PRODUCTS_PATH, {"updatedAt": now.strftime("%Y-%m-%d %H:%M"), "priceDate": today, "items": items})
    print("쿠팡 상품 갱신 완료")


# ---------------------------------------------------------------- 다시 열림 기록 · 오픈 패턴 · 캘린더 피드

EVENTS_PATH = ROOT / "data" / "events.json"
HISTORY_PATH = ROOT / "data" / "history.json"


def place_key(item: dict) -> str:
    place = (item.get("PLACENM") or "").split(">")[-1].strip()
    return f"{place}|{item.get('MINCLASSNM', '')}"


def update_events(events: list[dict], now: datetime) -> list[dict]:
    """다시 열림(REOPEN) 이벤트를 48시간 동안 보관해 사이트에 보여준다."""
    log = load_json(EVENTS_PATH, [])
    for ev in events:
        if ev["type"] == "REOPEN":
            log.append({"id": ev["item"]["SVCID"], "type": "REOPEN", "at": now.strftime("%Y-%m-%d %H:%M")})
    cutoff = (now - timedelta(hours=48)).strftime("%Y-%m-%d %H:%M")
    seen, out = set(), []
    for e in sorted(log, key=lambda x: x["at"], reverse=True):
        if e["at"] >= cutoff and e["id"] not in seen:
            seen.add(e["id"]); out.append(e)
    save_json(EVENTS_PATH, out)
    return out


def update_patterns(curr: dict[str, dict]) -> dict:
    """장소별 접수 시작 시각 이력을 쌓고, 두 달 이상 같은 패턴이면 '보통 매월 15일경 오후 2시'를 만든다."""
    hist = load_json(HISTORY_PATH, {})
    for item in curr.values():
        b = (item.get("RCPTBGNDT") or "")[:16]
        if len(b) == 16:
            k = place_key(item)
            lst = hist.setdefault(k, [])
            if b not in lst:
                lst.append(b)
                hist[k] = sorted(lst)[-24:]
    save_json(HISTORY_PATH, hist)
    from collections import Counter
    out = {}
    for k, lst in hist.items():
        by_month = {}
        for b in lst:
            by_month.setdefault(b[:7], b)  # 달마다 가장 이른 시작
        if len(by_month) < 2:
            continue
        starts = list(by_month.values())
        hours = Counter(s[11:16] for s in starts).most_common(1)[0]
        days = sorted(int(s[8:10]) for s in starts)
        if hours[1] < 2 or days[-1] - days[0] > 2:  # 시각이 맞고, 날짜가 ±1일 안쪽일 때만
            continue
        day = Counter(days).most_common(1)[0][0]
        H, M = int(hours[0][:2]), int(hours[0][3:])
        t = f"{'오전' if H < 12 else '오후'} {H % 12 or 12}시" + (f" {M}분" if M else "")
        out[k] = {"text": f"보통 매월 {day}일경 {t} 오픈", "months": len(by_month)}
    return out


FEEDS = {"camp": "캠핑장", "sport": "체육시설", "class": "문화센터·강좌", "all": "전체"}


def feed_cat(item: dict) -> str:
    if item.get("MINCLASSNM") == "캠핑장" or "캠핑" in item.get("SVCNM", ""):
        return "camp"
    if item.get("DIV") == "교육":
        return "class"
    if item.get("DIV") == "체육시설":
        return "sport"
    return "other"


def ics_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def write_feeds(curr: dict[str, dict], now: datetime) -> None:
    """곧 열리는 접수 일정을 카테고리별 구독용 캘린더(.ics)로 만든다. 하루 전·10분 전 알림 포함."""
    groups = {}
    for item in curr.values():
        b = parse_dt(item.get("RCPTBGNDT"))
        if not b or b <= now or b > now + timedelta(days=60):
            continue
        g = groups.setdefault((place_key(item), item["RCPTBGNDT"][:16]), {"items": [], "begin": b, "cat": feed_cat(item)})
        g["items"].append(item)
    stamp = now.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    (ROOT / "docs" / "cal").mkdir(parents=True, exist_ok=True)
    for fk, fname in FEEDS.items():
        lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//yeyak-alert//KO", "CALSCALE:GREGORIAN",
                 f"X-WR-CALNAME:예약알림 서울 · {fname} 오픈", "X-WR-TIMEZONE:Asia/Seoul",
                 "REFRESH-INTERVAL;VALUE=DURATION:PT6H",
                 "BEGIN:VTIMEZONE", "TZID:Asia/Seoul", "BEGIN:STANDARD", "DTSTART:19700101T000000",
                 "TZOFFSETFROM:+0900", "TZOFFSETTO:+0900", "TZNAME:KST", "END:STANDARD", "END:VTIMEZONE"]
        for (pk, b), g in sorted(groups.items(), key=lambda x: x[1]["begin"]):
            if fk != "all" and g["cat"] != fk:
                continue
            first = g["items"][0]
            place = pk.split("|")[0]
            title = place if len(g["items"]) > 1 else first["SVCNM"]
            uid = f"{first['SVCID']}-{b.replace(' ', '').replace(':', '').replace('-', '')}@yeyak-alert"
            st = g["begin"].strftime("%Y%m%dT%H%M%S")
            en = (g["begin"] + timedelta(minutes=30)).strftime("%Y%m%dT%H%M%S")
            desc = f"서울시 공공서비스예약 접수 시작 ({len(g['items'])}개 항목)\n{first['SVCURL']}"
            lines += ["BEGIN:VEVENT", f"UID:{uid}", f"DTSTAMP:{stamp}",
                      f"DTSTART;TZID=Asia/Seoul:{st}", f"DTEND;TZID=Asia/Seoul:{en}",
                      f"SUMMARY:{ics_escape('[예약 오픈] ' + title)}", f"DESCRIPTION:{ics_escape(desc)}",
                      f"URL:{first['SVCURL']}",
                      "BEGIN:VALARM", "ACTION:DISPLAY", "DESCRIPTION:내일 예약 오픈", "TRIGGER:-P1D", "END:VALARM",
                      "BEGIN:VALARM", "ACTION:DISPLAY", "DESCRIPTION:10분 뒤 예약 오픈", "TRIGGER:-PT10M", "END:VALARM",
                      "END:VEVENT"]
        lines.append("END:VCALENDAR")
        (ROOT / "docs" / "cal" / f"{fk}.ics").write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")


# ---------------------------------------------------------------- 실행

FAIL_PATH = ROOT / "data" / "fail_count.json"
SHRINK_PATH = ROOT / "data" / "shrink.json"
FAIL_ALERT_AFTER = 4  # 연속 실패가 이 횟수(약 1시간)를 넘을 때만 실패로 알림


def skip_run(reason: str) -> int:
    """서울시 API 일시 장애 등: 이번 회차는 배포 없이 넘기고, 오래 이어질 때만 실패로 표시."""
    fails = load_json(FAIL_PATH, {"count": 0}).get("count", 0) + 1
    save_json(FAIL_PATH, {"count": fails})
    print(f"이번 실행 건너뜀 ({fails}회 연속): {reason}", file=sys.stderr)
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as fh:
            fh.write("skip=true\n")
    return 1 if fails >= FAIL_ALERT_AFTER else 0


def main() -> int:
    now = datetime.now(KST)
    subs_cfg = load_json(SUBS_PATH, {"remind_hours": [24, 1], "subscriptions": []})
    prev = load_json(STATE_PATH, {})
    sent = load_json(SENT_PATH, {})
    first_run = not prev

    try:
        rows = fetch_all()
    except Exception as exc:
        return skip_run(mask(exc))
    curr = {r["SVCID"]: normalize(r) for r in rows if r.get("SVCID")}
    if prev and len(prev) >= 50 and len(curr) < 0.8 * len(prev):
        # 일부만 받아졌을 가능성: 저장·알림 없이 중단해서 대량 오알림을 막는다.
        # 단, 같은 건수(±1%)가 3회 연속 나오면 서울시가 실제로 줄인 것으로 보고 새 기준으로 받아들인다.
        # (4회째부터는 실패 처리되어 캐시가 저장되지 않으므로 3회에서 판단해야 스스로 풀린다)
        sh = load_json(SHRINK_PATH, {})
        same = sh.get("count") and abs(sh["count"] - len(curr)) <= max(5, 0.01 * len(curr))
        times = (sh.get("times", 0) + 1) if same else 1
        if times < 3:
            save_json(SHRINK_PATH, {"count": len(curr), "times": times})
            return skip_run(f"수집량 급감({len(prev)} → {len(curr)}건, 같은 건수 {times}회)")
        print(f"수집량 감소가 {times}회 연속 같아 새 기준으로 받아들임: {len(prev)} → {len(curr)}건")
    if SHRINK_PATH.exists():
        SHRINK_PATH.unlink()
    if len(prev) < 50 <= len(curr):  # 샘플 키 → 실제 키로 바뀐 경우
        first_run = True
    print(f"[{now:%Y-%m-%d %H:%M}] 서비스 {len(curr)}건 수집 (첫 실행: {first_run})")

    events = detect_events(prev, curr, now, subs_cfg.get("remind_hours", [24, 1]), first_run)
    webhook = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()

    outbox: list[dict] = []
    for ev in events:
        key = event_key(ev)
        if key in sent:
            continue
        for sub in subs_cfg.get("subscriptions", []):
            if ev["type"] in sub.get("events", ["NEW", "REOPEN", "SOON"]) and matches(ev["item"], sub):
                outbox.append(ev)
                sent[key] = now.isoformat()
                break

    for ev in outbox:
        item = ev["item"]
        print(f"  - {ev['type']:6} {item['SVCNM']} [{item['SVCSTATNM']}] {item['RCPTBGNDT'][:16]}")

    if outbox and webhook:
        try:
            send_discord(webhook, [build_embed(ev) for ev in outbox], subs_cfg.get("mention", ""))
        except Exception as exc:
            print(f"알림 전송 실패: {mask(exc)}", file=sys.stderr)
        print(f"디스코드로 {len(outbox)}건 보냄")
    elif outbox:
        print("DISCORD_WEBHOOK_URL 이 없어서 보내지 않음")

    # 30일 지난 발송 기록은 정리
    cutoff = (now - timedelta(days=30)).isoformat()
    sent = {k: v for k, v in sent.items() if v >= cutoff}

    save_json(FAIL_PATH, {"count": 0})
    save_json(STATE_PATH, curr)
    save_json(SENT_PATH, sent)
    save_json(SITE_DATA_PATH, build_site_data(curr, now))
    save_json(ROOT / "docs" / "events.json", update_events(events, now))
    save_json(ROOT / "docs" / "patterns.json", update_patterns(curr))
    write_feeds(curr, now)
    try:
        from seo_pages import write_seo
        print(f"검색용 페이지 {len(write_seo(curr, now, ROOT / 'docs'))}개 생성")
    except Exception as exc:  # 검색용 페이지 실패가 수집·배포를 막지 않도록
        print(f"검색용 페이지 건너뜀: {mask(exc)}", file=sys.stderr)
    save_json(ROOT / "docs" / "meta.json", {"updatedAt": now.strftime("%Y-%m-%d %H:%M"), "count": len(curr)})
    try:
        update_products(now)
    except Exception as exc:  # 상품 갱신 실패가 수집을 막지 않도록
        print(f"상품 갱신 건너뜀: {mask(exc)}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
