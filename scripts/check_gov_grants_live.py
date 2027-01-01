#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""지원금·마감 레이더 — 실시간 공고 수집 스크립트.

공공·민간 공식 공개 페이지에서 실제 지원사업 공고를 수집해
`apps/grant-radar/data/live-grants.json` (및 GitHub Pages/file:// 겸용 `live-grants.js`,
`status.json`, `collection-log.jsonl`)로 저장한다.

수집 소스 (모두 기관이 공개한 실제 페이지·피드, 하드코딩 공고 없음)
  1. 기업마당  https://www.bizinfo.go.kr  — 중앙부처·지자체·유관기관 지원사업 공고
  2. K-Startup https://www.k-startup.go.kr — 창업지원 사업공고 모집중 목록 (실패 시 공식 RSS 폴백)
  3. 중소벤처기업부 https://www.mss.go.kr — 사업공고 게시판

실패 처리
  - 네트워크 오류·구조 변경으로 0건이면 해당 소스는 실패로 기록하고,
    직전 스냅샷(live-grants.json)의 같은 소스 항목을 그대로 유지한다(가짜 데이터 생성 금지).
  - 실행 상태는 stdout 로그 + `status.json` + `collection-log.jsonl` 에 남긴다.

사용
  python3 scripts/check_gov_grants_live.py
  python3 scripts/check_gov_grants_live.py --bizinfo-pages 3 --no-enrich
"""
from __future__ import annotations

import argparse
import datetime as dt
import html as html_lib
import json
import os
import re
import sys
import time
import warnings
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Iterable

try:
    import requests
    from requests import Session
except ImportError:  # pragma: no cover
    print("[치명] requests 패키지가 필요합니다: pip install requests lxml", file=sys.stderr)
    raise SystemExit(2)

try:
    from lxml import html as LH
except ImportError:  # pragma: no cover
    print("[치명] lxml 패키지가 필요합니다: pip install lxml", file=sys.stderr)
    raise SystemExit(2)

try:
    import urllib3

    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except Exception:  # pragma: no cover
    pass

ROOT = Path(__file__).resolve().parent.parent
# 워크스페이스 구조(apps/grant-radar/)와 단독 배포 저장소 구조(data/ + index.html) 모두 지원
APP_DIR = ROOT / "apps" / "grant-radar" if (ROOT / "apps" / "grant-radar").is_dir() else ROOT
DEFAULT_OUT = APP_DIR / "data" / "live-grants.json"
KST = dt.timezone(dt.timedelta(hours=9))

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36 GrantRadarCollector/1.0"
)
HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.6",
}

BIZINFO_BASE = "https://www.bizinfo.go.kr"
BIZINFO_LIST = BIZINFO_BASE + "/web/lay1/bbs/S1T122C128/AS/74/list.do"
KSTARTUP_BASE = "https://www.k-startup.go.kr"
KSTARTUP_LIST = KSTARTUP_BASE + "/web/contents/bizpbanc-ongoing.do"
KSTARTUP_RSS = KSTARTUP_BASE + "/web/contents/rss/bizpbanc-ongoing.do"
MSS_BASE = "https://www.mss.go.kr"
MSS_LIST = MSS_BASE + "/site/smba/ex/bbs/List.do?cbIdx=310"
MSS_VIEW = MSS_BASE + "/site/smba/ex/bbs/View.do?cbIdx=310&bcIdx={bc}&parentSeq={bc}"

SOURCE_META = {
    "bizinfo": {
        "name": "기업마당",
        "desc": "중앙부처·지자체·유관기관 지원사업 공고",
        "list_url": BIZINFO_LIST,
    },
    "kstartup": {
        "name": "K-Startup",
        "desc": "창업지원포털 모집중 사업공고",
        "list_url": KSTARTUP_LIST,
    },
    "mss": {
        "name": "중소벤처기업부",
        "desc": "중소벤처기업부 사업공고",
        "list_url": MSS_LIST,
    },
}

ROLLING_PAT = re.compile(r"(예산\s*소진|소진\s*시|상시|수시|상시\s*모집|마감\s*시까지|예산\s*범위)")
DATE_PAT = re.compile(
    r"(?P<y>(?:19|20)\d{2})\s*[.\-/년]\s*(?P<m>\d{1,2})\s*[.\-/월]\s*(?P<d>\d{1,2})\s*일?"
)


# ---------------------------------------------------------------------------
# 공통 유틸
# ---------------------------------------------------------------------------


def now_kst() -> dt.datetime:
    return dt.datetime.now(tz=KST)


def iso_now() -> str:
    return now_kst().isoformat(timespec="seconds")


def clean(text: Any) -> str:
    if text is None:
        return ""
    return re.sub(r"\s+", " ", str(text).replace("\xa0", " ")).strip()


def http_get(session: Session, url: str, timeout: float, retries: int = 2) -> requests.Response:
    """GET 요청. 일시적 연결 오류는 백오프 재시도, 인증서 검증 실패 시 1회만 비검증 재시도."""
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            resp = session.get(url, headers=HEADERS, timeout=timeout)
            if resp.status_code >= 500:
                raise requests.exceptions.HTTPError(f"HTTP {resp.status_code}")
            resp.raise_for_status()
            return resp
        except requests.exceptions.SSLError:
            warnings.warn(f"TLS 검증 실패 → 비검증 재시도: {url}")
            resp = session.get(url, headers=HEADERS, timeout=timeout, verify=False)
            resp.raise_for_status()
            return resp
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout, requests.exceptions.HTTPError) as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(1.5 * (attempt + 1))
    assert last_exc is not None
    raise last_exc


def decode_body(resp: requests.Response) -> str:
    """헤더/메타에 맞춰 디코딩. 사이트별 euc-kr 혼재까지 방어."""
    raw = resp.content
    declared = (resp.encoding or "").lower()
    for enc in (declared, "utf-8", "euc-kr", "cp949"):
        if not enc or enc in ("iso-8859-1", "latin-1"):
            continue
        try:
            text = raw.decode(enc)
            if "" not in text[:2000]:
                return text
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace")


def parse_date_str(token: str) -> str | None:
    token = token.strip()
    m = DATE_PAT.search(token)
    if not m:
        m2 = re.fullmatch(r"(\d{4})(\d{2})(\d{2})", token)
        if not m2:
            return None
        y, mo, d = (int(x) for x in m2.groups())
    else:
        y, mo, d = int(m.group("y")), int(m.group("m")), int(m.group("d"))
    try:
        return dt.date(y, mo, d).isoformat()
    except ValueError:
        return None


def find_dates(text: str) -> list[str]:
    out: list[str] = []
    for m in DATE_PAT.finditer(text or ""):
        iso = parse_date_str(m.group(0))
        if iso:
            out.append(iso)
    return out


def parse_period(text: str) -> tuple[str | None, str | None, str]:
    """신청기간 문자열 → (시작일, 마감일, 상태).

    상태: open(마감일 있음) | rolling(상시·예산소진) | unknown(기간 미표기)
    """
    raw = clean(text)
    if not raw:
        return None, None, "unknown"
    dates = find_dates(raw)
    if dates:
        if len(dates) >= 2:
            start, end = dates[0], dates[1]
            if end < start:  # 표기 역전 방어
                start, end = end, start
            return start, end, "open"
        # 날짜가 하나: "~2026-12-31" 처럼 마감만 있거나 하루짜리 공고
        only = dates[0]
        if re.search(r"부터", raw) and not re.search(r"까지|~", raw):
            return only, None, "unknown"
        return None, only, "open"
    if ROLLING_PAT.search(raw):
        return None, None, "rolling"
    return None, None, "unknown"


def strip_html(text: str) -> str:
    """HTML 엔티티·태그가 텍스트로 섞여 들어온 경우 정리."""
    s = html_lib.unescape(text or "")
    s = re.sub(r"<[^>]{0,80}>", " ", s)
    return clean(s)


def extract_region(title: str) -> str:
    m = re.match(r"^\s*\[([^\]]{1,40})\]", title or "")
    if not m:
        return ""
    region = clean(m.group(1))
    # "[서울ㆍ경기ㆍ인천]" 같은 지역 표기만 채택
    if re.search(r"(서울|부산|대구|인천|광주|대전|울산|세종|경기|강원|충북|충남|전북|전남|경북|경남|제주|전국)", region):
        return region
    return ""


def deadline_sort_key(item: dict[str, Any], today: str) -> tuple:
    dl = item.get("deadline")
    status = item.get("status")
    if dl and status in ("open", "closed"):
        if status == "open" and dl >= today:
            return (0, dl, item.get("title", ""))
        return (3, dl, item.get("title", ""))  # 이미 마감(closed)
    if status == "rolling":
        return (1, "9999-12-31", item.get("title", ""))
    return (2, "9999-12-31", item.get("title", ""))


STATUS_VALUES = ("open", "closed", "rolling", "unknown")


def normalize_statuses(items: list[dict[str, Any]], today: str) -> None:
    """기준일(today, KST) 기준으로 각 항목의 status를 제자리 정규화한다.

    - open인데 마감일(deadline)이 today보다 이전 → closed(이미 마감)
    - open인데 마감일이 없거나 YYYY-MM-DD 형식이 아니면 → unknown
    rolling(상시·소진시)·unknown(기간 미표기)은 그대로 둔다.
    """
    for it in items:
        if it.get("status") != "open":
            continue
        dl = it.get("deadline")
        if not dl or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(dl)):
            it["status"] = "unknown"
        elif str(dl) < today:
            it["status"] = "closed"


def compute_counts_by_status(items: list[dict[str, Any]], today: str) -> dict[str, int]:
    """최종 항목 배열에서 상태별 카운트를 직접 계산한다.

    counts_by_status 메타가 항목의 status와 항상 1:1로 맞도록 하는 단일 계산원.
    due_within_7d = 오늘이나 앞으로 7일 안(0 <= 오늘로부터 남은 일수 <= 7)에
    마감하는 open 공고 수.
    """
    counts = {"open": 0, "closed": 0, "rolling": 0, "unknown": 0, "due_within_7d": 0}
    today_d = dt.date.fromisoformat(today)
    for it in items:
        status = it.get("status")
        if status not in STATUS_VALUES:
            status = "unknown"
        counts[status] += 1
        if status == "open" and it.get("deadline"):
            try:
                delta = (dt.date.fromisoformat(str(it["deadline"])) - today_d).days
            except ValueError:
                continue
            if 0 <= delta <= 7:
                counts["due_within_7d"] += 1
    return counts


# ---------------------------------------------------------------------------
# 1) 기업마당 (bizinfo.go.kr)
# ---------------------------------------------------------------------------


def fetch_bizinfo(pages: int, session: Session, timeout: float, log) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for page in range(1, max(1, pages) + 1):
        url = f"{BIZINFO_LIST}?cpage={page}"
        resp = http_get(session, url, timeout)
        text = decode_body(resp)
        doc = LH.fromstring(text)
        rows = doc.xpath("//table[1]//tbody/tr")
        page_count = 0
        for tr in rows:
            tds = tr.xpath("./td")
            if len(tds) < 7:
                continue
            cells = [clean(td.text_content()) for td in tds]
            if not cells[2] or not cells[0].isdigit():
                continue
            href = tr.xpath(".//a/@href")
            href = href[0] if href else ""
            m_id = re.search(r"pblancId=([A-Za-z0-9_]+)", href)
            if not m_id:
                continue
            pblanc_id = m_id.group(1)
            item_id = f"bizinfo:{pblanc_id}"
            if item_id in seen:
                continue
            seen.add(item_id)

            title = cells[2]
            period_text = cells[3]
            start, end, status = parse_period(period_text)
            # 목록 페이지 쿼리(페이지·검색조건)를 떼고 상세 공고의 정규 주소로 저장
            link = f"{BIZINFO_BASE}/sii/siia/selectSIIA200Detail.do?pblancId={pblanc_id}"
            items.append(
                {
                    "id": item_id,
                    "source": "bizinfo",
                    "source_name": SOURCE_META["bizinfo"]["name"],
                    "title": title,
                    "category": cells[1] or "기타",
                    "region": extract_region(title),
                    "ministry": cells[4],
                    "agency": cells[5],
                    "start_date": start,
                    "deadline": end,
                    "period_text": period_text,
                    "registered_date": parse_date_str(cells[6]) or cells[6],
                    "status": status,
                    "url": link,
                    "summary": "",
                    "apply_method": "",
                    "contact": "",
                    "tags": [],
                    "enriched": False,
                }
            )
            page_count += 1
        log(f"[bizinfo] 목록 {page}페이지 → {page_count}건")
        if page_count == 0:
            break
        time.sleep(0.25)
    return items


def enrich_bizinfo_item(item: dict[str, Any], session: Session, timeout: float) -> dict[str, Any]:
    time.sleep(0.35)  # 기관 서버 부담을 줄이기 위한 간격
    resp = http_get(session, item["url"], timeout)
    doc = LH.fromstring(decode_body(resp))
    info: dict[str, str] = {}
    for li in doc.xpath("//div[contains(@class,'support_project_detail')]//li"):
        key = clean(" ".join(li.xpath("./span[contains(@class,'s_title')]/text()")))
        val = clean(" ".join(li.xpath("./div[contains(@class,'txt')]//text()")))
        if key and val and key not in info:
            info[key] = val
    tag_text = clean(" ".join(doc.xpath("//div[contains(@class,'hashtagInfo_list')]//text()")))
    tags = [t for t in dict.fromkeys(re.findall(r"#[^\s#]+", tag_text))]
    return {
        "summary": info.get("사업개요", "")[:320],
        "apply_method": info.get("사업신청 방법", "")[:240],
        "contact": info.get("문의처", "")[:200],
        "tags": tags[:14],
        "enriched": True,
    }


# ---------------------------------------------------------------------------
# 2) K-Startup (k-startup.go.kr)
# ---------------------------------------------------------------------------


def _parse_kstartup_html(text: str) -> list[dict[str, Any]]:
    doc = LH.fromstring(text)
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for li in doc.xpath("//li[.//a[contains(@href,'go_view(')]]"):
        href = li.xpath(".//a[contains(@href,'go_view(')]/@href")
        if not href:
            continue
        m = re.search(r"go_view\((\d+)\)", href[0])
        if not m:
            continue
        sn = m.group(1)
        item_id = f"kstartup:{sn}"
        if item_id in seen:
            continue
        title = clean(" ".join(li.xpath(".//p[contains(@class,'tit')]//text()")))
        if not title:
            continue
        flags = [clean(x.text_content()) for x in li.xpath(".//span[contains(@class,'flag')]")]
        bottom = [clean(x.text_content()) for x in li.xpath(".//div[contains(@class,'bottom')]/span[contains(@class,'list')]")]
        DAY_MARK = re.compile(r"^(D-\d+|D-DAY|오늘\s*마감|오늘마감|마감임박|내일마감|마감)$", re.I)
        categories = [f for f in flags if f and f not in ("공공", "민간") and not DAY_MARK.match(f)]
        dday_text = next((f for f in flags if DAY_MARK.match(f)), "")
        meta: dict[str, str] = {}
        org = ""
        for token in bottom:
            if token == title:
                continue
            if token.startswith("등록일자"):
                meta["registered"] = token.replace("등록일자", "").strip()
            elif token.startswith("시작일자"):
                meta["start"] = token.replace("시작일자", "").strip()
            elif token.startswith("마감일자"):
                meta["end"] = token.replace("마감일자", "").strip()
            elif token.startswith("조회"):
                continue
            elif not org:
                org = token
        deadline = parse_date_str(meta.get("end", "")) if meta.get("end") else None
        start_date = parse_date_str(meta.get("start", "")) if meta.get("start") else None
        registered = parse_date_str(meta.get("registered", "")) if meta.get("registered") else None
        if deadline:
            status = "open"
            period_text = f"{start_date or ''} ~ {deadline}".strip(" ~")
            period_text = f"{start_date} ~ {deadline}" if start_date else f"~ {deadline}"
        else:
            status = "rolling" if "상시" in title or "예산" in title else "unknown"
            period_text = "마감일 미표기 (공고문 확인)"
        seen.add(item_id)
        items.append(
            {
                "id": item_id,
                "source": "kstartup",
                "source_name": SOURCE_META["kstartup"]["name"],
                "title": title,
                "category": categories[0] if categories else "창업",
                "region": extract_region(title),
                "ministry": org or "창업진흥원",
                "agency": org or "",
                "doc_no": "",
                "start_date": start_date,
                "deadline": deadline,
                "period_text": period_text,
                "dday_text": dday_text,
                "registered_date": registered or "",
                "status": status,
                "url": f"{KSTARTUP_LIST}?schM=view&pbancSn={sn}",
                "summary": "",
                "apply_method": "",
                "contact": "",
                "tags": categories[:4],
                "enriched": False,
            }
        )
    return items


def _parse_kstartup_rss(text: str, limit: int) -> list[dict[str, Any]]:
    doc = LH.fromstring(text)
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for it in doc.xpath("//item"):
        title = clean(" ".join(it.xpath("./title//text()")))
        link = clean(" ".join(it.xpath("./link//text()")))
        pub = clean(" ".join(it.xpath("./pubDate//text()")))
        author = clean(" ".join(it.xpath("./author//text()")))
        if not title or not link:
            continue
        m = re.search(r"(?:id|pbancSn)=(\d+)", link)
        item_id = f"kstartup:{m.group(1)}" if m else f"kstartup:rss:{abs(hash(link)) % 10**9}"
        if item_id in seen:
            continue
        seen.add(item_id)
        registered = ""
        try:
            from email.utils import parsedate_to_datetime

            registered = parsedate_to_datetime(pub).astimezone(KST).date().isoformat()
        except Exception:
            pass
        safe_link = link.replace("http://", "https://")
        items.append(
            {
                "id": item_id,
                "source": "kstartup",
                "source_name": SOURCE_META["kstartup"]["name"],
                "title": title,
                "category": "창업",
                "region": extract_region(title),
                "ministry": author or "창업진흥원",
                "agency": author or "",
                "doc_no": "",
                "start_date": None,
                "deadline": None,
                "period_text": "마감일 미표기 (공고문 확인)",
                "registered_date": registered,
                "status": "unknown",
                "url": safe_link,
                "summary": "",
                "apply_method": "",
                "contact": "",
                "tags": [],
                "enriched": False,
                "from_rss": True,
            }
        )
        if len(items) >= limit:
            break
    return items


def fetch_kstartup(pages: int, session: Session, timeout: float, log) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for page in range(1, max(1, pages) + 1):
        url = KSTARTUP_LIST if page == 1 else f"{KSTARTUP_LIST}?page={page}&pbancClssCd="
        resp = http_get(session, url, timeout)
        page_items = _parse_kstartup_html(decode_body(resp))
        new_cnt = 0
        for it in page_items:
            if it["id"] in seen:
                continue
            seen.add(it["id"])
            items.append(it)
            new_cnt += 1
        log(f"[kstartup] 목록 {page}페이지 → {new_cnt}건")
        if new_cnt == 0:
            break
        time.sleep(0.25)

    if not items:
        # HTML 구조가 바뀐 경우 공식 RSS로 폴백
        log("[kstartup] HTML 0건 → 공식 RSS 폴백 시도")
        resp = http_get(session, KSTARTUP_RSS, timeout)
        items = _parse_kstartup_rss(decode_body(resp), limit=40)
        log(f"[kstartup] RSS 폴백 → {len(items)}건 (마감일 미포함)")
    return items


# ---------------------------------------------------------------------------
# 3) 중소벤처기업부 사업공고 (mss.go.kr)
# ---------------------------------------------------------------------------


def fetch_mss(pages: int, session: Session, timeout: float, log) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for page in range(1, max(1, pages) + 1):
        url = MSS_LIST if page == 1 else f"{MSS_LIST}&pageIndex={page}"
        resp = http_get(session, url, timeout)
        doc = LH.fromstring(decode_body(resp))
        page_count = 0
        for tr in doc.xpath("//table//tr[@onclick]"):
            onclick = tr.get("onclick") or ""
            m = re.search(r"doBbsFView\(\s*'310'\s*,\s*'(\d+)'", onclick)
            if not m:
                continue
            bc = m.group(1)
            item_id = f"mss:{bc}"
            if item_id in seen:
                continue
            title = clean(" ".join(tr.xpath(".//a[contains(@class,'pc-detail')]//text()")))
            if not title:
                title = clean(" ".join(tr.xpath("./td[2]//text()"))).split(" 담당부서")[0]
            if not title:
                continue
            tds = tr.xpath("./td")
            registered = ""
            for td in reversed(tds):
                d = parse_date_str(clean(td.text_content()))
                if d and re.match(r"^\d{4}[.\-/]\d{1,2}[.\-/]\d{1,2}$", clean(td.text_content())):
                    registered = d
                    break
            kv = _dl_map(tr)
            seen.add(item_id)
            items.append(
                {
                    "id": item_id,
                    "source": "mss",
                    "source_name": SOURCE_META["mss"]["name"],
                    "title": title,
                    "category": "사업공고",
                    "region": extract_region(title),
                    "ministry": "중소벤처기업부",
                    "agency": kv.get("담당부서", ""),
                    "doc_no": kv.get("공고번호", ""),
                    "start_date": None,
                    "deadline": None,
                    "period_text": "신청기간 미표기 (공고문 확인)",
                    "registered_date": registered,
                    "status": "unknown",
                    "url": MSS_VIEW.format(bc=bc),
                    "summary": "",
                    "apply_method": "",
                    "contact": "",
                    "tags": [],
                    "enriched": False,
                }
            )
            page_count += 1
        log(f"[mss] 목록 {page}페이지 → {page_count}건")
        if page_count == 0:
            break
        time.sleep(0.25)
    return items


def _dl_map(node) -> dict[str, str]:
    out: dict[str, str] = {}
    for dl in node.xpath(".//dl"):
        dt_txt = clean(" ".join(dl.xpath("./dt//text()")))
        dd_txt = clean(" ".join(dl.xpath("./dd//text()")))
        if dt_txt and dd_txt and dt_txt not in out:
            out[dt_txt] = dd_txt
    return out


def enrich_mss_item(item: dict[str, Any], session: Session, timeout: float) -> dict[str, Any]:
    resp = http_get(session, item["url"], timeout)
    doc = LH.fromstring(decode_body(resp))
    bv_list = doc.xpath("//div[contains(@class,'board_view')]")
    if not bv_list:
        return {"enriched": True}
    bv = bv_list[0]
    kv: dict[str, str] = {}
    for th in bv.xpath(".//th"):
        label = clean(th.text_content())
        td = th.xpath("following-sibling::td[1]")
        if label and td:
            val = clean(td[0].text_content())
            if val and label not in kv:
                kv[label] = val
    for k, v in _dl_map(bv).items():
        kv.setdefault(k, v)
    content = strip_html(" ".join(bv.xpath(".//div[contains(@class,'view_contents')]//text()")))
    period_text = kv.get("신청기간", "")
    start, end, status = parse_period(period_text)
    if not period_text.strip() or not re.search(r"\d", period_text):
        period_text = "신청기간 미표기 (공고문 확인)"
        status = "unknown"
    kw_text = kv.get("키워드", "")
    tags = [t.strip() for t in re.split(r"[,/·]", kw_text) if t.strip()][:8]
    return {
        "start_date": start,
        "deadline": end,
        "period_text": period_text,
        "status": status,
        "doc_no": kv.get("공고번호", item.get("doc_no", "")),
        "agency": kv.get("담당부서", item.get("agency", "")),
        "registered_date": parse_date_str(kv.get("등록일", "")) or item.get("registered_date", ""),
        "summary": content[:320],
        "tags": tags,
        "enriched": True,
    }


# ---------------------------------------------------------------------------
# 상세 보강 (동시 요청 제한)
# ---------------------------------------------------------------------------


def enrich_items(items: list[dict[str, Any]], source: str, limit: int, session_factory, timeout: float, workers: int, log) -> int:
    if limit <= 0:
        return 0
    today = now_kst().date().isoformat()
    candidates = [it for it in items if not it.get("enriched")]
    if source == "bizinfo":
        # 마감 임박·마감일 있는 공고 우선 보강
        candidates.sort(key=lambda it: (0 if it.get("deadline") else 1, it.get("deadline") or "9999-12-31"))
    else:
        candidates.sort(key=lambda it: (it.get("registered_date") or ""), reverse=True)
    targets = candidates[:limit]
    if not targets:
        return 0
    done = 0
    if source == "bizinfo":
        workers = min(workers, 2)  # 기업마당은 동시 요청을 2개 이하로 제한
    workers = max(1, min(workers, len(targets)))
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {}
        for it in targets:
            sess = session_factory()
            fn = enrich_bizinfo_item if source == "bizinfo" else enrich_mss_item
            futs[ex.submit(fn, it, sess, timeout)] = it
        for fut in as_completed(futs):
            it = futs[fut]
            try:
                patch = fut.result()
                it.update({k: v for k, v in patch.items() if v not in (None, "", []) or k in ("deadline", "start_date", "status")})
                it["enriched"] = True
                done += 1
            except Exception as exc:  # 상세 실패는 목록 정보만으로 유지
                log(f"[{source}] 상세 보강 실패 {it.get('id')}: {type(exc).__name__}: {str(exc)[:90]}")
                it["enriched"] = False
    return done


# ---------------------------------------------------------------------------
# 저장·상태
# ---------------------------------------------------------------------------


def load_previous(out_path: Path) -> dict[str, Any] | None:
    if not out_path.exists():
        return None
    try:
        return json.loads(out_path.read_text(encoding="utf-8"))
    except Exception:
        return None


def write_outputs(out_path: Path, payload: dict[str, Any], status: dict[str, Any]) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    tmp = out_path.with_suffix(".json.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, out_path)

    # file:// 로 index.html 을 열어도 데이터가 보이도록 동일 스냅샷을 JS로도 저장
    js_path = out_path.with_name("live-grants.js")
    js_payload = text.replace("</", "<\\/")
    js_path.write_text(
        "/* 자동 생성: scripts/check_gov_grants_live.py — 직접 수정하지 마세요 */\n"
        f"window.__GRANT_RADAR_DATA__ = {js_payload};\n",
        encoding="utf-8",
    )

    status_path = out_path.with_name("status.json")
    status_path.write_text(json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8")

    log_path = out_path.with_name("collection-log.jsonl")
    line = json.dumps(
        {
            "ts": status["last_run_kst"],
            "ok": status["ok"],
            "duration_ms": status["duration_ms"],
            "total_items": status["total_items"],
            "by_status": status["by_status"],
            "sources": [
                {k: s[k] for k in ("id", "status", "items", "enriched", "elapsed_ms", "used_cache", "error")}
                for s in status["sources"]
            ],
        },
        ensure_ascii=False,
    )
    prev_lines: list[str] = []
    if log_path.exists():
        try:
            prev_lines = log_path.read_text(encoding="utf-8").splitlines()
        except Exception:
            prev_lines = []
    prev_lines.append(line)
    log_path.write_text("\n".join(prev_lines[-60:]) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# 메인
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="지원금·마감 레이더 실시간 공고 수집기")
    ap.add_argument("--out", default=str(DEFAULT_OUT), help="출력 JSON 경로")
    ap.add_argument("--bizinfo-pages", type=int, default=2, help="기업마당 목록 페이지 수 (15건/페이지)")
    ap.add_argument("--kstartup-pages", type=int, default=2, help="K-Startup 목록 페이지 수 (15건/페이지)")
    ap.add_argument("--mss-pages", type=int, default=1, help="중소벤처기업부 목록 페이지 수 (10건/페이지)")
    ap.add_argument("--enrich-bizinfo", type=int, default=12, help="기업마당 상세 보강 건수(태그·요약)")
    ap.add_argument("--enrich-mss", type=int, default=10, help="중소벤처기업부 상세 보강 건수(신청기간)")
    ap.add_argument("--timeout", type=float, default=20.0, help="HTTP 타임아웃(초)")
    ap.add_argument("--workers", type=int, default=4, help="상세 보강 동시 요청 수")
    ap.add_argument("--no-enrich", action="store_true", help="상세 페이지 보강 생략")
    ap.add_argument(
        "--disable",
        default="",
        help="수집을 끌 소스 id 목록(쉼표 구분: bizinfo,kstartup,mss) — 폴백 동작 점검용",
    )
    args = ap.parse_args(argv)
    disabled = {x.strip() for x in args.disable.split(",") if x.strip()}

    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = (ROOT / out_path).resolve()
    started = time.time()
    run_ts = iso_now()
    today = now_kst().date().isoformat()

    def log(msg: str) -> None:
        ts = now_kst().strftime("%H:%M:%S")
        print(f"[{ts}] {msg}", flush=True)

    log("지원금·마감 레이더 수집 시작")
    log(f"출력: {out_path}")

    def new_session() -> Session:
        s = requests.Session()
        s.headers.update(HEADERS)
        return s

    previous = load_previous(out_path)
    prev_items_by_source: dict[str, list[dict[str, Any]]] = {}
    if previous and isinstance(previous.get("items"), list):
        for it in previous["items"]:
            src = it.get("source", "")
            prev_items_by_source.setdefault(src, []).append(it)

    jobs = [
        ("bizinfo", lambda: fetch_bizinfo(args.bizinfo_pages, new_session(), args.timeout, log)),
        ("kstartup", lambda: fetch_kstartup(args.kstartup_pages, new_session(), args.timeout, log)),
        ("mss", lambda: fetch_mss(args.mss_pages, new_session(), args.timeout, log)),
    ]

    all_items: list[dict[str, Any]] = []
    source_status: list[dict[str, Any]] = []

    for source, fn in jobs:
        if source in disabled:
            fn = (lambda _s=source: (_ for _ in ()).throw(RuntimeError(f"--disable 로 건너뜀 ({_s})")))
        s_status: dict[str, Any] = {
            "id": source,
            "name": SOURCE_META[source]["name"],
            "desc": SOURCE_META[source]["desc"],
            "list_url": SOURCE_META[source]["list_url"],
            "status": "error",
            "items": 0,
            "enriched": 0,
            "elapsed_ms": 0,
            "error": None,
            "used_cache": False,
            "cache_items": 0,
        }
        t0 = time.time()
        items: list[dict[str, Any]] = []
        try:
            items = fn()
            if not items:
                raise RuntimeError("수집 0건 (페이지 구조 변경 가능성)")
        except Exception as exc:
            err = f"{type(exc).__name__}: {str(exc)[:180]}"
            s_status["error"] = err
            log(f"[{source}] 실패 — {err}")
            cached = prev_items_by_source.get(source, [])
            if cached:
                items = [dict(c) for c in cached]
                s_status["used_cache"] = True
                s_status["cache_items"] = len(items)
                s_status["status"] = "cached"
                log(f"[{source}] 직전 스냅샷 {len(items)}건 유지 (가짜 데이터 생성 안 함)")
            else:
                items = []

        if items and not s_status["used_cache"]:
            # 상세 보강
            enriched = 0
            if not args.no_enrich:
                limit = args.enrich_bizinfo if source == "bizinfo" else (args.enrich_mss if source == "mss" else 0)
                try:
                    enriched = enrich_items(items, source, limit, new_session, args.timeout, args.workers, log)
                except Exception as exc:
                    log(f"[{source}] 상세 보강 중 오류 — 목록 데이터로 계속: {type(exc).__name__}: {str(exc)[:100]}")
            s_status["enriched"] = enriched
            s_status["status"] = "ok"
            # 중소벤처기업부는 상세에서 신청기간을 가져오므로 상태 재계산 불필요(아이템에 반영됨)
            log(f"[{source}] OK {len(items)}건" + (f" (상세 보강 {enriched}건)" if enriched else ""))

        s_status["items"] = len(items)
        s_status["elapsed_ms"] = int((time.time() - t0) * 1000)
        source_status.append(s_status)
        all_items.extend(items)

    # 중복 제거(같은 id) 및 정렬
    dedup: dict[str, dict[str, Any]] = {}
    for it in all_items:
        dedup.setdefault(it["id"], it)
    merged = list(dedup.values())
    for it in merged:
        it.setdefault("collected_at", run_ts)
    # 기준일(today) 기준 상태 정규화: 마감일이 지난 open 공고는 closed로 전환한다.
    normalize_statuses(merged, today)
    merged.sort(key=lambda it: deadline_sort_key(it, today))

    by_source = {s["id"]: s["items"] for s in source_status}
    # 메타 카운트는 항상 최종 항목 배열에서 직접 계산한다(항목 ↔ 메타 100% 일치).
    by_status = compute_counts_by_status(merged, today)
    soon7 = by_status["due_within_7d"]

    ok_any = any(s["status"] in ("ok", "cached") for s in source_status) and len(merged) > 0
    duration_ms = int((time.time() - started) * 1000)

    payload = {
        "schema_version": 1,
        "service": "지원금·마감 레이더 2027",
        "generated_at": run_ts,
        "updated_at": run_ts,
        "generated_date_kst": today,
        "total": len(merged),
        "counts_by_source": by_source,
        "counts_by_status": by_status,
        "sources": [
            {
                "id": s["id"],
                "name": s["name"],
                "desc": s["desc"],
                "list_url": s["list_url"],
                "status": s["status"],
                "items": s["items"],
                "enriched": s["enriched"],
                "used_cache": s["used_cache"],
                "error": s["error"],
            }
            for s in source_status
        ],
        "note": "각 기관 공개 페이지에서 자동 수집한 실제 공고 스냅샷입니다. 최종 신청 조건·마감은 원문 공고를 확인하세요.",
        "items": merged,
    }

    status = {
        "last_run_kst": run_ts,
        "ok": ok_any,
        "duration_ms": duration_ms,
        "total_items": len(merged),
        "by_status": by_status,
        "counts_by_source": by_source,
        "output": str(out_path.relative_to(ROOT)) if out_path.is_relative_to(ROOT) else str(out_path),
        "sources": source_status,
    }

    if merged:
        write_outputs(out_path, payload, status)
        log(f"저장 완료: {out_path} (총 {len(merged)}건 · 마감 7일 내 {soon7}건 · {duration_ms / 1000:.1f}s)")
    else:
        log("수집된 공고가 0건이고 직전 스냅샷도 없음 — 파일을 쓰지 않습니다.")

    for s in source_status:
        flag = "OK" if s["status"] == "ok" else s["status"].upper()
        log(f"  · {s['name']}: {flag} {s['items']}건, {s['elapsed_ms']}ms" + (f", 오류={s['error']}" if s["error"] else ""))

    if not ok_any:
        log("결과: 실패 (모든 소스 오류 또는 0건)")
        return 1
    log("결과: 성공")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
