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
    python notice_crawler.py --paste 공지.txt --url https://...   # 포털 공지 직접 입력
    python notice_crawler.py --no-ai         # API 없이 제목·날짜·링크만 정리(무료)
    python notice_crawler.py --export-pending work/   # AI 정리 대기 글의 자료 받기
    python notice_crawler.py --import-ai results.json # Claude Code 세션의 정리 결과 반영

API 키 없이 수집만 점검:  python notice_crawler.py --dry-run --limit 3
"""

import argparse
import base64
import hashlib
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
import pypdfium2 as pdfium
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
MAX_PREVIEW_PAGES = 2               # PDF 첨부마다 그림으로 만들 앞쪽 수. 3쪽 이상이면 상세 화면은 1쪽 + 2쪽 앞부분(흐림)만 보여준다
PREVIEW_WIDTH = 1200                # PDF 쪽을 그림으로 바꿀 때 가로 픽셀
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
    body_text = block_text(content)[:MAX_BODY_CHARS]

    links = []
    for a in content.find_all("a", href=True):
        href = urljoin(url, a["href"])
        if href.startswith("http") and "download.do" not in href and href not in [l["url"] for l in links]:
            links.append({"text": a.get_text(" ", strip=True)[:60], "url": href})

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
            "body_text": body_text, "links": links, "images": images, "attachments": attachments}


BLOCK_TAGS = ["p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "table", "ul", "ol"]


def block_text(node) -> str:
    """에디터가 글자마다 span으로 쪼갠 본문을, 문단(블록) 단위 줄바꿈으로 다시 붙인다."""
    node = BeautifulSoup(str(node), "html.parser")
    for br in node.find_all("br"):
        br.replace_with("\n")
    for tag in node.find_all(BLOCK_TAGS):
        tag.insert_after("\n")
    for cell in node.find_all(["td", "th"]):
        cell.insert_after(" | ")
    text = node.get_text("")
    lines = (re.sub(r"[ \t\u00a0]+", " ", line).strip(" |") for line in text.splitlines())
    return "\n".join(line for line in lines if line)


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
    links_text = "; ".join(f"{l['text']} -> {l['url']}" for l in article.get("links", [])) or "없음"
    text = (
        f"게시판: 한국공학대학교 컴퓨터공학부 학부공지\n"
        f"제목: {article['title']}\n"
        f"작성일: {article['posted'] or '알 수 없음'}\n"
        f"원문: {article['url']}\n"
        f"첨부파일 목록: {att_names}\n"
        f"본문 링크: {links_text}\n\n"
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
            "short_title": {"type": "string", "description": "카드에 쓸 짧은 제목(30자 안팎, 기관 말머리 제외)"},
            "category": {"type": "string", "enum": CATEGORIES},
            "summary": {"type": "string", "description": "학생 입장에서 무엇을 얻을 수 있는지 1~2문장 요약"},
            "benefits": {"type": "array", "items": {"type": "string"},
                         "description": "구체적인 혜택(금액, 할인율, 제공 내용 등). 없으면 빈 배열"},
            "eligibility": {**NULLABLE_STR, "description": "대상(학년, 학과, 자격 조건)"},
            "apply_start": {**NULLABLE_STR, "description": "신청 시작일 YYYY-MM-DD"},
            "apply_end": {**NULLABLE_STR, "description": "신청 마감일 YYYY-MM-DD"},
            "event_dates": {**NULLABLE_STR, "description": "행사/교육/시험 일정(자유 형식)"},
            "event_end": {**NULLABLE_STR, "description": "행사/교육/대회의 마지막 날 YYYY-MM-DD (신청 마감일이 없을 때 상태 판단에 씀)"},
            "always_open": {"type": "boolean", "description": "상시 모집/상시 혜택이면 true"},
            "info_only": {"type": "boolean", "description": "신청할 것이 없는 단순 안내(학사 변경, 수강 제한 등)면 true"},
            "how_to_apply": {**NULLABLE_STR, "description": "신청 방법(제출 서류 포함)"},
            "apply_links": {"type": "array", "items": {"type": "string"}, "description": "신청 링크/URL"},
            "contact": {**NULLABLE_STR, "description": "문의처(부서, 전화, 이메일)"},
            "missing_info": {"type": "array", "items": {"type": "string"},
                             "description": "확인할 수 없었던 항목과 이유"},
        },
        "required": ["short_title", "category", "summary", "benefits", "always_open", "info_only", "missing_info"],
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
        "- 신청 링크는 본문 링크 목록이나 이미지에 실제로 적힌 주소만 쓰세요. QR 코드는 주소를 읽지 말고 "
        "how_to_apply에 'QR 코드로 신청'이라고 적으세요.\n"
        "- 모든 값은 한국어로, 짧고 명확하게 쓰세요.\n"
        "- 다른 말 없이 save_notice 도구를 정확히 한 번 호출해 결과를 저장하세요."
    )


# 실행 중 사용한 토큰(비용 확인용). 가격은 2026-11 기준 Claude API 정가, 달러/100만 토큰.
PRICES = {"claude-sonnet-5-5": (2.0, 10.0), "claude-haiku-5-5": (0.10, 0.50), "claude-opus-5-5": (4.0, 20.0)}
USAGE = {"input": 0, "output": 0, "calls": 0}


def track_usage(usage):
    USAGE["input"] += (usage.input_tokens or 0) + (getattr(usage, "cache_read_input_tokens", 0) or 0) \
        + (getattr(usage, "cache_creation_input_tokens", 0) or 0)
    USAGE["output"] += usage.output_tokens or 0
    USAGE["calls"] += 1


def usage_summary() -> str:
    if not USAGE["calls"]:
        return ""
    line = f"Claude 호출 {USAGE['calls']}회, 입력 {USAGE['input']:,} 토큰, 출력 {USAGE['output']:,} 토큰"
    if MODEL in PRICES:
        pin, pout = PRICES[MODEL]
        line += f", 약 ${USAGE['input'] * pin / 1e6 + USAGE['output'] * pout / 1e6:.3f}"
    return line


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
            # 최신 모델은 특정 도구 강제 호출(tool_choice type "tool")을 거부하므로 auto + 지시문으로 부른다.
            # fallbacks="default": 안전 분류기가 드물게 거절하면 서버가 다른 모델로 이어서 처리한다.
            resp = client.beta.messages.create(
                model=MODEL,
                max_tokens=16000,
                system=system_prompt(),
                tools=[SAVE_TOOL],
                tool_choice={"type": "auto"},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
                messages=[{"role": "user", "content": content}],
            )
            track_usage(resp.usage)
            if resp.stop_reason == "refusal":
                raise RuntimeError("모델이 이 공지 처리를 거절했습니다.")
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
def _parse_date(s: str | None) -> date | None:
    try:
        return datetime.strptime(s, "%Y-%m-%d").date() if s else None
    except ValueError:
        return None


def compute_status(item: dict, today: date) -> str:
    """web/index.html의 상태 계산과 같은 규칙이다. 한쪽을 바꾸면 다른 쪽도 바꾼다."""
    if item.get("info_only"):
        return "안내"
    if item.get("always_open"):
        return "상시"
    end_date = _parse_date(item.get("apply_end"))
    if not end_date:
        event_end = _parse_date(item.get("event_end"))
        return "마감" if event_end and event_end < today else "확인필요"
    if end_date < today:
        return "마감"
    if (end_date - today).days <= 7:
        return "마감임박"
    return "신청가능"


def load(path: Path) -> dict[str, dict]:
    if path.exists():
        return {item["id"]: item for item in json.loads(path.read_text(encoding="utf-8"))}
    return {}


WEB_JS = Path(__file__).parent / "web" / "notices.js"
PDF_DIR = Path(__file__).parent / "web" / "pdf"   # PDF 첨부를 쪽별 그림으로 바꿔 둔 곳(페이지에서 바로 띄움)


def save(path: Path, items: dict[str, dict]):
    ordered = sorted(items.values(), key=lambda x: (x.get("posted") or "", x["id"]), reverse=True)
    data = json.dumps(ordered, ensure_ascii=False, indent=2)
    if path.exists() and WEB_JS.exists() and path.read_text(encoding="utf-8") == data:
        return  # 바뀐 게 없으면 파일을 건드리지 않는다(정기 실행 때 빈 커밋 방지)
    path.write_text(data, encoding="utf-8")
    # 페이지가 파일로 바로 열려도(file://) 읽을 수 있게 스크립트 형태로도 저장
    WEB_JS.write_text(
        "// notice_crawler.py가 만든 파일입니다. 직접 고치지 마세요.\n"
        f"window.NOTICES_UPDATED = {json.dumps(datetime.now().isoformat(timespec='minutes'))};\n"
        f"window.NOTICES = {data};\n", encoding="utf-8")


def make_pdf_previews(item: dict) -> list[dict]:
    """PDF 첨부를 쪽별 JPEG로 바꿔 web/pdf/<글번호>/에 저장한다.
    PDF는 학교 서버 주소로 <img>에 바로 띄울 수 없어서, 상세 화면에 보이려면 그림으로 만들어 둬야 한다.
    수집 허용 범위(robots.txt) 밖이거나 받지 못한 파일은 건너뛴다(상세 화면에는 내려받기 링크만 남음)."""
    out_dir = PDF_DIR / str(item["id"])
    pages: list[dict] = []
    pdfs = [a for a in item.get("attachment_links") or [] if a["name"].lower().endswith(".pdf")]
    for k, att in enumerate(pdfs, 1):
        data = download(att["url"])
        if not data or len(data) > MAX_PDF_BYTES:
            continue
        try:
            doc = pdfium.PdfDocument(data)
            total = len(doc)
            for i in range(min(total, MAX_PREVIEW_PAGES)):
                page = doc[i]
                img = page.render(scale=PREVIEW_WIDTH / page.get_width()).to_pil().convert("RGB")
                out_dir.mkdir(parents=True, exist_ok=True)
                name = f"{k}-{i + 1}.jpg"
                img.save(out_dir / name, "JPEG", quality=80, optimize=True, progressive=True)
                pages.append({"src": f"pdf/{item['id']}/{name}", "file": att["name"],
                              "page": i + 1, "pages": total})
            doc.close()
        except Exception as e:  # 깨지거나 암호가 걸린 PDF
            print(f"    ! PDF 미리보기 실패: {att['name']} ({e})")
    print(f"    PDF 미리보기: {item['id']} - {len(pages)}쪽")
    return pages


def fill_pdf_previews(items: dict[str, dict]):
    """아직 PDF 미리보기를 만들지 않은 글(pdf_pages 키가 없는 글)만 처리한다. 한 번 만들면 다시 받지 않는다."""
    for item in items.values():
        if "pdf_pages" not in item:
            item["pdf_pages"] = make_pdf_previews(item)


# ---------------------------------------------------------------- 직접 입력(포털 공지)
def paste_blocks(text: str, title: str | None, url: str | None) -> list[dict]:
    prompt = (
        "게시판: 한국공학대학교 포털 등에서 학생이 직접 복사해 붙여넣은 공지\n"
        f"제목: {title or '(제목 없음 - 본문에서 판단)'}\n"
        f"원문: {url or '(링크 없음)'}\n\n"
        f"[붙여넣은 본문]\n{text[:MAX_BODY_CHARS]}\n\n"
        "위 내용을 읽고 save_notice 도구로 정보를 저장하세요."
    )
    return [{"type": "text", "text": prompt}]


def run_paste(client, args, items: dict[str, dict]) -> list[str]:
    src = sys.stdin.read() if args.paste == "-" else Path(args.paste).read_text(encoding="utf-8")
    src = src.strip()
    if not src:
        sys.exit("붙여넣은 내용이 비어 있습니다.")
    item_id = "p" + hashlib.sha1(src.encode()).hexdigest()[:10]
    print(f"직접 입력 공지 분석 중... (모델: {MODEL})")
    extracted = extract_with_claude(client, paste_blocks(src, args.title, args.url))
    if not args.url:
        extracted.setdefault("missing_info", []).append("원문 링크가 없어 내용을 다시 확인할 수 없음")
    items[item_id] = {
        "id": item_id,
        "source": "직접 입력",
        "url": args.url,
        "title": args.title or extracted.get("short_title") or "직접 입력한 공지",
        "posted": date.today().isoformat(),
        "attachments": [],
        **extracted,
        "ai_done": True,
        "extracted_by": MODEL,
        "processed_at": datetime.now().isoformat(timespec="seconds"),
    }
    return [item_id]


def write_new_report(path: Path, new_ids: list[str], items: dict[str, dict]):
    """알림용: 이번 실행에서 새로 생긴 항목 중 지금 신청할 수 있는 것만 마크다운으로 쓴다."""
    useful = [items[i] for i in new_ids if items[i]["status"] in ("마감임박", "신청가능", "상시", "확인필요")]
    if not useful:
        path.unlink(missing_ok=True)
        return
    lines = []
    for it in sorted(useful, key=lambda x: x.get("apply_end") or "9999"):
        end = f"마감 {it['apply_end']}" if it.get("apply_end") else it["status"]
        lines.append(f"- **[{it['category']}] {it.get('short_title') or it['title']}** ({end})")
        if it.get("summary"):
            lines.append(f"  - {it['summary']}")
        if it.get("url"):
            lines.append(f"  - 원문: {it['url']}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"새 혜택 {len(useful)}건을 {path}에 적었습니다.")


PUBLISHED = Path(__file__).parent / "published.json"   # 아침 알림에 이미 실린 글 번호


def write_publish_report(path: Path, items: dict[str, dict]) -> int:
    """아침 갱신용: 지난 알림 이후 새로 들어온 글 중 지금 신청할 수 있는 것을 마크다운으로 쓰고,
    published.json에 현재 글 번호를 모두 기록한다(같은 글을 두 번 알리지 않게)."""
    seen = set(json.loads(PUBLISHED.read_text(encoding="utf-8"))) if PUBLISHED.exists() else set()
    new_ids = [i for i in items if i not in seen]
    write_new_report(path, new_ids, items)
    PUBLISHED.write_text(json.dumps(sorted(items), ensure_ascii=False, indent=0) + "\n", encoding="utf-8")
    return len(new_ids)


# ---------------------------------------------------------------- AI 없이 정리(무료) / Claude Code 세션 정리
# 비용을 들이지 않는 운영 방식:
#   1) GitHub Actions가 --no-ai로 새 공지의 제목·날짜·링크만 규칙으로 정리하고 알린다(ai_done=False).
#   2) Claude Code 정기 세션이 --export-pending으로 자료를 받아 직접 읽고, 결과를 --import-ai로 합친다.
#      절차는 docs/ai-daily.md에 있다.
CATEGORY_RULES = [
    ("장학금", r"장학"),
    ("공모전·대회", r"공모전|경진대회|대회|해커톤|콘테스트|챌린지"),
    ("창업", r"창업"),
    ("할인·자격증", r"할인|자격증|자격시험|응시료"),
    ("취업·채용", r"채용|취업|인턴|아르바이트|일자리|구직"),
    ("교육·특강", r"교육|특강|세미나|강좌|부트캠프|설명회|캠프|멘토링"),
    ("행사·체험", r"행사|투어|체험|박람회|축제|전시"),
    ("학사·수업", r"수강|교육과정|학사|계절학기|졸업|휴학|복학|교과|성적|등록"),
]
_D = r"(?:(\d{4})\s*[.\-/년]\s*)?(\d{1,2})\s*[.\-/월]\s*(\d{1,2})\s*일?\.?(?:\s*\([^)]{1,3}\))?"
RANGE_RE = re.compile(_D + r"[^~\n]{0,14}?~\s*" + _D)
UNTIL_RE = re.compile(r"~\s*" + _D)                    # "~ 12월 16일" (시작일이 없거나 깨진 경우)
BY_RE = re.compile(_D + r"\s*(?:[0-9:]{4,5}\s*)?까지")     # "11월 18일(수)까지"
DATE_LINE_RE = re.compile(r"신청|모집|접수|마감|기간")


def _mk_date(y, m, d, base: date) -> date | None:
    try:
        year = int(y) if y else base.year
        out = date(year, int(m), int(d))
        if not y and out.month < base.month - 6:  # 12월 글의 "1.3" → 다음 해
            out = date(year + 1, int(m), int(d))
        return out
    except ValueError:
        return None


def guess_period(texts: list[str], posted: date) -> tuple[str | None, str | None]:
    """제목과 '신청/모집/기간'이 들어간 줄에서 'A ~ B' 꼴의 기간을 찾는다. 틀릴 수 있어 확인 필요로 표시한다."""
    for text in texts:
        m = RANGE_RE.search(text)
        if m:
            start = _mk_date(*m.groups()[:3], posted)
            end = _mk_date(m.group(4) or (str(start.year) if start else None), m.group(5), m.group(6), posted)
            if start and end and end < start:
                end = _mk_date(start.year + 1, m.group(5), m.group(6), posted)
            if end:
                return (start.isoformat() if start else None), end.isoformat()
        for pat in (UNTIL_RE, BY_RE):
            m = pat.search(text)
            end = _mk_date(*m.groups(), posted) if m else None
            if end:
                return None, end.isoformat()
    return None, None


def basic_extract(article: dict) -> dict:
    """AI 없이 규칙으로 채울 수 있는 만큼만 채운다. 나머지는 Claude Code 세션이 채운다."""
    title, body = article["title"], article["body_text"]
    posted = _parse_date(article["posted"]) or date.today()
    lines = [l for l in body.splitlines() if DATE_LINE_RE.search(l)]
    start, end = guess_period([title] + lines, posted)
    category = next((c for c, pat in CATEGORY_RULES if re.search(pat, title)), None) \
        or next((c for c, pat in CATEGORY_RULES if re.search(pat, body[:500])), "기타")
    meaningful = [l for l in (re.sub(r"^AI\s*융합대학\s*컴퓨터공학부\s*", "", x).strip() for x in body.splitlines())
                  if len(l) >= 12 and l not in title and not l.startswith("※")]
    summary = " ".join(meaningful[:2])[:140] if len(body) >= 40 and meaningful else \
        "본문이 포스터 이미지라 내용을 아직 정리하지 못했어요. 공지 원문을 확인하세요."
    missing = ["AI 정리 전이라 포스터·첨부 내용은 아직 반영되지 않음"]
    if end:
        missing.append("신청 기간은 글에서 자동으로 찾은 값이라 확인 필요")
    return {
        "short_title": re.sub(r"^\s*\[[^\]]{1,30}\]\s*", "", title)[:40] or title,
        "category": category, "summary": summary, "benefits": [],
        "eligibility": None, "apply_start": start, "apply_end": end, "event_dates": None, "event_end": None,
        "always_open": "상시" in title or "상시모집" in body.replace(" ", ""),
        "info_only": False, "how_to_apply": None,
        "apply_links": [l["url"] for l in article.get("links", [])][:3],
        "contact": None, "missing_info": missing,
    }


def export_pending(items: dict[str, dict], out_dir: Path) -> int:
    """ai_done이 아닌 학부공지 글의 본문·이미지·첨부를 내려받아 Claude Code 세션이 읽을 수 있게 둔다."""
    out_dir.mkdir(parents=True, exist_ok=True)
    pending = [it for it in items.values() if not it.get("ai_done") and it.get("source") == "컴퓨터공학부 학부공지"]
    index = []
    for it in sorted(pending, key=lambda x: x["id"]):
        print(f"자료 받는 중: {it['title'][:50]}")
        article = parse_article(it["id"])
        d = out_dir / it["id"]
        d.mkdir(exist_ok=True)
        notes: list[str] = []
        links = "\n".join(f"- {l['text']} -> {l['url']}" for l in article["links"]) or "(없음)"
        (d / "body.txt").write_text(f"{article['body_text']}\n\n[본문 링크]\n{links}\n", encoding="utf-8")
        files = ["body.txt"]
        for k, url in enumerate(article["images"][:MAX_IMAGES]):
            data = download(url, notes, "본문 이미지")
            mt = image_media_type(data) if data else None
            if not mt:
                continue
            try:
                w, h = Image.open(io.BytesIO(data)).size
                if w < MIN_IMAGE_SIDE and h < MIN_IMAGE_SIDE:
                    continue
            except Exception:
                pass
            name = f"image{k}.{mt.split('/')[1]}"
            (d / name).write_bytes(data)
            files.append(name)
        for k, att in enumerate(article["attachments"]):
            ext = Path(att["name"]).suffix.lower()
            data = download(att["url"], notes, att["name"])
            if not data:
                continue
            if ext in (".hwp", ".hwpx"):
                text = hwp_to_text(data) if ext == ".hwp" else hwpx_to_text(data)
                if text:
                    (d / f"attach{k}.txt").write_text(f"[첨부 {att['name']}]\n{text}", encoding="utf-8")
                    files.append(f"attach{k}.txt")
                else:
                    notes.append(f"HWP 내용을 읽지 못함: {att['name']}")
            elif ext in (".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp"):
                (d / f"attach{k}{ext}").write_bytes(data)
                files.append(f"attach{k}{ext}")
            else:
                notes.append(f"지원하지 않는 첨부 형식이라 제외: {att['name']}")
        index.append({"id": it["id"], "title": article["title"], "url": article["url"], "posted": article["posted"],
                      "attachments": [a["name"] for a in article["attachments"]], "files": files, "notes": notes})
    (out_dir / "pending.json").write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    return len(index)


AI_FIELDS = list(SAVE_TOOL["input_schema"]["properties"])
DATE_FIELDS = ["apply_start", "apply_end", "event_end"]


def validate_ai_result(r: dict) -> list[str]:
    errs = [f"필수 항목 없음: {k}" for k in SAVE_TOOL["input_schema"]["required"] if k not in r]
    if r.get("category") not in CATEGORIES:
        errs.append(f"category가 목록에 없음: {r.get('category')}")
    for k in DATE_FIELDS:
        if r.get(k) is not None and not _parse_date(r[k]):
            errs.append(f"{k} 날짜 형식(YYYY-MM-DD)이 아님: {r[k]}")
    for k in ("benefits", "apply_links", "missing_info"):
        if k in r and not isinstance(r[k], list):
            errs.append(f"{k}는 목록이어야 함")
    unknown = set(r) - set(AI_FIELDS) - {"id"}
    if unknown:
        errs.append(f"모르는 항목: {sorted(unknown)}")
    return errs


def import_ai(items: dict[str, dict], path: Path, extracted_by: str) -> list[str]:
    """Claude Code 세션이 쓴 결과(JSON 목록)를 검증해 합친다. 하나라도 틀리면 아무것도 바꾸지 않는다."""
    results = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(results, list):
        sys.exit("결과 파일은 JSON 목록이어야 합니다.")
    problems = []
    for r in results:
        if str(r.get("id")) not in items:
            problems.append(f"{r.get('id')}: notices.json에 없는 글")
        problems += [f"{r.get('id')}: {e}" for e in validate_ai_result(r)]
    if problems:
        sys.exit("결과 파일 오류 - 아무것도 반영하지 않았습니다:\n  " + "\n  ".join(problems))
    done = []
    for r in results:
        it = items[str(r["id"])]
        for k in AI_FIELDS:
            it[k] = r.get(k)
        it["ai_done"] = True
        it["extracted_by"] = extracted_by
        it["processed_at"] = datetime.now().isoformat(timespec="seconds")
        done.append(it["id"])
    return done


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description="컴퓨터공학부 학부공지 혜택 정리")
    ap.add_argument("--pages", type=int, default=1, help="읽을 목록 페이지 수 (기본 1)")
    ap.add_argument("--limit", type=int, default=0, help="새로 처리할 최대 글 수 (테스트용)")
    ap.add_argument("--out", default="notices.json", help="결과 파일 경로")
    ap.add_argument("--refresh", action="store_true", help="이미 처리한 글도 다시 분석")
    ap.add_argument("--dry-run", action="store_true",
                    help="Claude를 부르지 않고 수집·다운로드만 점검 (API 키 불필요, 결과 파일 안 씀)")
    ap.add_argument("--paste", metavar="파일|-",
                    help="학교 사이트를 수집하지 않고, 직접 복사한 공지 텍스트(파일 또는 - 로 표준입력)를 정리해 추가")
    ap.add_argument("--url", help="--paste와 함께: 공지 원문 링크")
    ap.add_argument("--title", help="--paste와 함께: 공지 제목")
    ap.add_argument("--no-ai", action="store_true",
                    help="Claude API 없이 제목·날짜·링크만 규칙으로 정리 (무료, 나중에 Claude Code 세션이 채움)")
    ap.add_argument("--export-pending", metavar="폴더",
                    help="아직 AI 정리가 안 된 글의 본문·이미지·첨부를 폴더에 내려받기 (Claude Code 세션용)")
    ap.add_argument("--import-ai", metavar="파일",
                    help="Claude Code 세션이 쓴 정리 결과(JSON 목록)를 검증해 notices.json에 합치기")
    ap.add_argument("--check", action="store_true", help="--import-ai와 함께: 검사만 하고 반영하지 않기")
    ap.add_argument("--extracted-by", default="Claude Code 정기 세션", help="--import-ai와 함께: 기록할 정리 주체")
    ap.add_argument("--publish-report", metavar="파일",
                    help="아침 갱신 알림: 지난 알림 이후 새로 들어온 신청 가능 혜택을 마크다운으로 저장하고 published.json 갱신")
    ap.add_argument("--new-report", metavar="파일",
                    help="이번 실행에서 새로 생긴 신청 가능 혜택을 마크다운으로 저장 (알림용)")
    args = ap.parse_args()

    if args.dry_run or args.no_ai or args.export_pending or args.import_ai or args.publish_report:
        client = None
    elif not os.environ.get("ANTHROPIC_API_KEY"):
        sys.exit("ANTHROPIC_API_KEY 환경변수를 먼저 설정하세요. (수집만 점검하려면 --dry-run)")
    else:
        client = anthropic.Anthropic()
    out_path = Path(args.out)
    items = load(out_path)
    new_ids: list[str] = []

    if args.publish_report:
        today = date.today()
        for item in items.values():
            item["status"] = compute_status(item, today)
        n = write_publish_report(Path(args.publish_report), items)
        print(f"지난 알림 이후 새 글 {n}개를 확인했습니다.")
        return
    if args.export_pending:
        n = export_pending(items, Path(args.export_pending))
        print(f"\nAI 정리가 필요한 글 {n}개의 자료를 {args.export_pending}에 받았습니다.")
        return
    if args.import_ai:
        new_ids = []
        done = import_ai(items, Path(args.import_ai), args.extracted_by)
        if args.check:
            print(f"검사 통과: {len(done)}개 글의 결과에 문제가 없습니다. (--check라 반영하지 않음)")
            return
        print(f"{len(done)}개 글의 AI 정리 결과를 반영했습니다.")
    elif args.paste:
        if args.dry_run:
            sys.exit("--paste는 Claude 호출이 필요해서 --dry-run과 함께 쓸 수 없습니다.")
        new_ids = run_paste(client, args, items)
    else:
        new_ids = crawl(client, args, items, out_path)
        if args.dry_run:
            print("\n--dry-run: Claude 호출과 파일 저장을 건너뛰었습니다.")
            return
        fill_pdf_previews(items)

    today = date.today()
    for item in items.values():
        item["status"] = compute_status(item, today)
    save(out_path, items)
    if args.new_report:
        write_new_report(Path(args.new_report), new_ids, items)

    order = {"마감임박": 0, "신청가능": 1, "상시": 2, "확인필요": 3, "안내": 4, "마감": 5}
    print("\n=== 정리 결과 ===")
    for item in sorted(items.values(), key=lambda x: (order[x["status"]], x.get("apply_end") or "")):
        end = item.get("apply_end") or "-"
        print(f"[{item['status']:<4}] ({item['category']}) {(item.get('short_title') or item['title'])[:45]}  마감:{end}")
    if usage_summary():
        print(usage_summary())
    print(f"\n저장 완료: {out_path.resolve()}")


def keep_previews(old: dict | None) -> dict:
    """--refresh로 다시 정리할 때 이미 만든 PDF 미리보기는 그대로 둔다."""
    return {"pdf_pages": old["pdf_pages"]} if old and "pdf_pages" in old else {}


def crawl(client, args, items: dict[str, dict], out_path: Path) -> list[str]:
    print(f"목록 수집 중... ({args.pages}페이지)")
    ids = fetch_article_ids(args.pages)
    print(f"글 {len(ids)}개 발견")

    todo = [i for i in ids if args.refresh or i not in items]
    if args.limit:
        todo = todo[: args.limit]
    print(f"새로 분석할 글: {len(todo)}개 (모델: {MODEL})\n")

    done: list[str] = []
    for n, article_id in enumerate(todo, 1):
        try:
            article = parse_article(article_id)
            print(f"[{n}/{len(todo)}] {article['title'][:60]}")
            print(f"    본문 {len(article['body_text'])}자, 이미지 {len(article['images'])}개, "
                  f"첨부 {len(article['attachments'])}개, 링크 {len(article['links'])}개")
            if args.no_ai:
                is_new = article_id not in items
                items[article_id] = {
                    "id": article_id, "source": "컴퓨터공학부 학부공지", "url": article["url"],
                    "title": article["title"], "posted": article["posted"],
                    "attachments": [a["name"] for a in article["attachments"]],
                    "images": article["images"][:MAX_IMAGES],
                    "attachment_links": article["attachments"],
                    **keep_previews(items.get(article_id)),
                    **basic_extract(article), "ai_done": False,
                    "extracted_by": "규칙 기반(AI 정리 대기)",
                    "processed_at": datetime.now().isoformat(timespec="seconds"),
                }
                items[article_id]["status"] = compute_status(items[article_id], date.today())
                print(f"    규칙 정리: {items[article_id]['category']}, 마감 {items[article_id]['apply_end'] or '-'}")
                save(out_path, items)
                if is_new:
                    done.append(article_id)
                continue
            blocks, notes = build_content_blocks(article)
            if args.dry_run:
                kinds = [b["type"] for b in blocks]
                print(f"    작성일 {article['posted']}, Claude에 보낼 블록: 이미지 {kinds.count('image')}개, "
                      f"PDF {kinds.count('document')}개, 텍스트 {len(blocks[-1]['text'])}자")
                for a in article["attachments"]:
                    print(f"      첨부: {a['name']}")
                for l in article["links"]:
                    print(f"      링크: {l['url']}")
                for note in notes:
                    print(f"      메모: {note}")
                continue
            extracted = extract_with_claude(client, blocks)
            if notes:
                extracted.setdefault("missing_info", []).extend(notes)
            is_new = article_id not in items
            items[article_id] = {
                "id": article_id,
                "source": "컴퓨터공학부 학부공지",
                "url": article["url"],
                "title": article["title"],
                "posted": article["posted"],
                "attachments": [a["name"] for a in article["attachments"]],
                "images": article["images"][:MAX_IMAGES],
                "attachment_links": article["attachments"],
                **keep_previews(items.get(article_id)),
                **extracted,
                "ai_done": True,
                "extracted_by": MODEL,
                "processed_at": datetime.now().isoformat(timespec="seconds"),
            }
            items[article_id]["status"] = compute_status(items[article_id], date.today())
            save(out_path, items)  # 한 건마다 저장(중간에 멈춰도 결과 보존)
            if is_new:
                done.append(article_id)
        except Exception as e:
            print(f"    ! 실패: {e}")
    return done


if __name__ == "__main__":
    main()
