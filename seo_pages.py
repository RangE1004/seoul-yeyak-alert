"""검색엔진용 정적 페이지 생성기.

collector.py 가 15분마다 호출한다.
- 종목별·구별 안내 페이지 (docs/<slug>/index.html, docs/gu/<slug>/index.html)
- 메인 페이지의 글자 일정 블록 (<!--STATIC:BEGIN--> ~ <!--STATIC:END-->)
- docs/sitemap.xml
"""
from __future__ import annotations

import html
import re
from datetime import datetime, timedelta
from pathlib import Path

import os

# 사이트 주소. 도메인을 사면 GitHub 저장소 Settings > Secrets and variables > Actions > Variables 에
# SITE_URL (예: https://example.com/) 하나만 추가하면 검색용 페이지·사이트맵·메인 페이지 대표 주소가 모두 바뀐다.
DEFAULT_BASE = "https://range1004.github.io/seoul-yeyak-alert/"
BASE = (os.environ.get("SITE_URL") or DEFAULT_BASE).strip().rstrip("/") + "/"
MIN_GROUPS = 5        # 이보다 일정이 적으면 페이지를 만들지 않음(빈약한 페이지 방지)
MAX_ROWS = 120        # 한 구역에 보여줄 최대 줄 수
WD = "월화수목금토일"

# (주소, 페이지 이름, 검색용 설명, 앱에서 열 카테고리, 판별 함수)
def _cat(it): return it.get("MINCLASSNM", "")
def _txt(it): return _cat(it) + " " + it.get("SVCNM", "")

TOPICS = [
    ("tennis", "테니스장", "서울 테니스장 예약 오픈·마감 시간", "sport", lambda it: "테니스" in _cat(it)),
    ("futsal", "풋살장", "서울 풋살장 예약 오픈·마감 시간", "sport", lambda it: "풋살" in _cat(it)),
    ("soccer", "축구장", "서울 축구장 예약 오픈·마감 시간", "sport", lambda it: "축구" in _cat(it)),
    ("basketball", "농구장", "서울 농구장 예약 오픈·마감 시간", "sport", lambda it: "농구" in _cat(it)),
    ("badminton", "배드민턴장", "서울 배드민턴장 예약 오픈·마감 시간", "sport", lambda it: "배드민턴" in _cat(it)),
    ("parkgolf", "파크골프장", "서울 파크골프장 예약 오픈·마감 시간", "sport", lambda it: "파크골프" in _cat(it)),
    ("jokgu", "족구장", "서울 족구장 예약 오픈·마감 시간", "sport", lambda it: "족구" in _cat(it)),
    ("baseball", "야구장", "서울 야구장 예약 오픈·마감 시간", "sport", lambda it: "야구" in _cat(it)),
    ("camping", "캠핑장", "서울 캠핑장 예약 오픈 일정 (난지캠핑장 등)", "camp",
     lambda it: "캠핑" in _txt(it)),
    ("kids-cafe", "키즈카페", "서울형 키즈카페 예약 일정", "kids", lambda it: "키즈카페" in _txt(it)),
    ("class", "문화센터·강좌", "서울 문화센터·구민회관 강좌 수강신청 일정", "class",
     lambda it: it.get("DIV") == "교육" or "교육강좌" in it.get("MAXCLASSNM", "")),
    ("exhibition", "전시·공연", "서울 전시·공연·문화행사 예약 일정", "culture",
     lambda it: re.search(r"전시|관람|공연|문화행사", _cat(it)) is not None),
    ("experience", "교육·체험", "서울 교육·체험 프로그램 예약 일정", "edu",
     lambda it: re.search(r"교육체험|자연|과학|산림|공예|농장|체험", _cat(it)) is not None),
    ("space", "공간대관", "서울 공공시설 공간대관(강의실·회의실·강당) 예약 일정", "space",
     lambda it: re.search(r"강의실|다목적실|회의실|강당|주민공유공간|녹화|공연장|세미나|연습실|청년공간|공유공간|대관", _cat(it)) is not None),
]

GU = {
    "강남구": "gangnam", "강동구": "gangdong", "강북구": "gangbuk", "강서구": "gangseo", "관악구": "gwanak",
    "광진구": "gwangjin", "구로구": "guro", "금천구": "geumcheon", "노원구": "nowon", "도봉구": "dobong",
    "동대문구": "dongdaemun", "동작구": "dongjak", "마포구": "mapo", "서대문구": "seodaemun", "서초구": "seocho",
    "성동구": "seongdong", "성북구": "seongbuk", "송파구": "songpa", "양천구": "yangcheon", "영등포구": "yeongdeungpo",
    "용산구": "yongsan", "은평구": "eunpyeong", "종로구": "jongno", "중구": "junggu", "중랑구": "jungnang",
}

e = lambda s: html.escape(str(s or ""), quote=True)


def _dt(text: str, tz) -> datetime | None:
    try:
        return datetime.strptime(text[:16], "%Y-%m-%d %H:%M").replace(tzinfo=tz)
    except (ValueError, TypeError):
        return None


def kdate(d: datetime, time: bool = True) -> str:
    s = f"{d.month}월 {d.day}일({WD[d.weekday()]})"
    if not time:
        return s
    h, m = d.hour, d.minute
    ap = "오전" if h < 12 else "오후"
    hh = h % 12 or 12
    return f"{s} {ap} {hh}시" + (f" {m}분" if m else "")


def place_of(it: dict) -> str:
    p = it.get("PLACENM", "")
    return p.split(">")[-1].strip() if ">" in p else p


def build_groups(items: list[dict], now: datetime):
    """같은 장소·같은 접수일정은 한 줄로 묶는다. (지금 접수중, 접수 예정) 반환."""
    tz = now.tzinfo
    open_g, wait_g = {}, {}
    for it in items:
        b, en = _dt(it.get("RCPTBGNDT", ""), tz), _dt(it.get("RCPTENDDT", ""), tz)
        if not b or not en or en < now:
            continue
        place = place_of(it)
        is_open = it.get("SVCSTATNM") == "접수중" and b <= now
        bucket = open_g if is_open else wait_g
        if not is_open and b < now:
            continue  # 접수 시작이 지났는데 접수중이 아닌 것(마감·중지)은 제외
        key = (place, b.date(), en.date())
        g = bucket.setdefault(key, {"place": place, "area": it.get("AREANM", ""), "begin": b, "end": en,
                                    "names": [], "url": it.get("SVCURL", ""), "cat": it.get("MINCLASSNM", "")})
        g["names"].append(it.get("SVCNM", ""))
        g["begin"], g["end"] = min(g["begin"], b), max(g["end"], en)
    o = sorted(open_g.values(), key=lambda g: g["end"])
    w = sorted(wait_g.values(), key=lambda g: g["begin"])
    return o, w


def _row(g: dict, mode: str) -> str:
    n = len(g["names"])
    name = e(g["names"][0]) if n == 1 else e(g["place"]) + f' <span class="n">{n}개 항목</span>'
    when = f'<b>{kdate(g["end"])}</b>까지 접수' if mode == "open" else f'<b>{kdate(g["begin"])}</b> 접수 시작'
    meta = " · ".join(x for x in (e(g["area"]), e(g["cat"])) if x)
    link = f'<a href="{e(g["url"])}" rel="nofollow noopener" target="_blank">예약 페이지</a>' if str(g["url"]).startswith(("http://", "https://")) else ""
    return f'<li><div class="t">{name}</div><div class="w">{when}</div><div class="m">{meta} {link}</div></li>'


CSS = """*{box-sizing:border-box}body{margin:0;font-family:"Pretendard Variable",Pretendard,-apple-system,"Apple SD Gothic Neo","Noto Sans KR",sans-serif;background:#f4f5f7;color:#111318;line-height:1.55}
a{color:#2563eb}header{background:#fff;border-bottom:1px solid #e3e6ea}header .in{max-width:900px;margin:0 auto;padding:14px 18px;display:flex;align-items:center;gap:10px}
header a.logo{font-weight:800;color:#111318;text-decoration:none;font-size:18px}main{max-width:900px;margin:0 auto;padding:20px 18px 40px}
h1{font-size:26px;line-height:1.3;margin:6px 0 8px}h2{font-size:19px;margin:28px 0 10px}.lead{color:#3a414c;margin:0 0 14px}
.cta{display:inline-block;background:#2563eb;color:#fff;text-decoration:none;font-weight:700;padding:12px 18px;border-radius:12px;margin:4px 0 6px}
.upd{font-size:13px;color:#5b6370}ul.list{list-style:none;padding:0;margin:0;display:grid;gap:8px}
ul.list li{background:#fff;border:1px solid #e3e6ea;border-radius:14px;padding:12px 14px}.t{font-weight:700;font-size:16px}.n{font-size:12px;color:#16a34a;background:#e8f7ee;border-radius:6px;padding:1px 6px;margin-left:4px}
.w{font-size:15px;margin-top:2px}.m{font-size:13px;color:#5b6370;margin-top:2px}.links{display:flex;flex-wrap:wrap;gap:6px}
.links a{background:#fff;border:1px solid #e3e6ea;border-radius:999px;padding:6px 12px;text-decoration:none;color:#111318;font-size:14px}
.more{font-size:14px;color:#5b6370}footer{max-width:900px;margin:0 auto;padding:0 18px 40px;font-size:12px;color:#5b6370}
@media(prefers-color-scheme:dark){body{background:#0e1116;color:#f2f4f7}header,ul.list li,.links a{background:#171b22;border-color:#2a303a;color:#f2f4f7}header a.logo{color:#f2f4f7}.lead,.w{color:#c3cad4}.m,.upd,.more,footer{color:#8a939f}a{color:#7aa7ff}}"""


def _nav(pages: list[tuple[str, str]], gus: list[tuple[str, str]], prefix: str) -> str:
    t = "".join(f'<a href="{prefix}{s}/">{e(n)}</a>' for s, n in pages)
    g = "".join(f'<a href="{prefix}gu/{s}/">{e(n)}</a>' for s, n in gus)
    return f'<h2>종목별 예약 일정</h2><div class="links">{t}</div><h2>구별 예약 일정</h2><div class="links">{g}</div>'


def _page(path: str, title: str, h1: str, desc: str, lead: str, app_link: str,
          o: list, w: list, now: datetime, nav: str) -> str:
    url = BASE + path
    def sec(name, lst, mode):
        if not lst:
            return ""
        rows = "".join(_row(g, mode) for g in lst[:MAX_ROWS])
        more = f'<p class="more">외 {len(lst)-MAX_ROWS}곳은 실시간 화면에서 볼 수 있어요.</p>' if len(lst) > MAX_ROWS else ""
        return f"<h2>{name} <small>({len(lst)}곳)</small></h2><ul class=\"list\">{rows}</ul>{more}"
    return f"""<!DOCTYPE html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(title)}</title>
<meta name="description" content="{e(desc)}">
<link rel="canonical" href="{url}">
<meta property="og:type" content="website"><meta property="og:site_name" content="예약알림 서울">
<meta property="og:title" content="{e(title)}"><meta property="og:description" content="{e(desc)}">
<meta property="og:url" content="{url}"><meta property="og:image" content="{BASE}og.png">
<link rel="icon" href="{BASE}icon.svg" type="image/svg+xml">
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/pretendard@1.3.9/dist/web/variable/pretendardvariable-dynamic-subset.min.css">
<style>{CSS}</style></head>
<body><header><div class="in"><a class="logo" href="{BASE}">⛺ 예약알림 서울</a></div></header>
<main>
<h1>{e(h1)}</h1>
<p class="lead">{e(lead)}</p>
<a class="cta" href="{e(app_link)}">실시간 화면에서 보기 · 오픈 알림 받기 →</a>
<p class="upd">{kdate(now)} 기준 · 15분마다 자동 갱신</p>
{sec("지금 접수 중 (마감 임박순)", o, "open")}
{sec("접수 예정 (오픈 빠른 순)", w, "wait")}
{nav}
</main>
<footer><p>서울특별시가 공공누리 제1유형으로 개방한 「서울시 공공서비스예약 정보」를 이용한 민간 서비스예요. 서울특별시가 직접 운영하지는 않으며, 실제 예약은 각 항목의 서울시 공공서비스예약 페이지에서 진행하세요.</p></footer>
</body></html>"""


def _where(g: dict) -> str:
    return e(g["place"]) + (f" ({e(g['area'])})" if g["area"] else "")


def _static_block(all_items: list[dict], now: datetime, pages, gus) -> str:
    o, w = build_groups(all_items, now)
    def uniq(lst, key):
        seen, out = set(), []
        for g in lst:
            k = (g["place"], key(g))
            if k not in seen:
                seen.add(k); out.append(g)
        return out
    soon = uniq([g for g in w if g["begin"] <= now + timedelta(days=7)], lambda g: g["begin"])[:15]
    urgent = uniq([g for g in o if g["end"] <= now + timedelta(days=2)], lambda g: g["end"].date())[:10]
    parts = [f'<section class="static-sched" aria-labelledby="ssh"><h2 id="ssh">이번 주 서울 공공시설 예약 오픈 일정</h2>'
             f'<p class="upd">{kdate(now)} 기준</p>']
    if soon:
        parts.append('<ul>' + "".join(
            f'<li><b>{kdate(g["begin"])}</b> · {_where(g)} · {e(g["cat"])}</li>'
            for g in soon) + "</ul>")
    if urgent:
        parts.append('<h3>오늘·내일 마감되는 곳</h3><ul>' + "".join(
            f'<li><b>{kdate(g["end"])}</b>까지 · {_where(g)}</li>'
            for g in urgent) + "</ul>")
    parts.append('<p class="links">종목별: ' + " · ".join(f'<a href="{s}/">{e(n)}</a>' for s, n in pages) + "</p>")
    parts.append('<p class="links">구별: ' + " · ".join(f'<a href="gu/{s}/">{e(n)}</a>' for s, n in gus) + "</p>")
    parts.append("</section>")
    return "".join(parts)


def write_seo(curr: dict[str, dict], now: datetime, docs: Path) -> list[str]:
    items = list(curr.values())
    made: list[tuple[str, str, str, str, str, list, list]] = []  # (slug, name, title, desc, app, o, w)

    built_topics = []
    for slug, name, h1, app_cat, fn in TOPICS:
        sel = [it for it in items if fn(it)]
        o, w = build_groups(sel, now)
        if len(o) + len(w) >= (1 if slug == "camping" else MIN_GROUPS):
            built_topics.append((slug, name, h1, app_cat, o, w))
    built_gus = []
    for gu, slug in GU.items():
        sel = [it for it in items if it.get("AREANM") == gu]
        o, w = build_groups(sel, now)
        if len(o) + len(w) >= MIN_GROUPS:
            built_gus.append((slug, gu, o, w))

    pages = [(s, n) for s, n, *_ in built_topics]
    gus = [(s, g) for s, g, *_ in built_gus]
    urls = [BASE]

    for slug, name, h1, app_cat, o, w in built_topics:
        title = f"{h1} | 예약알림 서울"
        desc = f"{h1}을 한곳에서. 지금 접수 중 {len(o)}곳, 접수 예정 {len(w)}곳을 마감·오픈 순으로 정리했어요. 15분마다 갱신."
        lead = f"서울시 공공서비스예약에 올라온 {name} 일정을 지금 접수 중인 곳과 곧 열리는 곳으로 나눠 정리했어요."
        nav = _nav([p for p in pages if p[0] != slug], gus, "../")
        html_ = _page(f"{slug}/", title, f"{h1}", desc, lead, f"{BASE}?cat={app_cat}", o, w, now, nav)
        out = docs / slug / "index.html"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(html_, encoding="utf-8")
        urls.append(f"{BASE}{slug}/")

    for slug, gu, o, w in built_gus:
        h1 = f"{gu} 공공시설 예약 일정"
        title = f"{gu} 테니스장·체육시설·강좌 예약 오픈 시간 | 예약알림 서울"
        desc = f"서울 {gu} 공공시설(체육시설·문화센터 강좌·공간대관 등) 예약 일정. 지금 접수 중 {len(o)}곳, 접수 예정 {len(w)}곳. 15분마다 갱신."
        lead = f"{gu}에서 운영하는 체육시설, 강좌, 공간대관 등의 예약 접수 일정을 모았어요."
        nav = _nav(pages, [g for g in gus if g[0] != slug], "../../")
        html_ = _page(f"gu/{slug}/", title, h1, desc, lead, f"{BASE}?area={gu}", o, w, now, nav)
        out = docs / "gu" / slug / "index.html"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(html_, encoding="utf-8")
        urls.append(f"{BASE}gu/{slug}/")

    # 메인 페이지 글자 일정 블록
    idx = docs / "index.html"
    if idx.exists():
        t = idx.read_text(encoding="utf-8")
        block = _static_block(items, now, pages, gus)
        t2 = re.sub(r"<!--STATIC:BEGIN-->.*?<!--STATIC:END-->",
                    lambda _: f"<!--STATIC:BEGIN-->{block}<!--STATIC:END-->", t, flags=re.S)
        if BASE != DEFAULT_BASE:   # 대표 주소(canonical·og·구조화 데이터)를 새 도메인으로
            t2 = t2.replace(DEFAULT_BASE, BASE)
        if t2 != t:
            idx.write_text(t2, encoding="utf-8")

    # robots.txt 의 사이트맵 주소
    rb = docs / "robots.txt"
    if BASE != DEFAULT_BASE and rb.exists():
        r = rb.read_text(encoding="utf-8")
        if DEFAULT_BASE in r:
            rb.write_text(r.replace(DEFAULT_BASE, BASE), encoding="utf-8")

    # 사이트맵
    lm = now.strftime("%Y-%m-%dT%H:%M:%S+09:00")
    body = "".join(f"<url><loc>{u}</loc><lastmod>{lm}</lastmod><changefreq>hourly</changefreq></url>" for u in urls)
    body += f"<url><loc>{BASE}privacy.html</loc></url>"
    (docs / "sitemap.xml").write_text(
        f'<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{body}</urlset>\n',
        encoding="utf-8")
    return urls
