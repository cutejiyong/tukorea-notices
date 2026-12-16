# tukorea-notices

한국공학대학교 공지에서 학생이 받을 수 있는 **혜택·활동**(장학금, 공모전, 교육, 취업, 할인 등)을 모아 보기 쉽게 정리하는 프로토타입입니다.

지금은 컴퓨터공학부 **학부공지(201번 게시판)**만 수집합니다. 학교 robots.txt에서 크롤링을 허용한 게시판이 여기뿐이기 때문입니다. 본문 텍스트뿐 아니라 포스터 이미지와 첨부 PDF·HWP까지 Claude로 읽어서 정리합니다.

## 동작 방식

1. 학부공지 목록에서 글을 수집합니다.
2. 글마다 본문, 본문 이미지, 첨부파일을 내려받습니다.
3. Claude(비전 + PDF 입력)가 카테고리, 혜택, 대상, 신청기간, 신청방법, 문의처를 JSON으로 추출합니다.
4. 마감일을 기준으로 `마감임박 / 신청가능 / 상시 / 확인필요 / 안내 / 마감` 상태를 붙여 `notices.json`에 저장합니다. 페이지용으로 `web/notices.js`도 함께 만듭니다.
5. GitHub Actions가 매일 아침 이 과정을 돌리고, 새로 신청할 수 있는 혜택이 생기면 GitHub 이슈로 알려 줍니다.

## 실행

```bash
pip install -r requirements.txt
export ANTHROPIC_API_KEY=sk-ant-...     # Windows: set ANTHROPIC_API_KEY=...

python notice_crawler.py --limit 3      # 테스트: 3개만 처리
python notice_crawler.py                # 목록 1페이지 전체
python notice_crawler.py --pages 3      # 3페이지까지
python notice_crawler.py --refresh      # 이미 처리한 글도 다시 분석
python notice_crawler.py --dry-run      # API 키 없이 수집·다운로드만 점검
```

### 포털 공지 직접 넣기

포털은 로그인이 필요하고 수집이 금지돼 있어서 자동으로 읽지 않습니다. 대신 공지를 복사해 파일로 저장하거나 붙여넣으면 같은 형식으로 정리해 목록에 추가합니다.

```bash
python notice_crawler.py --paste 공지.txt --title "국가장학금 1차 신청" --url "https://portal.tukorea.ac.kr/..."
pbpaste | python notice_crawler.py --paste -     # macOS: 클립보드에서 바로
```

주의: 저장소와 페이지가 공개라서, 넣은 공지의 요약도 공개됩니다. 개인 정보가 담긴 공지는 넣지 마세요.

### 매일 자동 실행과 알림 (기본: API 비용 없음)

아침 08:23 Claude Code 예약 세션(사용자 구독)이 `docs/ai-daily.md`대로 아래 순서를 한 번에 이끕니다. 각 단계는 `tools/gh_workflow.sh`로 GitHub Actions를 실행하고 끝날 때까지 기다립니다.

| 순서 | 누가 | 하는 일 |
|---|---|---|
| 1 | GitHub Actions `공지 수집` (`crawl.yml`) | 새 공지의 제목·날짜·링크를 규칙으로 정리(`--no-ai`)해 `main`에 저장한다 |
| 2 | 예약 세션 | 새 공지의 본문·포스터·첨부를 읽고 `ai-results/latest.json`을 자기 브랜치에 push |
| 3 | GitHub Actions `AI 정리 반영` (`ai-merge.yml`) | 결과를 검증해 `main`의 `notices.json`에 합치고 세션 브랜치를 지운다 |
| 4 | GitHub Actions `페이지 배포` (`pages.yml`) | 사이트를 갱신하고, 지난 알림 이후 새로 들어온 신청 가능 혜택이 있으면 "새 혜택 알림" 이슈를 연다(`published.json`에 알린 글을 기록해 두 번 알리지 않음) |

- GitHub의 예약 실행(cron)은 이 저장소에서 한 번도 돌지 않아(2026-12-14~16) 예약 세션이 직접 실행하도록 바꿨습니다. 워크플로의 cron(수집 22:03·00:33, 배포 09:03·09:33)은 예비로 남겨 두었고, 겹쳐 돌아도 결과는 같습니다.
- 알림 이슈는 저장소 주인에게 배정됩니다. GitHub 앱을 깔아 두면 휴대폰으로 알림이 옵니다.
- 밤에 모은 글을 아침에 AI 정리까지 마친 뒤 한 번에 올리므로, 알림과 사이트에는 혜택·기간·대상이 채워진 상태로 나옵니다(사용자 결정, 2026-12-15).
- 구독 사용량이 부족해 예약 세션이 못 돈 날은, 다음 세션이 밀린 글을 함께 정리합니다.
- (선택) Secrets에 `ANTHROPIC_API_KEY`를 넣으면 `공지 수집`이 Claude API로 바로 정리합니다(공지 1건에 약 4센트).
4. (선택) Settings > Pages > Source를 "GitHub Actions"로 바꾸면 `web/` 페이지가 `https://<아이디>.github.io/tukorea-notices/`에 올라가고, 수집이 끝날 때마다 다시 배포됩니다.

- HWP 첨부는 `olefile`로 본문 텍스트를 직접 읽습니다(배포용 암호화 HWP는 읽지 못합니다).
- 모델은 `claude-sonnet-5-5`가 기본입니다. 비용을 줄이려면 `CLAUDE_MODEL=claude-haiku-5-5`로 실행하세요.
- 한 번 처리한 글은 다음 실행 때 건너뜁니다.

## 수집 원칙

- robots.txt에서 허용된 경로(`/bbs/ce/201/`)만 읽습니다. 요청할 때마다 robots.txt 규칙을 확인해, 다른 게시판에 올라간 첨부처럼 허용 범위 밖 주소는 받지 않고 "읽지 못함"으로 기록합니다.
- 요청 사이에 1.5초 간격을 둡니다.
- 로그인이 필요한 포털은 수집하지 않습니다.

## 저장소 구성

- `notice_crawler.py`, `requirements.txt`: 수집과 AI 추출
- `notices.json`: 정리 결과. `web/notices.js`는 같은 데이터를 페이지가 읽는 형태로 만든 파일
- `web/index.html`: 혜택 카드 페이지 (`notices.js`를 읽음, 파일로 바로 열어도 동작). 목록 카드에는 요약·기간·대상만 보이고, "상세 보기"(`#n-공지번호`)를 누르면 포스터·혜택·신청 방법·첨부가 나온다. 포스터는 학교 서버의 원본 이미지를 그대로 띄운다(저장소에 복사하지 않음). PDF 첨부는 수집할 때 쪽별 그림(`web/pdf/<글번호>/`, 파일당 앞 2쪽. 3쪽 이상이면 1쪽 전체와 2쪽 앞부분만 흐리게 보여주고 첨부파일 받기로 안내)으로 바꿔 두고 상세 화면에 함께 보여준다.
- `.github/workflows/`: 매일 수집·알림(`crawl.yml`), 페이지 배포(`pages.yml`)
- `CLAUDE.md`: Claude Code 작업 규칙과 다음 할 일
- `docs/conversation-summary.md`: 기획 대화 요약 (robots.txt 조사, 공지 분석, 디자인, 학교 문의)
- `docs/email-draft.md`: 학교 문의 메일 초안

## 다음 단계

- [x] `notices.json`을 카드 형태로 보여주는 화면 (마감 임박순, 카테고리 필터)
- [x] 포털 공지를 붙여넣으면 정리해 주는 기능 (`--paste`)
- [x] 정기 실행 및 새 혜택 알림 (GitHub Actions + 이슈)
- [ ] 학교 답변(또는 공모전 수상) 이후 수집 범위 확장
