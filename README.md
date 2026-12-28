# 지원금·마감 레이더 2027 (Grant Radar)

기업마당 · K-Startup · 중소벤처기업부 공개 페이지에서 실제 공고를 수집해
마감 임박 지원사업을 보여주는 정적 대시보드입니다. 서버·외부 프레임워크 없이
GitHub Pages(또는 어떤 정적 호스팅)에 그대로 올릴 수 있습니다.

## 구성
- `index.html` — 대시보드 (검색·분야/출처/마감 D-Day 필터, 저장(localStorage), `.ics` 캘린더 내보내기, 키워드 맞춤 알림 베타 안내)
- `data/live-grants.json` — 마지막 수집 스냅샷 (실제 공고)
- `data/live-grants.js` — 같은 스냅샷을 `file://`에서도 읽도록 감싼 파일 (자동 생성)
- `data/status.json`, `data/collection-log.jsonl` — 수집 상태·이력
- `.github/workflows/refresh-grants.yml` — 매일 09:00 KST 자동 수집 워크플로(선택)
- `scripts/check_gov_grants_live.py` — 수집 스크립트
- `scripts/verify_grant_radar.py` — 검증 스크립트 (quickjs + DOM 스텁, 브라우저 불필요)

## 갱신
```bash
python3 scripts/check_gov_grants_live.py     # 수집 → data/live-grants.json 갱신
python3 scripts/verify_grant_radar.py        # 72개 항목 검증
```

## 로컬 미리보기
```bash
python3 -m http.server 8000
# http://localhost:8000/  (index.html 파일을 직접 두 번 클릭해도 data/live-grants.js 로 동작)
```

## 안내
- 정부·기관의 공식 서비스가 아닙니다. 공고의 최종 조건·마감은 원문을 확인하세요.
- 각 기관 공개 목록만 소량 수집하며, 공고 원문 링크를 함께 표시합니다.
