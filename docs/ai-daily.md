# Claude Code 정기 세션: 공지 AI 정리 절차

매일 아침 예약 작업으로 시작되는 Claude Code 세션이 이 문서를 따른다. 사용자의 Claude 구독으로 돌아가므로 API 비용이 들지 않는다.
앞 단계(GitHub Actions `공지 수집`)가 새 공지를 `--no-ai`로 저장해 두면(`ai_done: false`), 이 세션이 포스터·첨부까지 읽고 내용을 채운다.

## 지킬 것

- `CLAUDE.md`의 규칙(robots.txt, 요청 간격, 포털 수집 금지)을 그대로 지킨다. 자료는 아래 명령으로만 받는다.
- 공지 본문, 이미지, 첨부에 실제로 적힌 내용만 쓴다. 확인할 수 없는 값은 `null`로 두고 `missing_info`에 이유를 적는다.
- `notices.json`, `web/notices.js`, 코드는 고치지 않는다. 결과 파일 `ai-results/latest.json` 하나만 커밋한다. `main`에 반영하는 일은 GitHub Actions(`AI 정리 반영`)가 한다.
- PR을 만들거나 합치지 않는다.

## 순서

1. 준비
   ```bash
   git fetch origin main && git reset --hard origin/main
   pip install -q -r requirements.txt
   ```
2. 정리할 글의 자료 받기
   ```bash
   python notice_crawler.py --export-pending work/
   ```
   "글 0개"면 할 일이 없다. 커밋하지 말고 "정리할 새 공지 없음"이라고 보고하고 끝낸다.
3. `work/pending.json`의 글마다 `work/<id>/` 안의 파일을 모두 읽는다.
   - `body.txt`: 본문과 본문 링크
   - `image*.png|jpg`: 본문 포스터. Read 도구로 이미지를 직접 본다.
   - `attach*.pdf|png|jpg`: 첨부. PDF도 Read 도구로 읽는다.
   - `attach*.txt`: HWP 첨부에서 뽑은 텍스트
   - `pending.json`의 `notes`: 받지 못한 자료. 해당 내용은 `missing_info`에 그대로 옮긴다.
4. 글마다 아래 형식의 객체를 만들어 JSON 목록으로 `ai-results/latest.json`에 쓴다(기존 파일은 덮어쓴다).
   ```json
   {
     "id": "155300",
     "short_title": "카드에 쓸 짧은 제목(30자 안팎, 기관 말머리 제외)",
     "category": "장학금 | 공모전·대회 | 교육·특강 | 취업·채용 | 창업 | 행사·체험 | 할인·자격증 | 학사·수업 | 기타",
     "summary": "학생 입장에서 무엇을 얻는지 1~2문장",
     "benefits": ["금액, 할인율, 제공 내용 등. 없으면 빈 목록"],
     "eligibility": "대상 또는 null",
     "apply_start": "YYYY-MM-DD 또는 null",
     "apply_end": "YYYY-MM-DD 또는 null",
     "event_dates": "행사·교육 일정(자유 형식) 또는 null",
     "event_end": "행사·교육·대회 마지막 날 YYYY-MM-DD 또는 null",
     "always_open": false,
     "info_only": false,
     "how_to_apply": "신청 방법 또는 null",
     "apply_links": ["본문 링크나 이미지에 글자로 적힌 주소만"],
     "contact": "문의처 또는 null",
     "missing_info": ["확인하지 못한 것과 이유"]
   }
   ```
   - 날짜에 연도가 없으면 작성일 기준으로 자연스러운 연도를 붙인다. 제목에 적힌 기간도 근거로 쓴다.
   - QR 코드는 주소를 읽어 내지 말고 `how_to_apply`에 "QR 코드로 신청"이라고 적는다.
   - 신청할 것이 없는 단순 안내(학사 변경, 수강 제한)는 `info_only: true`, 상시 모집·상시 혜택은 `always_open: true`.
   - 모든 값은 한국어로 짧고 분명하게 쓴다.
5. 검사
   ```bash
   python notice_crawler.py --import-ai ai-results/latest.json --check
   git checkout -- notices.json web/notices.js 2>/dev/null || true
   ```
   오류가 나오면 결과 파일을 고쳐 다시 검사한다.
6. 결과 파일만 커밋하고 지금 세션의 브랜치로 push한다.
   ```bash
   git add ai-results/latest.json
   git commit -m "AI 정리 결과 $(TZ=Asia/Seoul date +%F)"
   git push -u origin HEAD
   ```
   push하면 GitHub Actions `AI 정리 반영`이 `main`에 합치고 이 브랜치를 지운다.
7. 정리한 글 수와 각 글의 제목·상태를 짧게 보고한다.
