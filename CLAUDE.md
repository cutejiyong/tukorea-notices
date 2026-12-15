# tukorea-notices: Claude Code 작업 안내

한국공학대학교 공지에 흩어진 학생 혜택(장학금, 교육, 대회, 할인, 취업 등)을 모아 마감 순으로 보여주는 프로젝트다.
만든 사람은 컴퓨터공학부 학생이고, "4년 동안 공지를 주기적으로 확인하지 않아 혜택을 많이 놓쳤다"는 경험에서 시작했다.
지금까지의 대화와 결정 사항은 `docs/conversation-summary.md`에 정리돼 있다. 새 작업을 시작하기 전에 먼저 읽는다.

## 구조

- `notice_crawler.py`: 컴퓨터공학부 학부공지(201번 게시판)를 수집하고, 본문·포스터 이미지·첨부(PDF/HWP)를 Claude API로 읽어 `notices.json`에 구조화해 저장한다. 선택자는 2026-12-14 실제 사이트로 확인했다(제목 `.view-title`, 본문 `.view-con`, 첨부 `.view-file`, 등록일 `.view-util dl.write dd`). 요청마다 robots.txt 규칙을 검사해 허용 범위 밖 주소는 자동으로 건너뛴다. `--dry-run`은 API 키 없이 수집·다운로드까지만 점검한다. Claude 추출 단계는 API 키가 없어 아직 실행하지 않았다.
- `notices.json` / `web/notices.js`: 정리 결과. 크롤러가 둘 다 쓴다(`notices.js`는 `window.NOTICES = [...]` 형태라 `file://`로 열어도 읽힌다). 2026-12-14 1페이지 12건은 API 키가 없어 Claude Code 세션이 직접 읽고 같은 스키마로 만들었다(`extracted_by`에 표시).
- `web/index.html`: 혜택 카드 페이지. 목록은 요약·기간·대상만, `#n-공지번호` 상세 화면에 포스터(학교 서버 원본을 그대로 표시, `images`·`attachment_links`), PDF 첨부 쪽 그림(`pdf_pages`, 크롤러가 pypdfium2로 `web/pdf/`에 만듦, 파일당 앞 2쪽, 3쪽 이상이면 2쪽은 흐림 처리, robots 허용 범위 안의 첨부만)과 나머지 정보를 둔다. `notices.js`를 읽고, 상태와 D-day는 열 때마다 오늘 날짜로 다시 계산한다. 상태 규칙은 크롤러의 `compute_status`와 같아야 한다.
- `.github/workflows/crawl.yml`: 매일 08:17·12:17·18:17(KST) 수집(GitHub 예약 실행이 가끔 빠져서 세 번), 데이터 커밋, 새 혜택이 있으면 이슈로 알림. `pages.yml`: Pages가 켜져 있으면 `web/` 배포.
- `--paste`: 포털 공지를 사용자가 직접 붙여넣어 정리한다(수집이 아니라 직접 입력이다).
- 운영은 API 비용 없이 한다(사용자 결정, 2026-12-14): GitHub Actions가 `--no-ai`로 제목·날짜·링크만 정리하고(`ai_done: false`), 매일 09:43 Claude Code 예약 세션이 `docs/ai-daily.md` 절차로 포스터·첨부를 읽어 `ai-results/latest.json`을 push하면 `ai-merge.yml`이 `main`에 합친다. 예약 세션으로 시작됐다면 `docs/ai-daily.md`를 따른다.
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

1~4번은 2026-12-14에 끝냈다(자세한 내용은 대화 요약 8~9절). 남은 것:
- 첫 자동 실행(공지 수집 → 예약 세션 → AI 정리 반영)이 이어지는지 확인한다. GitHub Actions 러너(해외)에서 학교 사이트가 열리는지도 아직 확인하지 못했다.
- API 키는 쓰지 않기로 했다. 나중에 쓰게 되면 Secrets에 넣기만 하면 된다.
- 수집 범위는 컴퓨터공학부 학부공지(201)만 유지한다. 공모전 수상이나 학교 답변 이후에 넓히는 걸 다시 검토한다(사용자 결정).
