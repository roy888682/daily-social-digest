"""데일리 소셜 브리핑: 5개 플랫폼 x 30건을 모아 한국어 설명과 함께 Gmail로 보낸다.

로그인이 필요한 페이지는 긁지 않는다. 공개 API와 공개 RSS만 읽는다.
주소와 앱 비밀번호는 환경 변수(GitHub Secrets)로만 받는다.

사용법
  python src/main.py --dry-run   메일을 보내지 않고 out/ 폴더에 미리보기를 만든다
  python src/main.py             수집한 뒤 메일을 보낸다
"""
from __future__ import annotations

import argparse
import html
import io
import json
import logging
import os
import random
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
from PIL import Image

from explain import explain

log = logging.getLogger("digest")
KST = timezone(timedelta(hours=9))
ROOT = Path(__file__).resolve().parent.parent
SEEN_FILE = ROOT / "data" / "seen.json"
SEEN_DAYS = 14
USER_AGENT = "daily-digest/1.0 (personal RSS reader)"

# ── 설정 ────────────────────────────────────────────────────────────────
AI, CHINA, SCENERY, HOT = "최신 AI 관련 소식", "China Tech", "풍경", "오늘의 인기 소식"
QUOTA = {AI: 10, CHINA: 10, SCENERY: 10}  # 모자라면 그 플랫폼의 인기 소식으로 채운다
PER_PLATFORM = sum(QUOTA.values())  # 플랫폼당 30건, 5개 플랫폼 = 150건
PLATFORMS = {  # 이름: 원본으로 인정하는 도메인
    "x.com": ("x.com", "twitter.com"),
    "Threads": ("threads.com", "threads.net"),
    "Reddit": ("reddit.com",),
    "Instagram": ("instagram.com",),
    "Facebook": ("facebook.com",),
}
# 저장소 변수 USE_GOOGLE_NEWS=false 로 Google 뉴스 RSS 경로를 끌 수 있다.
USE_GOOGLE_NEWS = os.getenv("USE_GOOGLE_NEWS", "").strip().lower() != "false"
NEWS_QUERY = {  # 플랫폼마다 8번 검색한다
    AI: ('(OpenAI OR Anthropic OR ChatGPT OR "AI model" OR "Google Gemini")',),
    CHINA: ('(DeepSeek OR Unitree OR "Chinese AI" OR "China tech" OR "Chinese robot" OR "Huawei chip" OR "Alibaba Qwen")',
            '("Chinese EV" OR "Chinese tech" OR "China chip" OR ByteDance OR Tencent OR Xiaomi OR BYD OR Kimi)'),
    SCENERY: ('("landscape photography" OR "sunset over" OR "sunrise over" OR "beautiful sunset" OR "mountain lake")',
              '("northern lights" OR "waterfall" OR "nature photography" OR "beautiful sunrise" OR "mountain view")',
              '("cityscape" OR "city skyline" OR "city lights" OR "night view" OR "old town")',
              '("street photography" OR "travel photography" OR "portrait photography")'),
    HOT: ('("breaking news" OR breaking OR viral)',),
}
# Threads에서 '페디버스 공유'를 켜서 Mastodon 공개 API로 읽을 수 있는 계정
THREADS_ACCOUNTS = ("techcrunch", "theinformation", "verge", "semafor", "9to5google", "9to5mac", "petapixel",
                    "mkbhd", "zuck", "mosseri", "flipboard")
SUBSTITUTE_FEEDS = {  # 플랫폼 글만으로 30건이 안 될 때 쓰는 대체 출처
    AI: {
        "TechCrunch": "https://techcrunch.com/category/artificial-intelligence/feed/",
        "The Verge": "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml",
    },
    CHINA: {
        "TechNode": "https://technode.com/feed/",
        "SCMP": "https://www.scmp.com/rss/36/feed",
    },
    SCENERY: {
        "Flickr 자연": "https://www.flickr.com/services/feeds/photos_public.gne?tags=landscape,sunset&tagmode=all&format=rss2",
        "Flickr 도시": "https://www.flickr.com/services/feeds/photos_public.gne?tags=cityscape&format=rss2",
        "Flickr 인물": "https://www.flickr.com/services/feeds/photos_public.gne?tags=people,landscape&tagmode=all&format=rss2",
    },
    HOT: {
        "연합뉴스": "https://www.yna.co.kr/rss/news.xml",
        "BBC": "https://feeds.bbci.co.uk/news/rss.xml",
    },
}

# 풍경 구역에 넣는 사진 미리보기. Wikimedia Commons에서 심사를 거친 사진 분류만 쓴다.
PHOTOS_PER_MAIL = 10
PHOTO_GOAL = 70  # AI가 보고 빼는 사진이 있어 실을 50장보다 넉넉히 모은다
PHOTO_CATEGORIES = {
    "자연": ("Featured pictures of landscapes", "Featured pictures of mountains", "Featured pictures of lakes",
           "Featured pictures of waterfalls", "Featured pictures of coasts", "Featured pictures of beaches",
           "Featured pictures of forests", "Featured pictures of sunrises", "Quality images of landscapes"),
    "도시": ("Featured pictures of cityscapes", "Featured pictures of skylines", "Featured pictures of bridges",
           "Quality images of cityscapes", "Quality images of streets", "Quality images of skyscrapers"),
    "인물": ("Quality images of people", "Quality images of hiking", "Quality images of boats", "Quality images of cycling",
           "Quality images of paragliding", "Quality images of markets", "Featured pictures of agriculture"),
}
PEOPLE = re.compile(  # 인물 분류에는 증명사진이나 행사 사진도 많아서, 풍경 속 사람을 설명한 사진만 쓴다
    r"\b(hik(?:ers?|ing) (?!trail|path|route|sign|and foot)|trekkers?|climbers?|mountaineers?|paraglid\w*"
    r"|farmers?|harvest\w*|walkers?|walking|strolling|surfers?|swimmers?|bathers?|cyclists?|cycling|rowers?|kayak\w*|canoe\w*|sailors?"
    r"|skiers?|tourists?|visitors?|villagers?|travell?ers?|pilgrims?|monks?|nomads?|hawkers?|vendors?"
    r"|(?:people|persons?|m[ae]n|wom[ae]n|boys?|girls?|child(?:ren)?|couple|family|friends)"
    r" (?:\w+ing|at|on|in|by|near|along|with|from))\b", re.I)
COLLECT_TIME, LOOK_TIME, PHOTO_TIME = 3 * 60, 9 * 60, 2 * 60  # 초. 사진 모으기, AI가 사진 보기, 못 본 사진의 제목 풀이
GRID = 3  # 사진을 가로세로 3칸으로 나눠 확대한 조각도 AI에게 보여 준다. 나누지 않으면 작은 새나 고양이를 놓친다
SPARE = 10  # 그림이 있는 풍경 글에서 동물이 나올 때 바꿔 넣을 여분
ANIMAL = re.compile(  # 풍경에서는 동물이 나오는 글과 사진을 모두 뺀다
    r"\b(animals?|wildlife|fauna|zoo\w*|safari|livestock|cattle|cows?|calf|calves|bulls?|oxen|ox|buffalo(?:es)?|bisons?|yaks?|horses?"
    r"|pon(?:y|ies)|donkeys?|mules?|camels?|llamas?|alpacas?|sheep|lambs?|goats?|pigs?|boars?|deers?|chital|elks?|moose|reindeers?"
    r"|caribous?|antelopes?|gazelles?|impalas?|zebras?|giraffes?|elephants?|rhino\w*|hippo\w*|lions?|tigers?|leopards?|cheetahs?"
    r"|jaguars?|lynx|cats?|kittens?|dogs?|pupp(?:y|ies)|pets?|wol(?:f|ves)|fox(?:es)?|bears?|pandas?|monkeys?|macaques?|apes?|gorillas?"
    r"|kangaroos?|koalas?|rabbits?|hares?|squirrels?|marmots?|beavers?|otters?|hedgehogs?|badgers?|mouse|mice|rats?|bats?|ibex\w*|chamois"
    r"|birds?|\w*birds?|ducks?|geese|goose|swans?|\w*gulls?|pigeons?|doves?|crows?|ravens?|owls?|hawks?|falcons?|eagles?|vultures?"
    r"|storks?|herons?|egrets?|pelicans?|flamingos?|penguins?|parrots?|peacocks?|puffins?|chickens?|roosters?|hens?|ostrich\w*"
    r"|snakes?|lizards?|geckos?|iguanas?|crocodiles?|alligators?|turtles?|tortoises?|frogs?|toads?|sharks?|whales?"
    r"|fish\w*|angl(?:ers?|ing)|seafood|shells?|clams?|oysters?"  # 낚시와 어시장 사진에는 새와 생선이 함께 찍히기 쉽다
    r"|dolphins?|seals?|sea lions?|walrus\w*|crabs?|lobsters?|octopus\w*|jellyfish|corals?|snails?|insects?|butterfl(?:y|ies)|moths?"
    r"|dragonfl(?:y|ies)|bees?|beetles?|ants?|spiders?|herds?|flocks?|shepherds?|grazing)\b"
    r"|동물|강아지|고양이|야생|조류|철새|갈매기|물고기|곤충|나비|가축", re.I)

# ── 주제 판별(제목 기준, 위에서부터 먼저 맞는 주제) ─────────────────────
TOPIC_RULES = (
    (CHINA, re.compile(
        r"\b(deepseek|huawei|alibaba|qwen|tencent|bytedance|baidu|xiaomi|byd|smic|unitree|moonshot"
        r"|kimi|zhipu|minimax|catl|xpeng|dji"
        r"|(?:chinese|china['’]?s?) (?:ai|tech\w*|chip\w*|ev|evs|robot\w*|model\w*|semiconductor\w*|startup\w*))\b",
        re.I)),
    (AI, re.compile(
        r"\b(ai|agi|llms?|gpt[-\w.]*|chatgpt|openai|anthropic|claude"
        r"|google gemini|gemini (?:\d[\w.]*|helium|hydrogen|titanium|neon|carbon)|deepmind"
        r"|opus|(?:sonnet|haiku|fable|astra) \d[\w.]*"
        r"|copilot|mistral|hugging ?face|machine learning|agentic|midjourney|grok|xai)\b|인공지능", re.I)),
    (SCENERY, re.compile(
        # Sunset/Sunrise는 지명·회사명·방송 제목으로도 쓰여서, 소문자이거나 장소가 이어질 때만 인정한다
        r"\b(?:sunset|sunrise)s?\b|\b(?:Sunset|Sunrise)s? (?:over|at|on|from|in|behind|photo\w*)\b"
        r"|\b[Mm]ountain (?:view|range|lake)s?\b"  # 대문자 Mountain Lake, Mountain View는 시설과 도시 이름
        r"|\bskylines?\b|\b(?:City )?Skyline (?:at|of|over|from)\b"  # 대문자 Skyline은 자동차 이름으로도 쓰인다
        r"|(?i:#(?:sunset|sunrise|landscape|cityscape|streetphoto)\w*|\b(?:landscape photo\w*|scenery|scenic"
        r"|cityscapes?|city lights|night views?|old town|(?:street|travel|portrait) photography"
        r"|waterfalls?|northern lights|aurora borealis|seascapes?|nature photography)\b)|풍경|노을|일출|야경")),
)
SCENERY_NOISE = re.compile(
    r"\b(bingo|vehicle|blvd|boulevard|lane|traffic|uv index|forecast|game|gaming|murder|police|killed|crash"
    r"|shooting|election|mortgage|realtor|apartment|sq ?ft|tickets?|concert|album|episode|season \d"
    r"|jewel\w*|choker|necklace|earrings?|dress|makeup|wedding|fashion|prompt|nissan|oil on|acrylic|canvas|how to draw"
    r"|hospice|nursing|lunch|dinner|musicfest|festival|venue)\b", re.I)
SPAM = re.compile(
    r"\b(for sale|whatsapp|dm (?:me|us|ur)|order now|call now|giveaway|airdrop|casino|promo code|discount"
    r"|in stock|free shipping|link in bio|follow (?:me|us|for more|@\w+)|join me live|service month|unboxing"
    r"|warranty|laki|namba|nsfw|onlyfans|long or short|\d+x leverage|copy trading)\b", re.I)


@dataclass
class Item:
    platform: str
    topic: str
    title: str
    url: str
    via: str  # 어떤 경로로 찾았는지
    published: datetime | None = None
    substitute: bool = False
    text: str = ""  # 설명의 근거가 되는 게시물 본문
    headline: str = ""
    detail: str = ""
    image: str = ""  # 미리보기 그림 주소
    full: str = ""  # 미리보기를 누르면 열리는 큰 이미지. 비어 있으면 원본 글을 연다
    kind: str = ""  # 풍경 그림의 종류: 자연, 도시, 인물(동물과 기타는 싣지 않는다)
    checked: bool = False  # AI가 그림을 직접 봤는지
    animals: str = ""  # AI가 그림에서 찾은 동물
    data: list[bytes] = field(default_factory=list, repr=False)  # AI에게 보여 줄 그림(전체 1장과 확대한 조각)


@dataclass
class Section:
    platform: str
    items: list[Item] = field(default_factory=list)
    photos: list[Item] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)

    @property
    def note(self) -> str:
        """원본·대체 건수와 폴백 안내 문구."""
        alt = sum(i.substitute for i in self.items)
        parts = [f"원본 플랫폼 {len(self.items) - alt}건, 대체 출처 {alt}건"]
        hot = sum(i.topic == HOT and not i.substitute for i in self.items)
        if hot:
            parts.append(f"주제 소식이 모자라 이 플랫폼의 인기 소식 {hot}건으로 채움")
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


def plain(raw: str, limit: int = 900) -> str:
    """태그, 링크, 플랫폼 꼬리표를 지운 본문."""
    text = html.unescape(re.sub(r"<[^>]+>", " ", html.unescape(raw or "")))
    text = re.sub(r"https?:/\S*|\bhttps?:?(?=\s|$)|\b[\w-]+\.[a-z]{2,4}/\S+", "", text)  # bit.ly/... 같은 짧은 주소 포함
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"\s+-\s+(X|Threads|Instagram|Facebook|Reddit)$", "", text).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def clean_title(raw: str) -> str:
    """목록에 보일 한 줄 제목. 내용이 없으면 빈 문자열."""
    text = plain(raw, 120)
    if re.fullmatch(r".{0,80}\(@[\w.]+\)(\s*(on|•)\s*Threads.*)?", text):
        return ""  # "이름 (@계정) on Threads"처럼 계정 이름만 있는 결과
    if text.startswith("@") or len(re.sub(r"[#@]\S+|[\W_]+", "", text)) < 10:
        return ""  # 남에게 단 답글, 해시태그나 이모지뿐인 결과
    return text


def classify(text: str, body: str = "") -> str | None:
    """주제를 고른다. 맞는 주제가 없으면 HOT, 광고성 글이나 (본문까지 보아) 동물이 나오는 풍경 글이면 None."""
    if SPAM.search(text):
        return None
    for topic, rule in TOPIC_RULES:
        if rule.search(text):
            if topic == SCENERY and ANIMAL.search(f"{text} {body}"):
                return None
            return HOT if topic == SCENERY and SCENERY_NOISE.search(text) else topic
    return HOT


STORY_COMMON = {w[:5] for w in (
    "this that with from have will your about after more than their they been just into over what when also says said "
    "were which while there these those only most first model models openai anthropic chatgpt claude google gemini "
    "deepseek china chinese artificial intelligence breaking news").split()}


def story_words(item: Item) -> set[str]:
    """같은 사건인지 견줄 낱말(어미 차이를 줄이려고 앞 5글자만)과 k3.2, 5.6 같은 버전 이름."""
    text = (item.text or item.title)[:300].lower()
    return ({w[:5] for w in re.findall(r"[^\W\d_]{4,}", text)} - STORY_COMMON) | set(re.findall(r"\b[a-z]?\d+\.\d+\b", text))


def same_story(a: set[str], b: set[str]) -> bool:
    common = len(a & b)
    return common >= 3 and common >= 0.3 * min(len(a), len(b))


def entry_time(entry) -> datetime | None:
    stamp = entry.get("published_parsed") or entry.get("updated_parsed")
    return datetime.fromtimestamp(timegm(stamp), timezone.utc) if stamp else None


def read_feed(url: str, params: dict | None = None) -> list:
    feed = feedparser.parse(fetch(url, params).content)
    if feed.bozo and not feed.entries:
        raise ValueError("피드 형식을 읽을 수 없음")
    return feed.entries


# ── 미리보기 그림 ────────────────────────────────────────────────────────
def post_image(post: dict) -> tuple[str, str]:
    """Threads 글에 딸린 그림의 (미리보기, 큰 이미지) 주소."""
    if post.get("sensitive"):
        return "", ""
    for media in post.get("media_attachments") or []:
        if media.get("preview_url"):  # 동영상은 첫 장면을 보여 주고, 누르면 원본 글을 연다
            return media["preview_url"], (media.get("url") or "") if media.get("type") == "image" else ""
    image = (post.get("card") or {}).get("image") or ""
    return image, image


def feed_image(entry) -> tuple[str, str]:
    """RSS 항목에 딸린 그림의 (미리보기, 큰 이미지) 주소."""
    big = [x.get("url") for x in entry.get("media_content", []) if str(x.get("type", "image")).startswith("image")]
    small = [x.get("url") for x in entry.get("media_thumbnail", [])]
    body = " ".join([entry.get("summary") or "", *(c.get("value") or "" for c in entry.get("content", []))])
    for url in (*big, *small, *re.findall(r'<img[^>]+src="([^"]+)"', body)):
        url = html.unescape(url or "")
        if url.startswith("https://"):
            if host_of(url) == "live.staticflickr.com":
                return re.sub(r"_b\.jpg$", "_z.jpg", url), url
            return url, "" if url in small else url  # 작은 그림뿐이면 원본 페이지를 연다
    return "", ""


def commons(**params) -> dict:
    """Wikimedia Commons에 묻는다. 연달아 물으면 거절당하므로 2초씩 띄우고, 거절당하면 15초 뒤 한 번 더 묻는다."""
    error: Exception | None = None
    for rest in (2, 15):
        time.sleep(rest)
        try:
            return fetch("https://commons.wikimedia.org/w/api.php",
                         {"action": "query", "format": "json", "formatversion": 2, **params}).json()["query"]
        except Exception as exc:
            error = exc
    raise error


def collect_photos(seen=()) -> list[Item]:
    """Wikimedia Commons에서 자연·도시·인물 사진을 무작위로 고른다. 실패해도 예외를 밖으로 내보내지 않는다."""
    photos, used, deadline = [], set(seen), time.monotonic() + COLLECT_TIME
    for n, (kind, categories) in enumerate(reversed(PHOTO_CATEGORIES.items())):  # 후보가 적은 인물부터
        need = (PHOTO_GOAL - len(photos)) // (len(PHOTO_CATEGORIES) - n)  # 앞에서 모자란 만큼 뒤에서 더 모은다
        ids, found = set(), []
        for category in categories if kind == "인물" else random.sample(categories, 2):  # 날마다 다른 분류를 섞는다
            try:
                pages = commons(list="categorymembers", cmtitle=f"Category:{category}", cmtype="file", cmprop="ids",
                                cmlimit=500, cmdir=random.choice(("asc", "desc")))["categorymembers"]
                ids |= {page["pageid"] for page in pages}
            except Exception as exc:
                log.warning("%s 사진 분류 1개 실패 (%s: %s)", kind, type(exc).__name__, str(exc)[:60])
        picks = random.sample(sorted(ids), len(ids))
        for start in range(0, min(len(picks), 500), 50):
            if len(found) >= need or time.monotonic() > deadline:
                break
            try:
                pages = commons(prop="imageinfo", pageids="|".join(map(str, picks[start:start + 50])), iiurlwidth=500,
                                iiprop="url|size|mime|extmetadata", iiextmetadatalanguage="en",
                                iiextmetadatafilter="ImageDescription|Artist|LicenseShortName|Categories")["pages"]
                for photo in filter(None, (photo_item(page, kind) for page in pages)):
                    keys = {url_key(photo.url), title_key(photo.title)}  # 같은 장면을 연달아 찍은 사진은 제목이 같다
                    if not keys & used:
                        used |= keys
                        found.append(photo)
            except Exception as exc:
                log.warning("%s 사진 정보 1묶음 실패 (%s: %s)", kind, type(exc).__name__, str(exc)[:60])
        photos += found[:need]
    random.shuffle(photos)
    return photos


def photo_item(page: dict, kind: str = "자연") -> Item | None:
    info = page["imageinfo"][0]
    if info["mime"] != "image/jpeg" or info["width"] <= 1920 or not 1.25 <= info["width"] / info["height"] <= 2:
        return None  # 작은 사진, 그리고 두 줄 배열에서 크기가 어긋나는 세로 사진과 파노라마는 뺀다
    raw = {k: str(v.get("value") or "") for k, v in info.get("extmetadata", {}).items()}
    meta = {k: re.sub(r"\( | (?=[,.)])", lambda x: x[0].strip(), plain(v)).replace("(category)", "").strip()
            for k, v in raw.items()}  # 링크 태그를 지운 자리에 남은 빈칸 정리
    name = page["title"].removeprefix("File:").rsplit(".", 1)[0]
    about, thumb = meta.get("ImageDescription", ""), info["thumburl"].split("?")[0]
    if ANIMAL.search(f"{name} {about} {raw.get('Categories', '')}".replace("_", " ")):
        return None
    if kind == "인물" and not PEOPLE.search(f"{name} {about}"):
        return None
    full = thumb.replace("/500px-", "/1920px-")  # 원본 파일은 수십 MB라 1920px로 줄인 그림을 연다
    credit = " · ".join(x for x in (plain(meta.get("Artist", ""), 40), meta.get("LicenseShortName", "")) if x)
    return Item("Wikimedia Commons", SCENERY, plain(about, 80) or name, info["descriptionurl"],
                credit or "Wikimedia Commons", text=f"{name}\n{about}".strip(), image=thumb, full=full, kind=kind)


def jpeg(picture: Image.Image) -> bytes:
    out = io.BytesIO()
    picture.save(out, "JPEG", quality=88)
    return out.getvalue()


def load_picture(item: Item) -> None:
    """AI에게 보여 줄 그림을 내려받아 전체 1장과 확대한 조각으로 나눈다. 못 받으면 비워 둔다."""
    for url in filter(None, (item.full, item.image)):  # 누르면 열리는 큰 그림을 먼저 쓴다
        try:
            picture = Image.open(io.BytesIO(fetch(url).content)).convert("RGB")
            picture.thumbnail((1920, 1920))
            w, h = picture.width / GRID, picture.height / GRID
            crops = [picture.crop((int(max(x * w - 40, 0)), int(max(y * h - 40, 0)),  # 경계의 동물이 잘리지 않게 겹친다
                                   int(min(x * w + w + 40, picture.width)), int(min(y * h + h + 40, picture.height))))
                     for y in range(GRID) for x in range(GRID)]
            picture.thumbnail((1280, 1280))
            item.data = [jpeg(p) for p in (picture, *crops)]
            return
        except Exception as exc:
            log.warning("그림 1장을 받지 못함 (%s)", type(exc).__name__)


def check_scenery(sections: list[Section], key: str) -> str:
    """풍경 그림을 AI가 직접 보게 해 동물 사진을 뺀다. 남은 사진은 자연·도시·인물이 고르게 섞이도록 나눠 싣는다.

    AI가 보지 못한 그림은 동물이 있을 수 있어 싣지 않고, 몇 장을 뺐는지 알리는 문구를 돌려준다.
    """
    scenic = [i for s in sections for i in s.items if i.topic == SCENERY and i.image]  # 분류가 덜 정확한 쪽부터 본다
    scenic += [p for s in sections for p in s.photos]
    if key:
        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(load_picture, scenic))
        explain([i for i in scenic if i.data], key, LOOK_TIME, look=True)
    natives = {id(i) for s in sections for i in s.items if not i.substitute}
    for item in scenic:
        item.data = []
        if id(item) in natives:  # 플랫폼 글은 그림이 아니라 글을 근거로 설명한다
            item.headline = item.detail = ""
    log.info("풍경 그림 %d장 중 %d장 확인, 동물 %d장과 풍경이 아닌 %d장 제외", len(scenic), sum(i.checked for i in scenic),
             sum(i.kind == "동물" for i in scenic), sum(i.kind == "기타" and id(i) not in natives for i in scenic))
    for item in scenic:
        if item.kind in ("동물", "기타"):
            log.info("뺀 그림 | %s | %s | %s", item.kind, item.animals, item.image)

    unseen = [i for i in scenic if not i.checked]
    for item in unseen:
        item.image = item.full = ""
    count: dict[str, int] = {}
    ranked = []
    for photo in (p for s in sections for p in s.photos if p.checked and p.kind not in ("동물", "기타")):
        count[photo.kind] = count.get(photo.kind, 0) + 1
        ranked.append((count[photo.kind], photo.kind, photo))
    photos = [photo for _, _, photo in sorted(ranked, key=lambda x: x[:2])]  # 종류마다 한 장씩 돌아가며
    for n, section in enumerate(sections):
        section.photos = photos[n::len(sections)][:PHOTOS_PER_MAIL]
        keep = [i for i in section.items if i.kind != "동물" and not (i.substitute and i.kind == "기타")]
        spare = sorted((i for i in keep if i.substitute and i.topic == SCENERY), key=lambda i: not i.checked)
        extra = {id(i) for i in spare[max(len(spare) - max(len(keep) - PER_PLATFORM, 0), 0):]}
        section.items = [i for i in keep if id(i) not in extra]
    return f"풍경 그림 {len(unseen)}장은 AI가 확인하지 못해 싣지 않았습니다. 동물이 있을 수 있기 때문입니다." if unseen else ""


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
        topic = classify(title) if title else None
        if topic and belongs_to(url, platform) and re.search(r"/(status|comments|s|post|p|reel)/", url):
            when = datetime.fromtimestamp(hit["created_at_i"], timezone.utc)
            text = plain(hit.get("title"))
            slug = re.search(r"/comments/\w+/(\w+)", url)  # Reddit 주소에는 원래 글 제목이 들어 있다
            if slug and title_key(slug[1])[2:30] not in title_key(title):
                text += f"\n주소에 남은 원래 제목(문장부호 없음, 끝이 잘릴 수 있음): {slug[1].replace('_', ' ')}"
            items.append(Item(platform, topic, title, url, "Hacker News", when, text=text))
    return items


def from_google_news(platform: str) -> list[Item]:
    """Google 뉴스 RSS에서 최근 2일 안에 색인된 해당 플랫폼 공개 게시물을 찾는다."""
    items, error = [], None
    for wanted, query in ((topic, q) for topic, queries in NEWS_QUERY.items() for q in queries):
        try:
            entries = read_feed("https://news.google.com/rss/search", {
                "q": f"{query} site:{PLATFORMS[platform][0]} when:2d", "hl": "en-US", "gl": "US", "ceid": "US:en"})
        except Exception as exc:  # 검색 하나가 실패해도 나머지는 계속 찾는다
            log.warning("%s: Google 뉴스 검색 1건 실패 (%s)", platform, type(exc).__name__)
            error = exc
            continue
        for rank, entry in enumerate(entries):
            title = clean_title(entry.get("title"))
            topic = classify(title, plain(entry.get("title"))) if len(title) >= 25 else None  # 너무 짧은 글은 설명할 내용이 없다
            if topic == HOT != wanted:  # 주제 검색에 섞여 온 무관한 글은 인기 소식으로 치지 않는다
                continue
            if topic and belongs_to(entry.get("source", {}).get("href", ""), platform):
                text = plain(entry.get("title"))
                items.append((len(text) < 80, rank, Item(platform, topic, title, entry.link, "Google 뉴스",
                                                         entry_time(entry), text=text)))
    if error and not items:
        raise error
    # 검색어마다 관련도 순으로 번갈아 고르고, 설명할 내용이 적은 글은 뒤로 보낸다
    return [item for _, _, item in sorted(items, key=lambda x: x[:2])]


def from_fediverse(platform: str) -> list[Item]:
    """페디버스 공유를 켠 Threads 계정의 글을 Mastodon 공개 API로 읽는다."""
    base, items, error = "https://mastodon.social/api/v1/accounts", [], None
    oldest = datetime.now(timezone.utc) - timedelta(days=2)
    for account in THREADS_ACCOUNTS:
        try:
            uid = fetch(f"{base}/lookup", {"acct": f"{account}@threads.net"}).json()["id"]
            posts = fetch(f"{base}/{uid}/statuses", {"limit": 40, "exclude_replies": "true",
                                                      "exclude_reblogs": "true"}).json()
        except Exception as exc:
            log.warning("Threads: @%s 조회 실패 (%s)", account, type(exc).__name__)
            error = exc
            continue
        for post in posts:
            when = datetime.fromisoformat(post["created_at"].replace("Z", "+00:00"))
            title = clean_title(post.get("content"))
            topic = classify(title, plain(post.get("content"))) if title else None
            if topic and when >= oldest and belongs_to(post.get("url") or "", platform):
                likes = (post.get("favourites_count") or 0) + (post.get("reblogs_count") or 0)
                linked = plain((post.get("card") or {}).get("description"))  # 글에 걸린 기사의 소개문
                items.append((likes, when, Item(platform, topic, title, post["url"], f"@{account}", when,
                                                text=f"{plain(post.get('content'))}\n{linked}".strip())))
                items[-1][2].image, items[-1][2].full = post_image(post)
    if error and not items:
        raise error
    return [item for _, _, item in sorted(items, key=lambda x: x[:2], reverse=True)]


SOURCES = {  # 앞에 있는 경로를 먼저 쓴다
    "x.com": (from_google_news, from_hacker_news),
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
            pool, authors = [], []
            for entry in read_feed(url)[:40]:
                who = entry.get("author") or entry.link
                if topic == SCENERY and authors.count(who) >= 2:
                    continue  # 한 사람이 몰아서 올린 비슷한 사진은 2장까지만
                summary = plain(entry.get("summary"))
                title = clean_title(entry.get("title"))
                words = " ".join([title, summary, *(tag.get("term") or "" for tag in entry.get("tags", []))])
                if title and not SPAM.search(title) and not (topic == SCENERY and ANIMAL.search(words)):
                    pool.append(Item("", topic, title, entry.link, name, entry_time(entry), substitute=True,
                                     text=f"{plain(entry.get('title'))}\n{summary}"))
                    pool[-1].image, pool[-1].full = feed_image(entry)
                    authors.append(who)
            pools.append(pool)
        except Exception as exc:
            log.warning("대체 출처 %s 실패 (%s: %s)", name, type(exc).__name__, exc)
    longest = max(map(len, pools), default=0)
    return [pool[i] for i in range(longest) for pool in pools if i < len(pool)]


# ── 선별 ────────────────────────────────────────────────────────────────
def build_sections(seen: dict[str, str]) -> list[Section]:
    with ThreadPoolExecutor(max_workers=8) as pool:
        native_jobs = {p: pool.submit(collect, p) for p in PLATFORMS}
        substitute_jobs = {t: pool.submit(collect_substitutes, t) for t in SUBSTITUTE_FEEDS}
        photo_job = pool.submit(collect_photos, seen)
        native = {p: job.result() for p, job in native_jobs.items()}
        substitutes = {t: job.result() for t, job in substitute_jobs.items()}
        photos = photo_job.result()

    used = set(seen)  # 지난 메일에 실은 글과 이번에 고른 글

    def take(candidates: list[Item], count: int, stories: list[set[str]] | None = None) -> list[Item]:
        """앞에서부터 고른다. stories를 주면 이미 고른 것과 같은 사건을 다룬 글은 건너뛴다."""
        picked = []
        for item in candidates:
            if len(picked) >= count:
                break
            keys = {url_key(item.url), title_key(item.title)}
            if not item.url.startswith(("https://", "http://")) or keys & used:
                continue
            if stories is not None and item.topic != SCENERY:
                words = story_words(item)
                crowded = any(w[-1].isdigit() and sum(w in s for s in stories) >= 2 for w in words)
                if crowded or any(same_story(words, other) for other in stories):  # 같은 버전 이야기는 2건까지
                    continue
                stories.append(words)
            used.update(keys)
            picked.append(item)
        return picked

    sections = []
    for platform in PLATFORMS:
        candidates, failures = native[platform]
        chosen: list[Item] = []
        stories: list[set[str]] = []
        for topic, quota in QUOTA.items():  # 1) 주제별 10건을 원본 글로 채운다
            chosen += take([i for i in candidates if i.topic == topic], quota, stories)
        # 2) 모자라면 이 플랫폼의 인기 소식, 그다음 다른 주제의 남은 글을 쓴다
        chosen += take([i for i in candidates if i.topic == HOT], PER_PLATFORM - len(chosen), stories)
        chosen += take(candidates, PER_PLATFORM - len(chosen))
        while len(chosen) < PER_PLATFORM:  # 3) 그래도 모자라면 가장 부족한 주제부터 대체 소식을 넣는다
            count = {t: sum(i.topic == t for i in chosen) for t in QUOTA}
            for topic in (*sorted(QUOTA, key=lambda t: count[t] - QUOTA[t]), HOT):
                extra = take(substitutes[topic], 1)
                if extra:
                    chosen += extra
                    break
            else:
                break  # 대체 소식도 바닥났다
        if any(i.image for i in chosen if i.topic == SCENERY):
            chosen += take(substitutes[SCENERY], SPARE)  # 그림을 확인한 뒤 남는 만큼 다시 뺀다
        for item in chosen:
            item.platform = platform
        order = [*QUOTA, HOT]
        chosen.sort(key=lambda i: order.index(i.topic))
        sections.append(Section(platform, chosen, take(photos, len(photos) // len(PLATFORMS) + 1), failures))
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
    for item in (i for s in sections for i in (*s.items, *s.photos)):
        seen[url_key(item.url)] = seen[title_key(item.title)] = today
    SEEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    SEEN_FILE.write_text(json.dumps(seen, ensure_ascii=False, indent=0), "utf-8")


# ── 메일 본문 ────────────────────────────────────────────────────────────
STYLE = """body{margin:0;background:#fff;color:#111827;font-family:'Malgun Gothic','Apple SD Gothic Neo',sans-serif}
.w{max-width:680px;margin:0 auto;padding:20px}h1{font-size:21px;margin:0 0 4px}h2{font-size:17px;margin:30px 0 4px}
.i{padding:14px 0;border-bottom:1px solid #e5e7eb}.i a{color:#1d4ed8;font-size:15px;line-height:1.5}
.m{color:#6b7280;font-size:12px;line-height:1.6;margin:2px 0}.d{font-size:14px;line-height:1.7;margin:8px 0 0}
img{border:0;border-radius:6px;height:auto}.i{overflow:hidden}.t{float:right;width:150px;margin:0 0 8px 14px}
.b{display:block;width:100%;max-width:420px;margin:0 0 8px}.g{width:100%;border-collapse:collapse;margin:8px 0 12px}
.g td{width:50%;padding:0 6px 16px;vertical-align:top;font-size:13px;line-height:1.5}.g img{display:block;width:100%;margin:0 0 6px}"""
FOOTER = ("한국어 설명은 AI(Gemini)가 게시물 본문만 보고 쓴 것이라 틀릴 수 있으니 중요한 내용은 원문을 확인하세요. "
          "Google 뉴스로 찾은 링크는 Google 주소를 거쳐 원본 게시물로 이동합니다. '대체' 표시는 해당 플랫폼 글이 아니라 "
          "부족분을 채운 다른 출처의 소식입니다. 풍경 사진 미리보기는 Wikimedia Commons의 공개 사진이며, AI가 사진을 보고 동물이 "
          "나온 것을 뺍니다. x.com, Reddit, Instagram, "
          "Facebook은 글의 이미지를 무료로 제공하지 않아 이 플랫폼의 글에는 미리보기가 없습니다. 글은 최근 2일(Reddit은 최근 7일) 안에서 골랐고, 순서는 각 경로의 추천 수 또는 관련도 기준이며 플랫폼의 실제 좋아요 순위가 아닙니다.")


def meta_line(item: Item) -> str:
    when = f" · {item.published.astimezone(KST):%m/%d %H:%M}" if item.published else ""
    return f"{'대체: ' if item.substitute else ''}{item.via}{when}"


def description(item: Item) -> tuple[str, str]:
    """링크 아래에 넣을 (굵은 한 줄, 설명). 설명을 못 만들었으면 원문을 보여 준다."""
    if item.detail:
        return item.headline, item.detail
    return ("원문", item.text) if len(item.text) > len(item.title) else ("", "")


def grouped(section: Section) -> list[tuple[str, list[Item]]]:
    groups = [(t, [i for i in section.items if i.topic == t]) for t in (*QUOTA, HOT)]
    return [(topic, items) for topic, items in groups if items or (topic == SCENERY and section.photos)]


def picture(item: Item, css: str, width: int) -> str:
    """누르면 큰 이미지가 열리는 미리보기. 그림이 없는 글이면 빈 문자열."""
    if not item.image.startswith("https://"):
        return ""
    esc, target = html.escape, item.full if item.full.startswith("https://") else item.url
    return (f'<a href="{esc(target)}"><img class="{css}" src="{esc(item.image)}" width="{width}" '
            f'alt="{esc(item.headline or item.title)}"></a>')


def gallery(photos: list[Item]) -> str:
    """풍경 사진을 두 줄로 늘어놓는다. 메일 프로그램마다 잘 보이도록 표를 쓴다."""
    esc = html.escape
    cells = [f'<td>{picture(p, "p", 310)}{esc(p.headline or p.title)}'
             f'<br><a class="m" href="{esc(p.url)}">{esc(p.via)}</a></td>' for p in photos]
    rows = "".join(f'<tr>{"".join(cells[i:i + 2])}</tr>' for i in range(0, len(cells), 2))
    return f'<p class="m">사진을 누르면 큰 이미지가 열립니다.</p><table class="g" role="presentation">{rows}</table>'


def topic_title(topic: str, items: list[Item], section: Section) -> str:
    kinds = ", ".join(f"{k} {n}" for k in PHOTO_CATEGORIES if (n := sum(p.kind == k for p in section.photos)))
    photos = f" · 사진 미리보기 {len(section.photos)}장({kinds})" if topic == SCENERY and section.photos else ""
    return f"{topic} {len(items)}건{photos}"


def render_text(section: Section, heading: str, notice: str) -> str:
    lines, n = [heading, section.note, *([notice] if notice else []), ""], 0
    for topic, items in grouped(section):
        lines += [f"■ {topic_title(topic, items, section)}", ""]
        for photo in section.photos if topic == SCENERY else []:
            lines += [f"[사진] {photo.headline or photo.title}", f"   {photo.full}", f"   {photo.via}", ""]
        for item in items:
            n += 1
            lines += [f"{n}. [{topic}] {item.title}", f"   {item.url}", f"   {meta_line(item)}"]
            lines += [f"   {part}" for part in description(item) if part] + [""]
    return "\n".join(lines + ["-" * 30, FOOTER])


def render_html(section: Section, heading: str, notice: str) -> str:
    esc, blocks, n = html.escape, [], 0
    for topic, items in grouped(section):
        blocks.append(f"<h2>{esc(topic_title(topic, items, section))}</h2>")
        if topic == SCENERY and section.photos:
            blocks.append(gallery(section.photos))
        for item in items:
            n += 1
            bold, body = description(item)
            detail = f'<p class="d">{f"<b>{esc(bold)}</b><br>" if bold else ""}{esc(body)}</p>' if body else ""
            preview = picture(item, "b", 420) if topic == SCENERY else picture(item, "t", 150)
            blocks.append(f'<div class="i">{preview}{n}. <a href="{esc(item.url)}">{esc(item.title)}</a>'
                          f'<p class="m">[{esc(topic)}] {esc(meta_line(item))}</p>{detail}</div>')
    notes = "".join(f'<p class="m">{esc(t)}</p>' for t in (section.note, notice) if t)
    return ('<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1"><style>{STYLE}</style></head>'
            f'<body><div class="w"><h1>{esc(heading)}</h1>{notes}{"".join(blocks)}'
            f'<p class="m" style="margin-top:28px">{esc(FOOTER)}</p></div></body></html>')


def build_messages(sections: list[Section], sender: str, recipient: str, notice: str = "") -> list[EmailMessage]:
    """플랫폼마다 한 통씩 만든다. Gmail은 본문이 약 102KB를 넘으면 뒷부분을 접기 때문이다."""
    now = datetime.now(KST)
    day = f"{now:%Y-%m-%d} ({'월화수목금토일'[now.weekday()]})"
    messages = []
    for n, section in enumerate(sections, 1):
        heading = f"{section.platform} 소식 {len(section.items)}건 · {day}"
        msg = EmailMessage()
        msg["Subject"] = f"[데일리 브리핑 {n}/{len(sections)}] {heading}"
        msg["From"], msg["To"] = sender, recipient
        msg.set_content(render_text(section, heading, notice))
        msg.add_alternative(render_html(section, heading, notice), subtype="html")
        messages.append(msg)
    return messages


# ── 발송 ────────────────────────────────────────────────────────────────
def send(messages: list[EmailMessage], sender: str, password: str) -> int:
    """보낸 통수를 돌려준다. 중간에 끊기면 다시 접속해 남은 메일부터 이어서 보낸다."""
    sent, failures = 0, 0
    while sent < len(messages):
        try:
            with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as smtp:
                smtp.login(sender, password)
                while sent < len(messages):
                    smtp.send_message(messages[sent])
                    sent += 1
        except smtplib.SMTPAuthenticationError:
            log.error("Gmail 로그인 실패: GMAIL_ADDRESS와 16자리 앱 비밀번호(GMAIL_APP_PASSWORD)를 확인하세요.")
            break  # 비밀번호가 틀리면 다시 해도 소용없다
        except (smtplib.SMTPException, OSError) as exc:
            failures += 1
            log.warning("발송 실패 %d번째 (%s), %d통 보냄", failures, type(exc).__name__, sent)
            if failures == 3:
                break
            time.sleep(5 * failures)
    return sent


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
    key = os.getenv("GEMINI_API_KEY", "").strip()
    looked = check_scenery(sections, key)
    for section in sections:
        log.info("%s: %s, 그림이 있는 글 %d건, %s", section.platform, section.note, sum(bool(i.image) for i in section.items),
                 topic_title(SCENERY, [i for i in section.items if i.topic == SCENERY], section))
    notice = " ".join(filter(None, (explain([i for s in sections for i in s.items], key), looked)))
    explain([p for s in sections for p in s.photos], key, PHOTO_TIME)  # 실패하면 사진의 영어 제목을 그대로 쓴다
    if args.dry_run:
        out = ROOT / "out"
        out.mkdir(exist_ok=True)
        for n, msg in enumerate(build_messages(sections, "sender@example.com", "recipient@example.com", notice), 1):
            (out / f"preview{n}.txt").write_text(msg.get_body(("plain",)).get_content(), "utf-8")
            (out / f"preview{n}.html").write_text(msg.get_body(("html",)).get_content(), "utf-8")
        for i in (i for s in sections for i in (*s.photos, *s.items) if i.topic == SCENERY and i.image):
            log.info("풍경 | %s | %s | %s | %s", i.kind, "봄" if i.checked else "못 봄", i.headline or i.title, i.image)
        log.info("미리보기를 %s 폴더에 저장했습니다. 메일은 보내지 않았습니다.", out)
        return 0

    messages = build_messages(sections, env["GMAIL_ADDRESS"], env["RECIPIENT_EMAIL"], notice)
    sent = send(messages, env["GMAIL_ADDRESS"], env["GMAIL_APP_PASSWORD"].replace(" ", ""))
    save_seen(seen, sections[:sent])
    log.info("메일 %d통 중 %d통을 보냈습니다.", len(messages), sent)
    return 0 if sent == len(messages) else 1


if __name__ == "__main__":
    sys.exit(main())
