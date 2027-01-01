#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apps/grant-radar/index.html 검증 스크립트.

브라우저 없이(quickjs 엔진 + 최소 DOM 스텁) 다음을 확인한다.
  1. HTML 구조: 필수 요소 id, 외부 프레임워크/원격 스크립트 없음, 모바일 viewport
  2. 인라인 JS 문법 오류 0건 (quickjs 평가)
  3. 실제 수집 데이터(live-grants.json)로 init() 실행 → 카드 렌더링 결과 확인
  4. 필터(키워드/분야/출처/마감 D-Day/저장함) 순수 함수 결과 일치
  5. .ics 생성: VEVENT 수, 알림 3종, CRLF, 줄 접기(<=75옥텟), 긴 한글 제목 라운드트립
  6. 유료 구독 안내 문구(9,900원·선착순·비공식 안내) 존재

사용: python3 scripts/verify_grant_radar.py
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import quickjs
from lxml import html as LH

ROOT = Path(__file__).resolve().parent.parent
# 워크스페이스 구조(apps/grant-radar/)와 단독 배포 저장소 구조 모두 지원
APP_DIR = ROOT / "apps" / "grant-radar" if (ROOT / "apps" / "grant-radar").is_dir() else ROOT
INDEX = APP_DIR / "index.html"
DATA = APP_DIR / "data" / "live-grants.json"

PASS = 0
FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}" + (f" — {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"  FAIL  {name}" + (f" — {detail}" if detail else ""))


def main() -> int:
    html_text = INDEX.read_text(encoding="utf-8")
    data = json.loads(DATA.read_text(encoding="utf-8"))
    items = data["items"]
    today = data.get("generated_date_kst") or data["generated_at"][:10]

    print("== 1. HTML 구조 ==")
    doc = LH.fromstring(html_text)
    required_ids = [
        "q", "field-filter", "source-filter", "sort-select", "window-chips",
        "include-expired", "saved-ics-btn", "grant-list", "empty-state", "empty-reset",
        "result-count", "stat-active", "stat-week", "stat-urgent", "stat-saved",
        "status-pill", "status-text", "toast", "pricing", "cta-kmong", "cta-mail",
        "foot-updated", "foot-sources", "guide", "faq",
    ]
    missing = [i for i in required_ids if not doc.xpath(f"//*[@id='{i}']")]
    check("필수 요소 id 모두 존재", not missing, f"누락={missing}" if missing else f"{len(required_ids)}개")
    check("viewport 메타 존재", bool(doc.xpath("//meta[@name='viewport']")))
    check("lang=ko", doc.get("lang") == "ko")
    scripts = doc.xpath("//script")
    src_scripts = [s.get("src") for s in scripts if s.get("src")]
    ga_scripts = [s for s in src_scripts if str(s).startswith("https://www.googletagmanager.com/gtag/js?id=G-")]
    other_scripts = [s for s in src_scripts if s not in ga_scripts and s != "./data/live-grants.js"]
    check("외부 스크립트는 로컬 데이터 1개 + GA4 gtag.js 1개뿐", len(ga_scripts) == 1 and other_scripts == [] and "https://www.googletagmanager.com/gtag/js?id=G-1C61SWYGK1" in src_scripts, f"src={src_scripts}")
    remote_links = [l for l in doc.xpath("//link/@href") if str(l).startswith("http")]
    check("원격 CSS·폰트 링크 없음", not remote_links, f"{remote_links}")
    check("iframe/외부 프레임워크 없음", not doc.xpath("//iframe"))
    check("모바일 반응형 미디어쿼리 존재", "@media (max-width:640px)" in html_text and "@media (max-width:960px)" in html_text)

    print("== 2. 수집 데이터 스키마·출처 검증 ==")
    check("items 1건 이상", len(items) > 0, f"{len(items)}건")
    ids = [it.get("id") for it in items]
    check("공고 id 중복 없음", len(ids) == len(set(ids)), f"고유 {len(set(ids))}건")
    hosts = {"bizinfo": "bizinfo.go.kr", "kstartup": "k-startup.go.kr", "mss": "mss.go.kr"}
    bad_host = [it.get("id") for it in items if hosts.get(it.get("source"), "###") not in str(it.get("url", ""))]
    check("모든 공고 링크가 해당 기관 공식 도메인", not bad_host, f"불일치={bad_host[:3]}")
    bad_dl = [it.get("id") for it in items if it.get("deadline") and not re.match(r"^\d{4}-\d{2}-\d{2}$", str(it.get("deadline")))]
    check("마감일 형식 YYYY-MM-DD", not bad_dl, f"불일치={bad_dl[:3]}")
    no_title = [it.get("id") for it in items if not str(it.get("title", "")).strip()]
    check("모든 공고 제목 존재", not no_title)
    bad_src = [it.get("id") for it in items if it.get("source") not in hosts]
    check("source 값이 수집 소스 중 하나", not bad_src)
    fake_tokens = ["샘플공고", "테스트공고", "가짜", "lorem ipsum", "placeholder"]
    blob = json.dumps(items, ensure_ascii=False).lower()
    fake_hit = [t for t in fake_tokens if t in blob]
    check("하드코딩 가짜 공고 문자열 없음", not fake_hit, f"{fake_hit}")
    js_path = APP_DIR / "data" / "live-grants.js"
    check("live-grants.js(file:// 폴백) 존재", js_path.exists() and js_path.stat().st_size > 1000, f"{js_path.stat().st_size if js_path.exists() else 0} bytes")
    js_ctx = quickjs.Context()
    js_ctx.eval("var window = globalThis;")
    js_ctx.eval(js_path.read_text(encoding="utf-8"))
    js_total = int(js_ctx.eval("window.__GRANT_RADAR_DATA__.items.length"))
    check("live-grants.js 데이터 = live-grants.json", js_total == len(items), f"{js_total} / {len(items)}")
    status_path = APP_DIR / "data" / "status.json"
    status = json.loads(status_path.read_text(encoding="utf-8")) if status_path.exists() else {}
    check("status.json 존재·성공 기록", bool(status) and status.get("ok") is True and status.get("total_items") == len(items), f"ok={status.get('ok')} total={status.get('total_items')}")
    src_names = [s.get("name") for s in data.get("sources", [])]
    check("3개 소스 메타 존재", len(src_names) == 3, f"{src_names}")

    print("== 2-1. 상태·집계 정합성 (기준일 " + today + ") ==")
    from collections import Counter
    status_counts = Counter(it.get("status") for it in items)
    bad_status = [it.get("id") for it in items if it.get("status") not in ("open", "closed", "rolling", "unknown")]
    check("모든 항목 status가 open/closed/rolling/unknown 중 하나", not bad_status, f"이상={bad_status[:3]}")
    expired_open = [it.get("id") for it in items if it.get("status") == "open" and it.get("deadline") and it["deadline"] < today]
    check("마감일이 기준일보다 지난 open 공고 0건", not expired_open, f"{len(expired_open)}건 {expired_open[:3]}")
    open_nodate = [it.get("id") for it in items if it.get("status") == "open" and not it.get("deadline")]
    check("open 공고는 모두 마감일 보유", not open_nodate, f"{open_nodate[:3]}")
    closed_future = [it.get("id") for it in items if it.get("status") == "closed" and (not it.get("deadline") or it["deadline"] >= today)]
    check("closed 공고는 모두 기준일 이전 마감", not closed_future, f"{closed_future[:3]}")
    cbs = data.get("counts_by_status") or {}
    for st in ("open", "closed", "rolling", "unknown"):
        check(f"counts_by_status['{st}'] == 항목 status '{st}' 수", cbs.get(st) == status_counts.get(st, 0), f"메타={cbs.get(st)} 항목={status_counts.get(st, 0)}")
    status_sum = sum(int(cbs.get(st, 0)) for st in ("open", "closed", "rolling", "unknown"))
    check("counts_by_status 상태 합 == total == 항목 수", status_sum == data.get("total") == len(items), f"합={status_sum} total={data.get('total')} 항목={len(items)}")
    due7_py = sum(
        1 for it in items
        if it.get("status") == "open" and it.get("deadline")
        and 0 <= (__import__("datetime").date.fromisoformat(it["deadline"]) - __import__("datetime").date.fromisoformat(today)).days <= 7
    )
    check("counts_by_status['due_within_7d'] == open 중 7일 내 마감 수", cbs.get("due_within_7d") == due7_py, f"메타={cbs.get('due_within_7d')} 항목={due7_py}")
    src_counts = Counter(it.get("source") for it in items)
    cbsrc = data.get("counts_by_source") or {}
    check("counts_by_source == 항목 출처 집계", all(cbsrc.get(k) == v for k, v in src_counts.items()) and sum(cbsrc.values()) == len(items), f"메타={cbsrc} 항목={dict(src_counts)}")
    check("기준일 메타(generated_date_kst) = today", today == data.get("generated_date_kst"), str(data.get("generated_date_kst")))

    print("== 3. 구독·안내 문구 ==")
    plain = re.sub(r"<[^>]+>", " ", html_text)
    plain = re.sub(r"\s+", " ", plain)
    for kw in ["9,900", "선착순 30명", "키워드 맞춤 알림", "공식 서비스가 아닙니다", "보장하지 않", "크몽", "spbm921@gmail.com", "D-7", "언제든 해지"]:
        check(f"문구 포함: {kw}", kw in plain)
    kmong_href = doc.xpath("//*[@id='cta-kmong']/@href")
    check("크몽 CTA 링크", bool(kmong_href) and "kmong.com" in kmong_href[0], kmong_href[0] if kmong_href else "")
    mail_href = doc.xpath("//*[@id='cta-mail']/@href")
    check("메일 CTA 링크", bool(mail_href) and mail_href[0].startswith("mailto:spbm921@gmail.com"), mail_href[0][:60] if mail_href else "")

    print("== 4. JS 문법·실행 (quickjs + DOM 스텁) ==")
    inline = [s.text for s in scripts if not s.get("src") and s.text]
    js = max(inline, key=len)
    check("인라인 스크립트 추출", len(js) > 5000, f"{len(js)}자")

    ctx = quickjs.Context()
    stub = r"""
    var __els = {};
    function makeEl(id){
      return {
        id: id, _html: "", _text: "", className: "", value: "", checked: false, disabled: false,
        style: {}, attrs: {}, listeners: {},
        set innerHTML(v){ this._html = String(v); },
        get innerHTML(){ return this._html; },
        set textContent(v){ this._text = String(v); },
        get textContent(){ return this._text; },
        setAttribute: function(k, v){ this.attrs[k] = String(v); },
        getAttribute: function(k){ return this.attrs[k] !== undefined ? this.attrs[k] : null; },
        addEventListener: function(t, fn){ (this.listeners[t] = this.listeners[t] || []).push(fn); },
        appendChild: function(){}, removeChild: function(){}, click: function(){},
        querySelector: function(){ return null; }, querySelectorAll: function(){ return []; }
      };
    }
    var window = globalThis;
    window.__GRANT_RADAR_TEST__ = true;
    var document = {
      readyState: "complete",
      body: makeEl("body"),
      getElementById: function(id){ if (!__els[id]) __els[id] = makeEl(id); return __els[id]; },
      querySelectorAll: function(sel){
        if (sel.indexOf("#window-chips") === 0) {
          return ["all","7","14","30","nodate","saved"].map(function(w){
            var e = makeEl("chip-" + w); e.attrs["data-window"] = w; return e;
          });
        }
        return [];
      },
      addEventListener: function(){},
      createElement: function(t){ return makeEl(t); }
    };
    var localStorage = { _d: {}, getItem: function(k){ return this._d[k] === undefined ? null : this._d[k]; }, setItem: function(k, v){ this._d[k] = String(v); } };
    var setTimeout = function(fn, ms){ return 1; };
    var clearTimeout = function(id){};
    """
    try:
        ctx.eval(stub)
        ctx.eval(js)
        syntax_ok = True
    except Exception as exc:  # noqa: BLE001
        syntax_ok = False
        print(f"  JS 오류: {exc}")
    check("JS 평가(문법) 오류 0건", syntax_ok)
    if not syntax_ok:
        return 1

    ctx.eval("var __TEST_DATA__ = " + json.dumps(data, ensure_ascii=False).replace("\u2028", "\\u2028").replace("\u2029", "\\u2029") + ";")
    init_ok = ctx.eval("GrantRadar.init(__TEST_DATA__)")
    check("GrantRadar.init(실제 데이터) 성공", bool(init_ok))

    check("state.items 수 = JSON total", int(ctx.eval("GrantRadar.state.items.length")) == len(items), f"{ctx.eval('GrantRadar.state.items.length')} / {len(items)}")
    check("today = generated_date_kst", str(ctx.eval("GrantRadar.state.today")) == today, str(ctx.eval("GrantRadar.state.today")))

    # 렌더링 결과 확인
    list_html = str(ctx.eval("document.getElementById('grant-list').innerHTML"))
    rendered = list_html.count("<article")
    # 기본 뷰(전체, 마감된 공고 제외) 기대 건수
    def expired(it):
        dl = it.get("deadline")
        return bool(dl) and dl < today
    expected_default = sum(1 for it in items if not expired(it))
    check("카드 렌더링 건수 = 모집 중 공고 수", rendered == expected_default, f"렌더 {rendered} / 기대 {expected_default}")
    sample_titles = [it["title"] for it in items if not expired(it)][:5]
    found = sum(1 for t in sample_titles if t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;") in list_html)
    check("실제 공고 제목이 HTML에 반영", found >= min(3, len(sample_titles)), f"{found}/{len(sample_titles)} 샘플 일치")
    check("D-Day 배지 렌더링", ("badge dday" in list_html) and ("D-" in list_html or "오늘 마감" in list_html))
    check("저장 버튼·캘린더 버튼 렌더링", list_html.count('data-action="save"') == rendered and list_html.count('data-action="ics"') == rendered)
    check("통계 stat-active 값 일치", str(ctx.eval("document.getElementById('stat-active').textContent")) == str(expected_default), str(ctx.eval("document.getElementById('stat-active').textContent")))
    week = sum(1 for it in items if it.get("deadline") and 0 <= (int((__import__("datetime").date.fromisoformat(it["deadline"]) - __import__("datetime").date.fromisoformat(today)).days)) <= 7)
    week_js = str(ctx.eval("document.getElementById('stat-week').textContent"))
    check("통계 stat-week 값 일치", week_js == str(week), f"{week_js} / {week}")
    check("상태 배지에 최근 수집 시각 표시", "KST" in str(ctx.eval("document.getElementById('status-text').innerHTML")))

    print("== 5. 필터 함수 검증 ==")
    all_open = ctx.eval("GrantRadar.filterItems(GrantRadar.state.items, {q:'', field:'all', source:'all', window:'all', includeExpired:false, sort:'deadline'}, GrantRadar.state.today)")
    check("필터: 전체(모집 중) 건수 일치", int(ctx.eval("GrantRadar.filterItems(GrantRadar.state.items, {q:'', field:'all', source:'all', window:'all', includeExpired:false, sort:'deadline'}, GrantRadar.state.today).length")) == expected_default)
    n7 = int(ctx.eval("GrantRadar.filterItems(GrantRadar.state.items, {q:'', field:'all', source:'all', window:'7', includeExpired:false, sort:'deadline'}, GrantRadar.state.today).length"))
    py7 = sum(1 for it in items if it.get("deadline") and 0 <= (__import__("datetime").date.fromisoformat(it["deadline"]) - __import__("datetime").date.fromisoformat(today)).days <= 7)
    check("필터: 7일 내 마감 건수 일치", n7 == py7, f"{n7} / {py7}")
    n14 = int(ctx.eval("GrantRadar.filterItems(GrantRadar.state.items, {q:'', field:'all', source:'all', window:'14', includeExpired:false, sort:'deadline'}, GrantRadar.state.today).length"))
    py14 = sum(1 for it in items if it.get("deadline") and 0 <= (__import__("datetime").date.fromisoformat(it["deadline"]) - __import__("datetime").date.fromisoformat(today)).days <= 14)
    check("필터: 14일 내 마감 건수 일치", n14 == py14, f"{n14} / {py14}")
    nodate = int(ctx.eval("GrantRadar.filterItems(GrantRadar.state.items, {q:'', field:'all', source:'all', window:'nodate', includeExpired:false, sort:'deadline'}, GrantRadar.state.today).length"))
    py_nodate = sum(1 for it in items if not it.get("deadline"))
    check("필터: 상시·기간확인 건수 일치", nodate == py_nodate, f"{nodate} / {py_nodate}")
    # 키워드
    qn = int(ctx.eval("GrantRadar.filterItems(GrantRadar.state.items, {q:'창업', field:'all', source:'all', window:'all', includeExpired:false, sort:'deadline'}, GrantRadar.state.today).length"))
    py_qn = 0
    for it in items:
        if expired(it):
            continue
        hay = " ".join(str(it.get(k, "") or "") for k in ("title", "summary", "ministry", "agency", "region", "category", "period_text", "doc_no", "source_name")).lower()
        hay += " " + " ".join(it.get("tags") or []).lower()
        if "창업" in hay:
            py_qn += 1
    check("필터: 키워드 '창업' 건수 일치", qn == py_qn, f"{qn} / {py_qn}")
    # 분야 / 출처
    top_cat = max(set(it.get("category", "") for it in items), key=lambda c: sum(1 for x in items if x.get("category") == c))
    ncat = int(ctx.eval("GrantRadar.filterItems(GrantRadar.state.items, {q:'', field:" + json.dumps(top_cat, ensure_ascii=False) + ", source:'all', window:'all', includeExpired:false, sort:'deadline'}, GrantRadar.state.today).length"))
    pycat = sum(1 for it in items if it.get("category") == top_cat and not expired(it))
    check(f"필터: 분야 '{top_cat}' 건수 일치", ncat == pycat, f"{ncat} / {pycat}")
    nsrc = int(ctx.eval("GrantRadar.filterItems(GrantRadar.state.items, {q:'', field:'all', source:'kstartup', window:'all', includeExpired:false, sort:'deadline'}, GrantRadar.state.today).length"))
    pysrc = sum(1 for it in items if it.get("source") == "kstartup" and not expired(it))
    check("필터: 출처 kstartup 건수 일치", nsrc == pysrc, f"{nsrc} / {pysrc}")
    # 정렬: 마감 임박순 첫 항목이 가장 이른 마감일
    first_deadline = str(ctx.eval("GrantRadar.filterItems(GrantRadar.state.items, {q:'', field:'all', source:'all', window:'all', includeExpired:false, sort:'deadline'}, GrantRadar.state.today)[0].deadline"))
    open_deadlines = sorted(it["deadline"] for it in items if it.get("deadline") and not expired(it))
    check("정렬: 마감 임박순", first_deadline == open_deadlines[0], f"{first_deadline} / {open_deadlines[0]}")

    print("== 6. 저장(localStorage)·캘린더(.ics) 검증 ==")
    # 저장 토글: 마감일 있는 첫 공고 사용 (localStorage 저장 → 재초기화 후 복원 확인)
    ctx.eval("localStorage._d = {}; GrantRadar.state.saved = {}; var __DL_ITEM = GrantRadar.state.items.find(function(x){ return !!x.deadline; }); GrantRadar.toggleSave(__DL_ITEM);")
    saved_count = int(ctx.eval("Object.keys(GrantRadar.state.saved).length"))
    check("toggleSave → 저장 상태 1건", saved_count == 1)
    ls_raw = str(ctx.eval("localStorage.getItem('grantRadar.saved.v1') || ''"))
    dl_id = str(ctx.eval("__DL_ITEM.id"))
    check("localStorage에 저장됨", dl_id in ls_raw and "savedAt" in ls_raw, f"{len(ls_raw)} bytes")
    toast_text = str(ctx.eval("document.getElementById('toast').textContent"))
    check("저장 토스트 표시", "저장" in toast_text, toast_text[:40])
    ctx.eval("GrantRadar.init(__TEST_DATA__)")
    check("재초기화(새로고침) 후 저장 공고 복원", int(ctx.eval("Object.keys(GrantRadar.state.saved).length")) == 1)
    check("저장 시 카운트 = 1", int(ctx.eval("GrantRadar.counts().saved")) == 1)
    ctx.eval("GrantRadar.state.filters.window = 'saved'; GrantRadar.renderAll();")
    saved_html = str(ctx.eval("document.getElementById('grant-list').innerHTML"))
    check("저장함 뷰 카드 렌더 1건", saved_html.count("<article") == 1 and (dl_id.replace(":", "_") in saved_html or dl_id in saved_html))
    saved_btn_disabled = bool(ctx.eval("document.getElementById('saved-ics-btn').disabled"))
    check("저장 공고 있으면 '전체 .ics' 버튼 활성화", saved_btn_disabled is False)
    ctx.eval("GrantRadar.toggleSave(__DL_ITEM)")
    check("toggleSave 재호출 → 저장 해제", int(ctx.eval("Object.keys(GrantRadar.state.saved).length")) == 0)
    ctx.eval("GrantRadar.resetFilters();")
    with_dl = [it for it in items if it.get("deadline")]
    build_info = ctx.eval(
        "JSON.stringify(GrantRadar.buildICS(GrantRadar.state.items, {now: new Date('2026-12-28T07:00:00Z'), calName: '테스트'}))"
    )
    res = json.loads(build_info)
    ics = res["ics"]
    check("buildICS VEVENT 수 = 마감일 있는 공고 수", res["count"] == len(with_dl) and ics.count("BEGIN:VEVENT") == len(with_dl), f"{res['count']} / {len(with_dl)}")
    check("buildICS VCALENDAR 시작·종료", ics.startswith("BEGIN:VCALENDAR\r\n") and ics.endswith("END:VCALENDAR\r\n"))
    check("buildICS VALARM 3종 × 건수", ics.count("BEGIN:VALARM") == len(with_dl) * 3, f"{ics.count('BEGIN:VALARM')}")
    check("buildICS에 DTSTAMP/UID/DTSTART;VALUE=DATE", ics.count("DTSTAMP:20261228T070000Z") == len(with_dl) and "UID:grant-radar-" in ics and "DTSTART;VALUE=DATE:" in ics)
    check("buildICS CRLF만 사용(단독 LF 없음)", "\n" not in ics.replace("\r\n", ""))
    # 줄 길이(옥텟) 검사
    max_octets = 0
    for line in ics.split("\r\n"):
        if line:
            max_octets = max(max_octets, len(line.encode("utf-8")))
    check("buildICS 모든 줄 <= 75 옥텟", max_octets <= 75, f"최대 {max_octets}옥텟")
    # 언폴딩 라운드트립: 접힌 줄을 펴면 원래 속성 유지
    unfolded = ics.replace("\r\n ", "")
    first_title = with_dl[0]["title"]
    escaped_title = first_title.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")
    check("buildICS 긴 한글 제목 라운드트립", ("SUMMARY:[마감] " + escaped_title) in unfolded)
    # 개별 1건 ICS (버튼 동작)
    one = json.loads(ctx.eval("JSON.stringify(GrantRadar.buildICS([GrantRadar.state.items[0]], {now: new Date('2026-12-28T07:00:00Z')}))"))
    check("단건 ICS 생성", one["count"] in (0, 1) and (one["count"] == 0 or one["ics"].startswith("BEGIN:VCALENDAR")))
    # 알림 트리거 확인
    check("알림 트리거 D-3·전날·당일", all(t in ics for t in ["TRIGGER:-P2DT15H", "TRIGGER:-PT15H", "TRIGGER:PT9H"]))
    # 마감 없는 공고는 ICS에서 제외
    nodate_item = next((it for it in items if not it.get("deadline")), None)
    if nodate_item is not None:
        zero = json.loads(ctx.eval("JSON.stringify(GrantRadar.buildICS([GrantRadar.state.saved[" + json.dumps(nodate_item["id"]) + "] || " + json.dumps(nodate_item, ensure_ascii=False) + "]))"))
        check("마감일 없는 공고는 ICS 0건", zero["count"] == 0)
    # 금지 문자 escape
    esc = str(ctx.eval("GrantRadar.icsEscape('a,b;c\\\\d\\ne')"))
    check("ICS 이스케이프 (, ; \\ 개행)", esc == "a\\,b\\;c\\\\d\\ne", esc)
    # icsFold 직접 검사 (긴 한글 줄)
    fold = str(ctx.eval("GrantRadar.icsFold('SUMMARY:' + '가'.repeat(80))"))
    flines = fold.split("\r\n")
    check("icsFold: 연속 줄은 공백으로 시작·모든 줄 ≤75옥텟", len(flines) > 1 and all(l.startswith(" ") for l in flines[1:]) and max(len(l.encode("utf-8")) for l in flines) <= 75, f"줄 {len(flines)}개, 최대 {max(len(l.encode('utf-8')) for l in flines)}옥텟")
    check("icsFold: 언폴딩 시 원문 복원", fold.replace("\r\n ", "") == "SUMMARY:" + "가" * 80)

    print("== 7. DOM 스텁 이벤트·재렌더 확인 ==")
    # 저장 토글 후 렌더 (이벤트 리스너 대신 공개 함수 경유)
    ctx.eval("GrantRadar.resetFilters()")
    reset_html = str(ctx.eval("document.getElementById('grant-list').innerHTML"))
    check("resetFilters 후 카드 재렌더", reset_html.count("<article") == expected_default)
    # 빈 결과 처리
    ctx.eval("GrantRadar.state.filters.q = 'zzzz-no-match-zzzz'; GrantRadar.state.filters.window = 'all';")
    ctx.eval("(function(){ var ev = 0; })()")
    check("필터 결과 0건 시 빈 상태 로직 존재", "empty show" in js or "empty\" + (view.length" in js or "empty show" in js)

    print()
    print(f"결과: PASS {PASS} / FAIL {FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
