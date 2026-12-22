"""데일리 소셜 브리핑: 5개 플랫폼 x 10건을 모아 Gmail로 보낸다.

로그인이 필요한 페이지는 긁지 않는다. 공개 API와 공개 RSS만 읽는다.
주소와 앱 비밀번호는 환경 변수(GitHub Secrets)로만 받는다.

사용법
  python src/main.py --dry-run   메일을 보내지 않고 out/ 폴더에 미리보기를 만든다
  python src/main.py             수집한 뒤 메일을 보낸다
"""
from __future__ import annotations

import argparse
import html
import json
import logging
import os
import re
import smtplib
import sys
import time
from calendar import timegm
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import feedparser
import requests

log = logging.getLogger("digest")
KST = timezone(timedelta(hours=9))
ROOT = Path(__file__).resolve().parent.parent
SEEN_FILE = ROOT / "data" / "seen.json"
SEEN_DAYS = 14
USER_AGENT = "daily-digest/1.0 (personal RSS reader)"

# ── 설정 ────────────────────────────────────────────────────────────────
PER_PLATFORM = 10  # 5개 플랫폼 x 10건 = 50건
AI, CHINA, SCENERY = "최신 AI 관련 소식", "China Tech", "풍경"
QUOTA = {AI: 4, CHINA: 3, SCENERY: 3}  # 합계 = PER_PLATFORM
PLATFORMS = {  # 이름: 원본으로 인정하는 도메인
    "x.com": ("x.com", "twitter.com"),
    "Threads": ("threads.com", "threads.net"),
    "Reddit": ("reddit.com",),
    "Instagram": ("instagram.com",),
    "Facebook": ("facebook.com",),
}
# 저장소 변수 USE_GOOGLE_NEWS=false 로 Google 뉴스 RSS 경로를 끌 수 있다.
USE_GOOGLE_NEWS = os.getenv("USE_GOOGLE_NEWS", "").strip().lower() != "false"
NEWS_QUERY = {
    AI: '(OpenAI OR Anthropic OR ChatGPT OR "AI model" OR "Google Gemini")',
    CHINA: '(DeepSeek OR Unitree OR "Chinese AI" OR "China tech" OR "Chinese robot" OR "Huawei chip" OR "Alibaba Qwen")',
    SCENERY: '("landscape photography" OR "sunset over" OR "sunrise over" OR "beautiful sunset" OR "mountain lake")',
}
# Threads에서 '페디버스 공유'를 켜서 Mastodon 공개 API로 읽을 수 있는 계정
THREADS_ACCOUNTS = ("techcrunch", "9to5google", "zuck", "mosseri", "flipboard")
SUBSTITUTE_FEEDS = {  # 10건이 안 될 때만 쓰는 대체 출처
    AI: {
        "TechCrunch": "https://techcrunch.com/category/artificial-intelligence/feed/",
        "The Verge": "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml",
    },
    CHINA: {
        "TechNode": "https://technode.com/feed/",
        "SCMP": "https://www.scmp.com/rss/36/feed",
    },
    SCENERY: {
        "Flickr": "https://www.flickr.com/services/feeds/photos_public.gne"
                  "?tags=landscape,sunset&tagmode=all&format=rss2",
        "Wikimedia Commons": "https://commons.wikimedia.org/w/api.php"
                             "?action=featuredfeed&feed=potd&feedformat=rss&language=en",
    },
}

# ── 주제 판별(제목 기준, 위에서부터 먼저 맞는 주제) ─────────────────────
TOPIC_RULES = (
    (CHINA, re.compile(
        r"\b(deepseek|huawei|alibaba|qwen|tencent|bytedance|baidu|xiaomi|byd|smic|unitree|moonshot"
        r"|kimi|zhipu|minimax|catl|xpeng|dji"
        r"|(?:chinese|china['’]?s?) (?:ai|tech\w*|chip\w*|ev|evs|robot\w*|model\w*|semiconductor\w*|startup\w*))\b",
        re.I)),
    (AI, re.compile(
        r"\b(ai|agi|llms?|gpt[-\w.]*|chatgpt|openai|anthropic|claude|google gemini|gemini \d[\w.]*|deepmind"
        r"|copilot|mistral|hugging ?face|machine learning|agentic|midjourney|grok|xai)\b|인공지능", re.I)),
    (SCENERY, re.compile(
        # Sunset/Sunrise는 지명·회사명·방송 제목으로도 쓰여서, 소문자이거나 장소가 이어질 때만 인정한다
        r"\b(?:sunset|sunrise)s?\b|\b(?:Sunset|Sunrise)s? (?:over|at|on|from|in|behind|photo\w*)\b"
        r"|(?i:#(?:sunset|sunrise|landscape)\w*|\b(?:landscape photo\w*|scenery|scenic|mountain (?:view|range|lake)s?"
        r"|waterfalls?|northern lights|aurora borealis|seascapes?|nature photography)\b)|풍경|노을|일출")),
)
SCENERY_NOISE = re.compile(
    r"\b(bingo|vehicle|blvd|boulevard|lane|traffic|uv index|forecast|game|gaming|murder|police|killed|crash"
    r"|shooting|election|mortgage|realtor|apartment|sq ?ft|tickets?|concert|album|episode|season \d"
    r"|jewel\w*|choker|necklace|earrings?|dress|makeup|wedding)\b", re.I)
SPAM = re.compile(
    r"\b(for sale|whatsapp|dm (?:me|us|ur)|order now|call now|giveaway|airdrop|casino|promo code|discount"
    r"|in stock|free shipping|link in bio|follow (?:me|us|for more|@\w+)|join me live|service month|unboxing"
    r"|warranty|laki|namba|nsfw|onlyfans)\b", re.I)


@dataclass
class Item:
    platform: str
    topic: str
    title: str
    url: str
    via: str  # 어떤 경로로 찾았는지
    published: datetime | None = None
    substitute: bool = False


@dataclass
class Section:
    platform: str
    items: list[Item] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)

    @property
    def note(self) -> str:
        """원본·대체 건수와 폴백 안내 문구."""
        alt = sum(i.substitute for i in self.items)
        parts = [f"원본 플랫폼 {len(self.items) - alt}건, 대체 출처 {alt}건"]
        if self.failures:
            parts.append("응답하지 않은 경로: " + ", ".join(self.failures))
        if not self.items:
            parts = ["오늘은 이 플랫폼의 소식을 가져오지 못했습니다. 다음 실행 때 다시 시도합니다."] + parts[1:]
        elif len(self.items) < PER_PLATFORM:
            parts.append(f"목표 {PER_PLATFORM}건보다 적게 수집되어 확보한 만큼만 싣습니다")
        return " · ".join(parts)


# ── 공통 도구 ────────────────────────────────────────────────────────────
def fetch(url: str, params: dict | None = None) -> requests.Response:
    """일시적인 오류만 최대 3번까지 다시 시도한다."""
    for attempt in range(3):
        try:
            res = requests.get(url, params=params, headers={"User-Agent": USER_AGENT}, timeout=(5, 20))
            if res.status_code != 429 and res.status_code < 500:
                res.raise_for_status()
                return res
            error: Exception = requests.HTTPError(f"HTTP {res.status_code}")
        except (requests.ConnectionError, requests.Timeout) as exc:
            error = exc
        if attempt < 2:
            time.sleep(2 ** attempt)
    raise error


def host_of(url: str) -> str:
    return re.sub(r"^(www|m|mobile|old|l)\.", "", (urlsplit(url).hostname or "").lower())


def belongs_to(url: str, platform: str) -> bool:
    host = host_of(url)
    return any(host == d or host.endswith("." + d) for d in PLATFORMS[platform])


def url_key(url: str) -> str:
    """같은 글이 주소만 달라 두 번 실리지 않도록 비교용 주소를 만든다."""
    parts = urlsplit(url)
    host = host_of(url).replace("twitter.com", "x.com").replace("threads.net", "threads.com")
    drop = {"fbclid", "gclid", "igsh", "igshid", "ref", "ref_src", "oc", "xmt", "slof"}
    if host == "x.com":
        drop |= {"s", "t"}
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query) if k not in drop and not k.startswith("utm_")])
    return urlunsplit(("https", host, parts.path.rstrip("/"), query, ""))


def title_key(title: str) -> str:
    return "t:" + re.sub(r"[\W_]+", "", title.lower())[:60]


def clean_title(raw: str, limit: int = 120) -> str:
    """태그, 링크, 플랫폼 꼬리표를 지우고 한 줄로 줄인다. 내용이 없으면 빈 문자열."""
    text = html.unescape(re.sub(r"<[^>]+>", " ", html.unescape(raw or "")))
    text = re.sub(r"https?://\S+|\b[\w-]+\.[a-z]{2,4}/\S+", "", text)  # bit.ly/... 같은 짧은 주소 포함
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"\s+-\s+(X|Threads|Instagram|Facebook|Reddit)$", "", text).strip()
    if re.fullmatch(r".{0,80}\(@[\w.]+\)(\s*(on|•)\s*Threads.*)?", text):
        return ""  # "이름 (@계정) on Threads"처럼 계정 이름만 있는 결과
    if len(re.sub(r"[#@]\S+|[\W_]+", "", text)) < 10:
        return ""  # 해시태그나 이모지뿐인 결과
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def classify(title: str) -> str | None:
    if SPAM.search(title):
        return None
    for topic, rule in TOPIC_RULES:
        if rule.search(title):
            return None if topic == SCENERY and SCENERY_NOISE.search(title) else topic
    return None


def entry_time(entry) -> datetime | None:
    stamp = entry.get("published_parsed") or entry.get("updated_parsed")
    return datetime.fromtimestamp(timegm(stamp), timezone.utc) if stamp else None


def read_feed(url: str, params: dict | None = None) -> list:
    feed = feedparser.parse(fetch(url, params).content)
    if feed.bozo and not feed.entries:
        raise ValueError("피드 형식을 읽을 수 없음")
    return feed.entries


# ── 수집 경로 ────────────────────────────────────────────────────────────
def from_hacker_news(platform: str) -> list[Item]:
    """Hacker News 공개 API에서 해당 플랫폼 글로 연결된 게시물을 추천 수 순으로 고른다."""
    since = int(time.time()) - 7 * 86400
    hits = fetch("https://hn.algolia.com/api/v1/search", {
        "tags": "story", "hitsPerPage": 100, "query": PLATFORMS[platform][0],
        "restrictSearchableAttributes": "url", "numericFilters": f"created_at_i>{since}",
    }).json()["hits"]
    items = []
    for hit in sorted(hits, key=lambda h: h.get("points") or 0, reverse=True):
        url, title = hit.get("url") or "", clean_title(hit.get("title"))
        topic = classify(title)
        if topic and belongs_to(url, platform) and re.search(r"/(status|comments|s|post|p|reel)/", url):
            when = datetime.fromtimestamp(hit["created_at_i"], timezone.utc)
            items.append(Item(platform, topic, title, url, "Hacker News", when))
    return items


def from_google_news(platform: str) -> list[Item]:
    """Google 뉴스 RSS에서 최근 2일 안에 색인된 해당 플랫폼 공개 게시물을 찾는다."""
    items, error = [], None
    for query in NEWS_QUERY.values():
        try:
            entries = read_feed("https://news.google.com/rss/search", {
                "q": f"{query} site:{PLATFORMS[platform][0]} when:2d", "hl": "en-US", "gl": "US", "ceid": "US:en"})
        except Exception as exc:  # 한 주제가 실패해도 나머지 주제는 계속 찾는다
            log.warning("%s: Google 뉴스 검색 1건 실패 (%s)", platform, type(exc).__name__)
            error = exc
            continue
        for entry in entries:
            title = clean_title(entry.get("title"))
            topic = classify(title)
            if topic and belongs_to(entry.get("source", {}).get("href", ""), platform):
                items.append(Item(platform, topic, title, entry.link, "Google 뉴스", entry_time(entry)))
    if error and not items:
        raise error
    return items


def from_fediverse(platform: str) -> list[Item]:
    """페디버스 공유를 켠 Threads 계정의 글을 Mastodon 공개 API로 읽는다."""
    base, items, error = "https://mastodon.social/api/v1/accounts", [], None
    oldest = datetime.now(timezone.utc) - timedelta(days=3)
    for account in THREADS_ACCOUNTS:
        try:
            uid = fetch(f"{base}/lookup", {"acct": f"{account}@threads.net"}).json()["id"]
            posts = fetch(f"{base}/{uid}/statuses", {"limit": 20, "exclude_replies": "true",
                                                      "exclude_reblogs": "true"}).json()
        except Exception as exc:
            log.warning("Threads: @%s 조회 실패 (%s)", account, type(exc).__name__)
            error = exc
            continue
        for post in posts:
            when = datetime.fromisoformat(post["created_at"].replace("Z", "+00:00"))
            title = clean_title(post.get("content"))
            topic = classify(title)
            if topic and when >= oldest and belongs_to(post.get("url") or "", platform):
                items.append(Item(platform, topic, title, post["url"], f"@{account}", when))
    if error and not items:
        raise error
    return items


SOURCES = {  # 앞에 있는 경로를 먼저 쓴다
    "x.com": (from_hacker_news, from_google_news),
    "Threads": (from_fediverse, from_google_news),
    "Reddit": (from_hacker_news,),
    "Instagram": (from_google_news,),
    "Facebook": (from_google_news,),
}
SOURCE_NAMES = {from_hacker_news: "Hacker News API", from_google_news: "Google 뉴스 RSS",
                from_fediverse: "Mastodon API"}


def collect(platform: str) -> tuple[list[Item], list[str]]:
    """한 플랫폼의 후보를 모은다. 경로 하나가 실패해도 예외를 밖으로 내보내지 않는다."""
    items, failures = [], []
    for source in SOURCES[platform]:
        if source is from_google_news and not USE_GOOGLE_NEWS:
            continue
        try:
            items += source(platform)
        except Exception as exc:
            log.warning("%s: %s 실패 (%s: %s)", platform, SOURCE_NAMES[source], type(exc).__name__, exc)
            failures.append(SOURCE_NAMES[source])
    return items, failures


def collect_substitutes(topic: str) -> list[Item]:
    """부족분을 채울 대체 소식. 출처를 번갈아 섞는다."""
    pools = []
    for name, url in SUBSTITUTE_FEEDS[topic].items():
        try:
            pools.append([
                Item("", topic, title, entry.link, name, entry_time(entry), substitute=True)
                for entry in read_feed(url)[:30]
                if (title := clean_title(entry.get("title"))) and not SPAM.search(title)])
        except Exception as exc:
            log.warning("대체 출처 %s 실패 (%s: %s)", name, type(exc).__name__, exc)
    longest = max(map(len, pools), default=0)
    return [pool[i] for i in range(longest) for pool in pools if i < len(pool)]


# ── 선별 ────────────────────────────────────────────────────────────────
def build_sections(seen: dict[str, str]) -> list[Section]:
    with ThreadPoolExecutor(max_workers=8) as pool:
        native_jobs = {p: pool.submit(collect, p) for p in PLATFORMS}
        substitute_jobs = {t: pool.submit(collect_substitutes, t) for t in QUOTA}
        native = {p: job.result() for p, job in native_jobs.items()}
        substitutes = {t: job.result() for t, job in substitute_jobs.items()}

    used = set(seen)  # 지난 메일에 실은 글과 이번에 고른 글

    def take(candidates: list[Item], count: int) -> list[Item]:
        picked = []
        for item in candidates:
            if len(picked) >= count:
                break
            keys = {url_key(item.url), title_key(item.title)}
            if item.url.startswith(("https://", "http://")) and not keys & used:
                used.update(keys)
                picked.append(item)
        return picked

    sections = []
    for platform in PLATFORMS:
        candidates, failures = native[platform]
        chosen: list[Item] = []
        for topic, quota in QUOTA.items():  # 1) 주제별 몫을 원본 글로 채운다
            chosen += take([i for i in candidates if i.topic == topic], quota)
        chosen += take(candidates, PER_PLATFORM - len(chosen))  # 2) 남는 자리도 원본 글을 먼저 쓴다
        while len(chosen) < PER_PLATFORM:  # 3) 그래도 부족하면 가장 모자란 주제의 대체 소식을 넣는다
            count = {t: sum(i.topic == t for i in chosen) for t in QUOTA}
            for topic in sorted(QUOTA, key=lambda t: count[t] - QUOTA[t]):
                extra = take(substitutes[topic], 1)
                if extra:
                    chosen += extra
                    break
            else:
                break  # 대체 소식도 바닥났다
        for item in chosen:
            item.platform = platform
        order = list(QUOTA)
        chosen.sort(key=lambda i: order.index(i.topic))
        sections.append(Section(platform, chosen, failures))
        log.info("%s: %s", platform, sections[-1].note)
    return sections


# ── 이미 보낸 글 기록 ────────────────────────────────────────────────────
def load_seen() -> dict[str, str]:
    oldest = (datetime.now(KST) - timedelta(days=SEEN_DAYS)).date().isoformat()
    try:
        return {k: d for k, d in json.loads(SEEN_FILE.read_text("utf-8")).items() if d >= oldest}
    except FileNotFoundError:
        return {}
    except Exception as exc:
        log.warning("이전 발송 기록을 읽지 못해 새로 시작합니다 (%s)", type(exc).__name__)
        return {}


def save_seen(seen: dict[str, str], sections: list[Section]) -> None:
    today = datetime.now(KST).date().isoformat()
    for item in (i for s in sections for i in s.items):
        seen[url_key(item.url)] = seen[title_key(item.title)] = today
    SEEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    SEEN_FILE.write_text(json.dumps(seen, ensure_ascii=False, indent=0), "utf-8")


# ── 메일 본문 ────────────────────────────────────────────────────────────
COLORS = {AI: "#1d4ed8", CHINA: "#b91c1c", SCENERY: "#047857"}
FOOTER = ("Google 뉴스로 찾은 링크는 Google 주소를 거쳐 원본 게시물로 이동합니다. '대체' 표시는 해당 플랫폼 글이 아니라 "
          "부족분을 채운 다른 출처의 소식입니다. 순서는 각 경로의 추천 수 또는 관련도 기준이며 플랫폼의 실제 좋아요 순위가 아닙니다.")


def meta_line(item: Item) -> str:
    when = f" · {item.published.astimezone(KST):%m/%d %H:%M}" if item.published else ""
    return f"{'대체: ' if item.substitute else ''}{item.via}{when}"


def render_text(sections: list[Section], heading: str) -> str:
    lines = [heading, ""]
    for section in sections:
        lines += [f"■ {section.platform}", f"  ({section.note})", ""]
        for n, item in enumerate(section.items, 1):
            lines += [f"{n}. [{item.topic}] {item.title}", f"   {meta_line(item)}", f"   {item.url}", ""]
    return "\n".join(lines + ["-" * 30, FOOTER])


def render_html(sections: list[Section], heading: str) -> str:
    esc = html.escape
    blocks = []
    for section in sections:
        rows = "".join(
            f'<tr><td valign="top" style="padding:10px 8px 10px 0;color:#6b7280;font-size:13px;width:22px">{n}</td>'
            f'<td style="padding:10px 0;border-bottom:1px solid #e5e7eb">'
            f'<span style="color:{COLORS[item.topic]};font-size:12px;font-weight:bold">[{esc(item.topic)}]</span><br>'
            f'<a href="{esc(item.url)}" style="color:#111827;font-size:15px;line-height:1.5">{esc(item.title)}</a><br>'
            f'<span style="color:#6b7280;font-size:12px">{esc(meta_line(item))}</span></td></tr>'
            for n, item in enumerate(section.items, 1))
        blocks.append(
            f'<h2 style="font-size:18px;margin:28px 0 4px;color:#111827">{esc(section.platform)}</h2>'
            f'<p style="font-size:12px;color:#6b7280;margin:0 0 6px">{esc(section.note)}</p>'
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0">{rows}</table>')
    return (
        '<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1"></head>'
        '<body style="margin:0;background:#ffffff;font-family:\'Malgun Gothic\',\'Apple SD Gothic Neo\',sans-serif">'
        '<div style="max-width:680px;margin:0 auto;padding:20px">'
        f'<h1 style="font-size:21px;color:#111827;margin:0">{esc(heading)}</h1>{"".join(blocks)}'
        f'<p style="font-size:12px;color:#6b7280;line-height:1.6;margin-top:28px">{esc(FOOTER)}</p>'
        "</div></body></html>")


def build_message(sections: list[Section], sender: str, recipient: str) -> EmailMessage:
    now = datetime.now(KST)
    total = sum(len(s.items) for s in sections)
    day = f"{now:%Y-%m-%d} ({'월화수목금토일'[now.weekday()]})"
    heading = f"{day} AI · China Tech · 풍경 {total}건"
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = f"[데일리 브리핑] {heading}", sender, recipient
    msg.set_content(render_text(sections, heading))
    msg.add_alternative(render_html(sections, heading), subtype="html")
    return msg


# ── 발송 ────────────────────────────────────────────────────────────────
def send(msg: EmailMessage, sender: str, password: str) -> None:
    for attempt in range(1, 4):
        try:
            with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as smtp:
                smtp.login(sender, password)
                smtp.send_message(msg)
            return
        except smtplib.SMTPAuthenticationError:
            raise  # 비밀번호가 틀리면 다시 해도 소용없다
        except (smtplib.SMTPException, OSError) as exc:
            log.warning("발송 %d번째 시도 실패 (%s)", attempt, type(exc).__name__)
            if attempt == 3:
                raise
            time.sleep(5 * attempt)


def main() -> int:
    parser = argparse.ArgumentParser(description="데일리 소셜 브리핑")
    parser.add_argument("--dry-run", action="store_true", help="메일을 보내지 않고 out/에 미리보기를 저장")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s", stream=sys.stdout)

    env = {k: os.getenv(k, "").strip() for k in ("GMAIL_ADDRESS", "GMAIL_APP_PASSWORD", "RECIPIENT_EMAIL")}
    missing = [k for k, v in env.items() if not v]
    if missing and not args.dry_run:
        log.error("GitHub Secrets가 비어 있습니다: %s", ", ".join(missing))
        return 1

    seen = load_seen()
    sections = build_sections(seen)
    if args.dry_run:
        msg = build_message(sections, "sender@example.com", "recipient@example.com")
        out = ROOT / "out"
        out.mkdir(exist_ok=True)
        (out / "preview.txt").write_text(msg.get_body(("plain",)).get_content(), "utf-8")
        (out / "preview.html").write_text(msg.get_body(("html",)).get_content(), "utf-8")
        log.info("미리보기를 %s 폴더에 저장했습니다. 메일은 보내지 않았습니다.", out)
        return 0

    msg = build_message(sections, env["GMAIL_ADDRESS"], env["RECIPIENT_EMAIL"])
    try:
        send(msg, env["GMAIL_ADDRESS"], env["GMAIL_APP_PASSWORD"].replace(" ", ""))
    except smtplib.SMTPAuthenticationError:
        log.error("Gmail 로그인 실패: GMAIL_ADDRESS와 16자리 앱 비밀번호(GMAIL_APP_PASSWORD)를 확인하세요.")
        return 1
    except (smtplib.SMTPException, OSError) as exc:
        log.error("메일 발송 실패: %s", type(exc).__name__)
        return 1
    save_seen(seen, sections)
    log.info("메일을 보냈습니다: %d건", sum(len(s.items) for s in sections))
    return 0


if __name__ == "__main__":
    sys.exit(main())
