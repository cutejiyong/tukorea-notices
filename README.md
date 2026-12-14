# tukorea-notices

한국공학대학교 공지에서 학생이 받을 수 있는 **혜택·활동**(장학금, 공모전, 교육, 취업, 할인 등)을 모아 보기 쉽게 정리하는 프로토타입입니다.

지금은 컴퓨터공학부 **학부공지(201번 게시판)**만 수집합니다. 학교 robots.txt에서 크롤링을 허용한 게시판이 여기뿐이기 때문입니다. 본문 텍스트뿐 아니라 포스터 이미지와 첨부 PDF·HWP까지 Claude로 읽어서 정리합니다.

## 동작 방식

1. 학부공지 목록에서 글을 수집합니다.
2. 글마다 본문, 본문 이미지, 첨부파일을 내려받습니다.
3. Claude(비전 + PDF 입력)가 카테고리, 혜택, 대상, 신청기간, 신청방법, 문의처를 JSON으로 추출합니다.
4. 마감일을 기준으로 `마감임박 / 신청가능 / 상시 / 확인필요 / 마감` 상태를 붙여 `notices.json`에 저장합니다.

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

- HWP 첨부는 `olefile`로 본문 텍스트를 직접 읽습니다(배포용 암호화 HWP는 읽지 못합니다).
- 모델은 `claude-sonnet-5-5`가 기본입니다. 비용을 줄이려면 `CLAUDE_MODEL=claude-haiku-5-5`로 실행하세요.
- 한 번 처리한 글은 다음 실행 때 건너뜁니다.

## 수집 원칙

- robots.txt에서 허용된 경로(`/bbs/ce/201/`)만 읽습니다. 요청할 때마다 robots.txt 규칙을 확인해, 다른 게시판에 올라간 첨부처럼 허용 범위 밖 주소는 받지 않고 "읽지 못함"으로 기록합니다.
- 요청 사이에 1.5초 간격을 둡니다.
- 로그인이 필요한 포털은 수집하지 않습니다.

## 저장소 구성

- `notice_crawler.py`, `requirements.txt`: 수집과 AI 추출
- `web/index.html`: 혜택 카드 페이지 (2026-12-02 수집 데이터 내장)
- `CLAUDE.md`: Claude Code 작업 규칙과 다음 할 일
- `docs/conversation-summary.md`: 기획 대화 요약 (robots.txt 조사, 공지 분석, 디자인, 학교 문의)
- `docs/email-draft.md`: 학교 문의 메일 초안

## 다음 단계

- [ ] `notices.json`을 카드 형태로 보여주는 화면 (마감 임박순, 카테고리 필터)
- [ ] 포털 공지를 붙여넣으면 정리해 주는 기능
- [ ] 정기 실행 및 새 혜택 알림
