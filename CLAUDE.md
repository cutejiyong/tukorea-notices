# tukorea-notices: Claude Code 작업 안내

한국공학대학교 공지에 흩어진 학생 혜택(장학금, 교육, 대회, 할인, 취업 등)을 모아 마감 순으로 보여주는 프로젝트다.
만든 사람은 컴퓨터공학부 학생이고, "4년 동안 공지를 주기적으로 확인하지 않아 혜택을 많이 놓쳤다"는 경험에서 시작했다.
지금까지의 대화와 결정 사항은 `docs/conversation-summary.md`에 정리돼 있다. 새 작업을 시작하기 전에 먼저 읽는다.

## 구조

- `notice_crawler.py`: 컴퓨터공학부 학부공지(201번 게시판)를 수집하고, 본문·포스터 이미지·첨부(PDF/HWP)를 Claude API로 읽어 `notices.json`에 구조화해 저장한다. 선택자는 2026-12-14 실제 사이트로 확인했다(제목 `.view-title`, 본문 `.view-con`, 첨부 `.view-file`, 등록일 `.view-util dl.write dd`). 요청마다 robots.txt 규칙을 검사해 허용 범위 밖 주소는 자동으로 건너뛴다. `--dry-run`은 API 키 없이 수집·다운로드까지만 점검한다. Claude 추출 단계는 API 키가 없어 아직 실행하지 않았다.
- `web/index.html`: 혜택 카드 페이지. 단일 HTML 파일이고 데이터는 파일 안의 `N` 배열에 들어 있다(2026-12-02 수동 수집). 상태와 D-day는 열 때마다 오늘 날짜로 다시 계산된다. 다음 단계에서 `notices.json`을 읽도록 바꿀 예정이다.
- `docs/`: 대화 요약, 학교 문의 메일 초안, 연락처.

## 반드시 지킬 것

- **robots.txt 준수**: `ce.tukorea.ac.kr`과 `www.tukorea.ac.kr`은 `/bbs/` 전체를 막고, `/bbs/ce/201/`(학부공지)와 `/bbs/ce/203/`(학부 FAQ), `/ce/`만 허용한다. `portal.tukorea.ac.kr`은 전체 금지다. 학교 허락을 받기 전에는 허용된 경로 밖을 수집하지 않는다.
- 요청 사이 간격(현재 1.5초)을 줄이지 않는다.
- 로그인이 필요한 포털은 수집하지 않는다. 학생 계정이나 비밀번호를 받는 기능은 만들지 않는다.
- 저장소는 **공개(public)**다. `ANTHROPIC_API_KEY`는 환경변수로만 쓰고 코드, `.env`, 커밋에 넣지 않는다.
- 모든 항목에 공지 원문 링크를 붙인다. 이미지에서 읽지 못한 정보는 추측하지 말고 "확인 필요"로 표시한다.

## 실행

```bash
pip install -r requirements.txt
export ANTHROPIC_API_KEY=...          # Claude Console에서 발급(구독과 별도 과금)
python notice_crawler.py --limit 3    # 테스트
```

Claude Code 클라우드 세션에서 실행하려면 환경 설정에서 두 가지를 해 둔다.
- Environment variables에 `ANTHROPIC_API_KEY=...`를 넣는다. Network secrets는 api.anthropic.com에 적용되지 않는다.
- Network access는 Limited로 두고, Allowed domains에 `ce.tukorea.ac.kr`을 추가한다.

## 다음 할 일

1. ~~선택자 확인~~(완료, `--dry-run`으로 1페이지 12건 수집 확인). 남은 일: API 키를 설정하고 `--limit 3`으로 Claude 추출을 돌려 `notices.json`을 만든다.
2. `web/index.html`이 내장 배열 대신 `notices.json`을 읽게 바꾼다.
3. 크롤러를 정기 실행하고 새 혜택이 생기면 알림을 보낸다.
4. 포털 공지를 붙여넣으면 AI가 정리해 주는 입력 기능을 만든다.
5. 학교(정보처 AI정보전략센터, 학생처 학생지원팀)의 답변에 따라 수집 범위를 넓힌다.
