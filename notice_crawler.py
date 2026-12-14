#!/usr/bin/env python3
"""
한국공학대학교 컴퓨터공학부 학부공지(201번 게시판) 수집 + Claude로 혜택 정보 추출

- robots.txt에서 허용된 /bbs/ce/201/ 게시판만 읽습니다.
- 본문 텍스트, 본문 이미지(포스터), 첨부 PDF/이미지/HWP를 Claude에 넣어
  카테고리·혜택·대상·신청기간·신청방법 등을 JSON으로 뽑습니다.
- 결과는 notices.json에 저장되고, 이미 처리한 글은 다음 실행 때 건너뜁니다.

사용법:
    pip install -r requirements.txt
    export ANTHROPIC_API_KEY=sk-ant-...      # Windows: set ANTHROPIC_API_KEY=...
    python notice_crawler.py                 # 목록 1페이지(최근 글 + 고정 공지)
    python notice_crawler.py --pages 3       # 3페이지까지
    python notice_crawler.py --limit 3       # 테스트용: 3개만 처리
    python notice_crawler.py --refresh       # 이미 처리한 글도 다시 분석

API 키 없이 수집만 점검:  python notice_crawler.py --dry-run --limit 3
"""

import argparse
import base64
import io
import json
import os
import re
import struct
import sys
import time
import zipfile
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urljoin, urlparse

import anthropic
import olefile
from PIL import Image
import requests
from bs4 import BeautifulSoup

# ---------------------------------------------------------------- 설정
BASE = "https://ce.tukorea.ac.kr"
LIST_URL_TEMPLATES = [
    BASE + "/bbs/ce/201/artclList.do?page={page}",
    BASE + "/ce/1850/subview.do?page={page}",
]
ARTICLE_URL = BASE + "/bbs/ce/201/{id}/artclView.do"
ARTICLE_RE = re.compile(r"/bbs/ce/201/(\d+)/artclView\.do")

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; TUK-notice-prototype/0.1; student project)"}
REQUEST_DELAY = 1.5  # 초. 학교 서버에 부담 주지 않도록 요청 사이 간격

MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-5-5")
MAX_IMAGES = 6                      # 글 하나당 Claude에 보낼 최대 이미지 수
MIN_IMAGE_SIDE = 150                # 가로·세로 모두 이보다 작으면 로고/아이콘으로 보고 건너뜀
MAX_IMAGE_BYTES = 5 * 1024 * 1024   # Claude API 이미지 1장 제한
MAX_PDF_BYTES = 30 * 1024 * 1024
MAX_BODY_CHARS = 15000

CATEGORIES = ["장학금", "공모전·대회", "교육·특강", "취업·채용", "창업", "행사·체험",
              "할인·자격증", "학사·수업", "기타"]

session = requests.Session()
session.headers.update(HEADERS)


# ---------------------------------------------------------------- robots.txt
_robots_cache: dict[str, list[tuple[bool, str, re.Pattern]]] = {}


def _robots_rules(host_url: str) -> list[tuple[bool, str, re.Pattern]]:
    """User-agent: * 그룹의 Allow/Disallow 규칙을 (허용여부, 원문, 정규식)으로 읽는다."""
    if host_url in _robots_cache:
        return _robots_cache[host_url]
    rules: list[tuple[bool, str, re.Pattern]] = []
    try:
        time.sleep(REQUEST_DELAY)
        r = session.get(host_url + "/robots.txt", timeout=30)
        if r.status_code >= 500:
            rules = [(False, "/", re.compile(""))]  # 서버 오류면 전체 금지로 본다
        elif r.ok:
            active = False
            for line in r.text.splitlines():
                line = line.split("#", 1)[0].strip()
                if ":" not in line:
                    continue
                key, val = (x.strip() for x in line.split(":", 1))
                key = key.lower()
                if key == "user-agent":
                    active = val == "*"
                elif active and key in ("allow", "disallow") and val:
                    pat = re.escape(val).replace(r"\*", ".*")
                    if pat.endswith(r"\$"):
                        pat = pat[:-2] + "$"
                    rules.append((key == "allow", val, re.compile(pat)))
    except requests.RequestException:
        rules = [(False, "/", re.compile(""))]
    _robots_cache[host_url] = rules
    return rules


def robots_allowed(url: str) -> bool:
    """가장 길게 일치하는 규칙을 따른다(같으면 Allow 우선). 규칙이 없으면 허용."""
    u = urlparse(url)
    path = u.path + (f"?{u.query}" if u.query else "")
    best = None
    for allow, raw, pat in _robots_rules(f"{u.scheme}://{u.netloc}"):
        if pat.match(path) and (best is None or len(raw) > len(best[1])
                                or (len(raw) == len(best[1]) and allow)):
            best = (allow, raw)
    return best is None or best[0]


# ---------------------------------------------------------------- 수집
def http_get(url: str) -> requests.Response:
    if not robots_allowed(url):
        raise requests.RequestException(f"robots.txt에서 허용하지 않는 주소라 건너뜀: {url}")
    time.sleep(REQUEST_DELAY)
    r = session.get(url, timeout=30)
    r.raise_for_status()
    return r


def fetch_article_ids(pages: int) -> list[str]:
    """목록 페이지에서 글 번호를 순서대로 모은다(고정 공지 포함, 중복 제거)."""
    ids: list[str] = []
    for page in range(1, pages + 1):
        found: list[str] = []
        for tmpl in LIST_URL_TEMPLATES:
            try:
                r = http_get(tmpl.format(page=page))
            except requests.RequestException as e:
                print(f"  ! 목록 요청 실패 ({tmpl.format(page=page)}): {e}")
                continue
            found = ARTICLE_RE.findall(r.text)
            if found:
                break
        if not found:
            print(f"  ! {page}페이지에서 글을 찾지 못했어요. 목록 주소/구조를 확인하세요.")
        for i in found:
            if i not in ids:
                ids.append(i)
    return ids


def first(soup, selectors):
    for sel in selectors:
        node = soup.select_one(sel)
        if node:
            return node
    return None


def parse_article(article_id: str) -> dict:
    url = ARTICLE_URL.format(id=article_id)
    r = http_get(url)
    r.encoding = r.encoding or "utf-8"
    soup = BeautifulSoup(r.text, "html.parser")

    title_node = first(soup, [".view-title", ".artclViewTitle", "h2.title"])
    if title_node is None:
        title = soup.title.get_text(strip=True) if soup.title else ""
    elif title_node.name == "meta":
        title = title_node.get("content", "")
    else:
        title = title_node.get_text(" ", strip=True)

    posted = None
    date_node = soup.select_one(".view-util dl.write dd")  # 등록일 (수정일은 dl.modify)
    if date_node:
        m = re.search(r"(\d{4})[.\-](\d{1,2})[.\-](\d{1,2})", date_node.get_text())
        if m:
            posted = "{}-{:02d}-{:02d}".format(*map(int, m.groups()))
    page_text = soup.get_text("\n", strip=True)
    m = None if posted else re.search(r"(?:작성일|등록일)\s*[:：]?\s*(\d{4}[.\-]\d{1,2}[.\-]\d{1,2})", page_text)
    if m:
        posted = m.group(1).replace(".", "-")

    content = first(soup, [".view-con", ".artclView", ".artclContents", ".bbs_view"]) or soup.body
    body_text = content.get_text("\n", strip=True)[:MAX_BODY_CHARS]

    images = []
    for img in content.find_all("img"):
        src = img.get("src") or ""
        if not src or src.startswith("data:"):
            continue
        full = urljoin(url, src)
        if full not in images:
            images.append(full)

    attachments = []
    seen = set()
    file_area = soup.select_one(".view-file") or soup
    for a in file_area.find_all("a", href=re.compile(r"download\.do")):
        href = urljoin(url, a["href"])
        if href in seen:
            continue
        seen.add(href)
        name = a.get_text(" ", strip=True) or a.get("title", "") or "첨부파일"
        attachments.append({"name": name, "url": href})

    return {"id": article_id, "url": url, "title": title, "posted": posted,
            "body_text": body_text, "images": images, "attachments": attachments}


# ---------------------------------------------------------------- 파일 처리
def download(url: str, notes: list[str] | None = None, label: str = "") -> bytes | None:
    try:
        return http_get(url).content
    except requests.RequestException as e:
        print(f"    ! 다운로드 실패: {url} ({e})")
        if notes is not None:
            reason = "수집 허용 범위(robots.txt) 밖" if "robots.txt" in str(e) else "다운로드 실패"
            notes.append(f"{reason}이라 읽지 못함: {label or url}")
        return None


def shrink_image(data: bytes) -> bytes | None:
    """5MB를 넘는 이미지를 JPEG로 다시 압축하고, 그래도 크면 조금씩 줄인다."""
    try:
        img = Image.open(io.BytesIO(data)).convert("RGB")
        for _ in range(6):
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=85)
            if buf.tell() <= MAX_IMAGE_BYTES:
                return buf.getvalue()
            img = img.resize((int(img.width * 0.8), int(img.height * 0.8)))
    except Exception:
        pass
    return None


def image_media_type(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG"):
        return "image/png"
    if data.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if data.startswith(b"GIF8"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def hwp_to_text(data: bytes) -> str | None:
    """HWP 5.0 문서의 본문 문단 텍스트를 뽑는다(olefile 사용, 배포용 암호화 문서는 불가)."""
    import zlib
    try:
        ole = olefile.OleFileIO(io.BytesIO(data))
    except Exception as e:
        print(f"    ! HWP 열기 실패: {e}")
        return None
    try:
        header = ole.openstream("FileHeader").read()
        compressed = bool(header[36] & 1)
        sections = sorted((e for e in ole.listdir() if e[0] == "BodyText"),
                          key=lambda e: int(re.sub(r"\D", "", e[1]) or 0))
        paras: list[str] = []
        for entry in sections:
            raw = ole.openstream(entry).read()
            if compressed:
                raw = zlib.decompress(raw, -15)
            pos = 0
            while pos + 4 <= len(raw):
                hdr = struct.unpack_from("<I", raw, pos)[0]
                pos += 4
                tag, size = hdr & 0x3FF, (hdr >> 20) & 0xFFF
                if size == 0xFFF:
                    size = struct.unpack_from("<I", raw, pos)[0]
                    pos += 4
                if tag == 67:  # HWPTAG_PARA_TEXT
                    paras.append(_hwp_para_text(raw[pos:pos + size]))
                pos += size
        text = "\n".join(p for p in paras if p.strip())
        return re.sub(r"[ \t]+", " ", text).strip() or None
    except Exception as e:
        print(f"    ! HWP 변환 실패: {e}")
        return None
    finally:
        ole.close()


def _hwp_para_text(buf: bytes) -> str:
    out, i, n = [], 0, len(buf) // 2
    while i < n:
        c = struct.unpack_from("<H", buf, i * 2)[0]
        if c >= 32:
            out.append(chr(c))
            i += 1
        elif c in (10, 13):
            out.append("\n")
            i += 1
        elif c == 9:
            out.append("\t")
            i += 8
        elif c in (0, 24, 25, 26, 27, 28, 29, 30, 31):
            i += 1
        else:  # 확장/인라인 컨트롤(표, 그림 등)은 8글자 크기
            i += 8
    return "".join(out)


def hwpx_to_text(data: bytes) -> str | None:
    try:
        texts = []
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for n in sorted(z.namelist()):
                if n.startswith("Contents/section") and n.endswith(".xml"):
                    xml = z.read(n).decode("utf-8", errors="ignore")
                    texts.append(re.sub(r"<[^>]+>", " ", xml))
        return re.sub(r"\s+", " ", " ".join(texts)).strip() or None
    except Exception as e:
        print(f"    ! HWPX 변환 실패: {e}")
        return None


def build_content_blocks(article: dict) -> tuple[list[dict], list[str]]:
    """Claude에 보낼 content 블록(이미지/PDF/텍스트)과 처리 메모를 만든다."""
    blocks: list[dict] = []
    notes: list[str] = []
    extra_texts: list[str] = []
    image_count = 0

    def add_image(data: bytes, label: str):
        nonlocal image_count
        if image_count >= MAX_IMAGES:
            return
        mt = image_media_type(data)
        if not mt:
            return
        try:
            w, h = Image.open(io.BytesIO(data)).size
            if w < MIN_IMAGE_SIDE and h < MIN_IMAGE_SIDE:
                return  # 로고·아이콘 (QR 코드처럼 작은 파일이어도 충분히 크면 남긴다)
        except Exception:
            pass
        if len(data) > MAX_IMAGE_BYTES:
            data, mt = shrink_image(data), "image/jpeg"
            if data is None:
                notes.append(f"이미지가 5MB를 넘고 줄이지 못해 제외: {label}")
                return
        blocks.append({"type": "image", "source": {
            "type": "base64", "media_type": mt, "data": base64.b64encode(data).decode()}})
        image_count += 1

    # 본문 이미지(포스터)
    for img_url in article["images"]:
        data = download(img_url, notes, "본문 이미지")
        if data:
            add_image(data, img_url)

    # 첨부파일
    for att in article["attachments"]:
        name = att["name"]
        ext = Path(name.split("?")[0]).suffix.lower()
        if ext not in {".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".hwp", ".hwpx"}:
            notes.append(f"지원하지 않는 첨부 형식이라 제외: {name}")
            continue
        data = download(att["url"], notes, name)
        if not data:
            continue
        if ext == ".pdf":
            if len(data) > MAX_PDF_BYTES:
                notes.append(f"PDF가 너무 커서 제외: {name}")
                continue
            blocks.append({"type": "document", "title": name, "source": {
                "type": "base64", "media_type": "application/pdf",
                "data": base64.b64encode(data).decode()}})
        elif ext in {".hwp", ".hwpx"}:
            text = hwp_to_text(data) if ext == ".hwp" else hwpx_to_text(data)
            if text:
                extra_texts.append(f"[첨부 {name}]\n{text[:8000]}")
            else:
                notes.append(f"HWP 내용을 읽지 못함: {name}")
        else:
            add_image(data, name)

    att_names = ", ".join(a["name"] for a in article["attachments"]) or "없음"
    text = (
        f"게시판: 한국공학대학교 컴퓨터공학부 학부공지\n"
        f"제목: {article['title']}\n"
        f"작성일: {article['posted'] or '알 수 없음'}\n"
        f"원문: {article['url']}\n"
        f"첨부파일 목록: {att_names}\n\n"
        f"[본문 텍스트]\n{article['body_text'] or '(본문 텍스트 없음 - 이미지 확인 필요)'}\n"
    )
    if extra_texts:
        text += "\n\n" + "\n\n".join(extra_texts)
    text += "\n\n위의 본문, 이미지, 첨부파일을 모두 읽고 save_notice 도구로 정보를 저장하세요."
    blocks.append({"type": "text", "text": text})
    return blocks, notes


# ---------------------------------------------------------------- Claude 추출
NULLABLE_STR = {"type": ["string", "null"]}

SAVE_TOOL = {
    "name": "save_notice",
    "description": "대학 공지에서 학생이 받을 수 있는 혜택/활동 정보를 구조화해 저장한다.",
    "input_schema": {
        "type": "object",
        "properties": {
            "category": {"type": "string", "enum": CATEGORIES},
            "summary": {"type": "string", "description": "학생 입장에서 무엇을 얻을 수 있는지 1~2문장 요약"},
            "benefits": {"type": "array", "items": {"type": "string"},
                         "description": "구체적인 혜택(금액, 할인율, 제공 내용 등). 없으면 빈 배열"},
            "eligibility": {**NULLABLE_STR, "description": "대상(학년, 학과, 자격 조건)"},
            "apply_start": {**NULLABLE_STR, "description": "신청 시작일 YYYY-MM-DD"},
            "apply_end": {**NULLABLE_STR, "description": "신청 마감일 YYYY-MM-DD"},
            "event_dates": {**NULLABLE_STR, "description": "행사/교육/시험 일정(자유 형식)"},
            "always_open": {"type": "boolean", "description": "상시 모집/상시 혜택이면 true"},
            "how_to_apply": {**NULLABLE_STR, "description": "신청 방법(제출 서류 포함)"},
            "apply_links": {"type": "array", "items": {"type": "string"}, "description": "신청 링크/URL"},
            "contact": {**NULLABLE_STR, "description": "문의처(부서, 전화, 이메일)"},
            "missing_info": {"type": "array", "items": {"type": "string"},
                             "description": "확인할 수 없었던 항목과 이유"},
        },
        "required": ["category", "summary", "benefits", "always_open", "missing_info"],
    },
}


def system_prompt() -> str:
    return (
        "당신은 대학생에게 학교 공지 속 혜택과 활동을 정리해 주는 도우미입니다.\n"
        f"오늘 날짜는 {date.today().isoformat()}입니다.\n"
        "규칙:\n"
        "- 공지 본문, 포스터 이미지, 첨부 PDF에 실제로 적힌 내용만 사용하고 추측하지 마세요. "
        "확인할 수 없는 항목은 null로 두고 missing_info에 적으세요.\n"
        "- 날짜에 연도가 없으면 작성일을 기준으로 가장 자연스러운 연도를 붙이세요.\n"
        "- 제목에 적힌 신청 기간(예: '신청 기간 12.1~12.13')도 근거로 사용하세요.\n"
        "- 모든 값은 한국어로, 짧고 명확하게 쓰세요."
    )


def extract_with_claude(client: anthropic.Anthropic, blocks: list[dict]) -> dict:
    attempts = [
        blocks,
        [b for b in blocks if b["type"] != "document"],  # 실패 시 PDF 제외
        [b for b in blocks if b["type"] == "text"],      # 그래도 실패 시 텍스트만
    ]
    last_err = None
    for i, content in enumerate(attempts):
        if i > 0 and len(content) == len(attempts[i - 1]):
            continue
        try:
            resp = client.messages.create(
                model=MODEL,
                max_tokens=2000,
                system=system_prompt(),
                tools=[SAVE_TOOL],
                tool_choice={"type": "tool", "name": "save_notice"},
                messages=[{"role": "user", "content": content}],
            )
            for block in resp.content:
                if block.type == "tool_use":
                    result = dict(block.input)
                    if i > 0:
                        result.setdefault("missing_info", []).append(
                            "일부 첨부파일/이미지를 처리하지 못해 제외하고 분석함")
                    return result
            raise RuntimeError("Claude 응답에 tool_use가 없습니다.")
        except anthropic.BadRequestError as e:
            last_err = e
            print(f"    ! 요청 거부됨, 범위를 줄여 재시도: {e}")
    raise RuntimeError(f"추출 실패: {last_err}")


# ---------------------------------------------------------------- 상태 계산/저장
def compute_status(item: dict, today: date) -> str:
    if item.get("always_open"):
        return "상시"
    end = item.get("apply_end")
    if not end:
        return "확인필요"
    try:
        end_date = datetime.strptime(end, "%Y-%m-%d").date()
    except ValueError:
        return "확인필요"
    if end_date < today:
        return "마감"
    if (end_date - today).days <= 7:
        return "마감임박"
    return "신청가능"


def load(path: Path) -> dict[str, dict]:
    if path.exists():
        return {item["id"]: item for item in json.loads(path.read_text(encoding="utf-8"))}
    return {}


def save(path: Path, items: dict[str, dict]):
    ordered = sorted(items.values(), key=lambda x: int(x["id"]), reverse=True)
    path.write_text(json.dumps(ordered, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description="컴퓨터공학부 학부공지 혜택 정리")
    ap.add_argument("--pages", type=int, default=1, help="읽을 목록 페이지 수 (기본 1)")
    ap.add_argument("--limit", type=int, default=0, help="새로 처리할 최대 글 수 (테스트용)")
    ap.add_argument("--out", default="notices.json", help="결과 파일 경로")
    ap.add_argument("--refresh", action="store_true", help="이미 처리한 글도 다시 분석")
    ap.add_argument("--dry-run", action="store_true",
                    help="Claude를 부르지 않고 수집·다운로드만 점검 (API 키 불필요, 결과 파일 안 씀)")
    args = ap.parse_args()

    if args.dry_run:
        client = None
    elif not os.environ.get("ANTHROPIC_API_KEY"):
        sys.exit("ANTHROPIC_API_KEY 환경변수를 먼저 설정하세요. (수집만 점검하려면 --dry-run)")
    else:
        client = anthropic.Anthropic()
    out_path = Path(args.out)
    items = load(out_path)

    print(f"목록 수집 중... ({args.pages}페이지)")
    ids = fetch_article_ids(args.pages)
    print(f"글 {len(ids)}개 발견")

    todo = [i for i in ids if args.refresh or i not in items]
    if args.limit:
        todo = todo[: args.limit]
    print(f"새로 분석할 글: {len(todo)}개 (모델: {MODEL})\n")

    for n, article_id in enumerate(todo, 1):
        try:
            article = parse_article(article_id)
            print(f"[{n}/{len(todo)}] {article['title'][:60]}")
            print(f"    본문 {len(article['body_text'])}자, 이미지 {len(article['images'])}개, "
                  f"첨부 {len(article['attachments'])}개")
            blocks, notes = build_content_blocks(article)
            if args.dry_run:
                kinds = [b["type"] for b in blocks]
                print(f"    작성일 {article['posted']}, Claude에 보낼 블록: 이미지 {kinds.count('image')}개, "
                      f"PDF {kinds.count('document')}개, 텍스트 {len(blocks[-1]['text'])}자")
                for a in article["attachments"]:
                    print(f"      첨부: {a['name']}")
                for note in notes:
                    print(f"      메모: {note}")
                continue
            extracted = extract_with_claude(client, blocks)
            if notes:
                extracted.setdefault("missing_info", []).extend(notes)
            items[article_id] = {
                "id": article_id,
                "url": article["url"],
                "title": article["title"],
                "posted": article["posted"],
                "attachments": [a["name"] for a in article["attachments"]],
                **extracted,
                "processed_at": datetime.now().isoformat(timespec="seconds"),
            }
            save(out_path, items)  # 한 건마다 저장(중간에 멈춰도 결과 보존)
        except Exception as e:
            print(f"    ! 실패: {e}")

    if args.dry_run:
        print("\n--dry-run: Claude 호출과 파일 저장을 건너뛰었습니다.")
        return

    today = date.today()
    for item in items.values():
        item["status"] = compute_status(item, today)
    save(out_path, items)

    order = {"마감임박": 0, "신청가능": 1, "상시": 2, "확인필요": 3, "마감": 4}
    print("\n=== 정리 결과 ===")
    for item in sorted(items.values(), key=lambda x: (order[x["status"]], x.get("apply_end") or "")):
        end = item.get("apply_end") or "-"
        print(f"[{item['status']:<4}] ({item['category']}) {item['title'][:45]}  마감:{end}")
    print(f"\n저장 완료: {out_path.resolve()}")


if __name__ == "__main__":
    main()
