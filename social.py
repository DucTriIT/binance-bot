"""Theo dõi bài đăng của người có ảnh hưởng và đo phản ứng giá sau mỗi bài.

Nội dung bài đăng chỉ dùng để tìm từ khóa và hiển thị, không bao giờ được thực thi.
"""
import html
import json
import math
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from email.utils import parsedate_to_datetime
from pathlib import Path

import numpy as np
import requests

STORE = Path(__file__).parent / "posts.jsonl"
DAY = 86400

COINS = {
    "BTC": r"bitcoin|btc", "ETH": r"ethereum|ether|eth", "BNB": r"bnb|binance coin",
    "SOL": r"solana|\$sol", "XRP": r"xrp|ripple", "DOGE": r"dogecoin|doge",
    "ADA": r"cardano|\$ada", "LINK": r"chainlink|\$link", "NEAR": r"near protocol|\$near",
    "ZEC": r"zcash|zec",
}
# Tin tác động cả thị trường, không nhắc riêng coin nào.
MARKET = (r"crypto\w*|stablecoins?|digital assets?|tariffs?|federal reserve|interest rates?"
          r"|rate cuts?|powell|warsh|genius act|clarity act")


def has(pattern, text):
    return re.search(rf"(?<!\w)(?:{pattern})(?!\w)", text, re.I) is not None


def coins_in(text, bases):
    """Các coin đang theo dõi mà bài viết có thể ảnh hưởng."""
    named = {b for b in COINS if has(COINS[b], text)}
    named |= {b for b in bases if b not in COINS and has(r"\$" + re.escape(b), text)}
    if named:
        return [b for b in bases if b in named]
    return list(bases) if has(MARKET, text) else []


def clean(text):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", text or "")).split())


def download(url):
    res = requests.get(url, timeout=8, headers={"User-Agent": "Mozilla/5.0 price-alert-bot/1.0"})
    res.raise_for_status()
    return res.content


def make_post(feed, uid, ts, headline, text, url):
    """Tạo bài, hoặc None nếu kênh có lọc tên mà bài không nhắc ai."""
    author, people = feed["name"], feed.get("only_if_mentions")
    if people:
        who = next((p for p in people if has(re.escape(p), headline)), None)
        if who is None:
            return None
        author = f"{who} (qua {feed['name']})"
    return {"id": uid, "author": author, "ts": ts, "text": text[:500], "url": url}


def read_rss(feed):
    posts = []
    for item in ET.fromstring(download(feed["url"])).iter("item"):
        title, body = clean(item.findtext("title")), clean(item.findtext("description"))
        link = (item.findtext("link") or "").strip()
        try:
            ts = parsedate_to_datetime(item.findtext("pubDate")).timestamp()
        except (TypeError, ValueError):
            continue
        text = title if feed.get("only_if_mentions") else body or title
        posts.append(make_post(feed, item.findtext("guid") or link, ts, title, text, link))
    return [p for p in posts if p]


def read_telegram(feed):
    """Đọc trang xem trước công khai của kênh Telegram, không cần tài khoản."""
    page = download(f"https://t.me/s/{feed['telegram']}").decode("utf-8", "replace")
    posts = []
    for chunk in page.split('data-post="')[1:]:
        uid = chunk.split('"', 1)[0]
        body = re.search(r'js-message_text"[^>]*>(.*?)</div>', chunk, re.S)
        times = re.findall(r'<time[^>]*datetime="([^"]+)"', chunk)
        if body and times:
            text = clean(body.group(1))
            posts.append(make_post(feed, "tg:" + uid, datetime.fromisoformat(times[-1]).timestamp(),
                                   text, text, "https://t.me/" + uid))
    return [p for p in posts if p]


class Social:
    def __init__(self, cfg, symbols):
        self.feeds = cfg.get("feeds", [])
        self.every = {"telegram": cfg.get("telegram_every_seconds", 15),
                      "rss": cfg.get("rss_every_seconds", 60)}
        self.bases = {re.sub(r"(USDT|USDC|FDUSD)$", "", s): s for s in symbols}
        self.posts, self.next = {}, {"telegram": 0, "rss": 0}
        if STORE.exists():
            for line in STORE.read_text(encoding="utf-8").splitlines():
                try:
                    p = json.loads(line)
                    self.posts[p["id"]] = p
                except (ValueError, KeyError):
                    continue

    def poll(self):
        """Lấy bài mới liên quan đến các coin đang theo dõi."""
        now, found = time.time(), []
        due = {kind for kind, at in self.next.items() if now >= at}
        for kind in due:
            self.next[kind] = now + self.every[kind]
        for feed in self.feeds:
            kind = "telegram" if "telegram" in feed else "rss"
            if kind not in due:
                continue
            try:
                found += (read_telegram if kind == "telegram" else read_rss)(feed)
            except requests.HTTPError as e:
                print(f"Nguồn {feed['name']} trả lỗi {e.response.status_code}")
            except (requests.RequestException, ET.ParseError, ValueError) as e:
                print(f"Không đọc được nguồn {feed['name']}: {type(e).__name__}")
        fresh = []
        for p in sorted(found, key=lambda p: p["ts"]):
            coins = coins_in(p["text"], list(self.bases))
            if p["id"] in self.posts or not coins or not now - 7 * DAY < p["ts"] <= now:
                continue
            p["symbols"] = [self.bases[c] for c in coins]
            self.posts[p["id"]] = p
            fresh.append(p)
        if fresh:
            with STORE.open("a", encoding="utf-8") as f:
                f.writelines(json.dumps(p, ensure_ascii=False) + "\n" for p in fresh)
        return fresh

    def recent(self, symbol, hours=24):
        cut = time.time() - hours * 3600
        return [p for p in self.posts.values() if p["ts"] >= cut and symbol in p["symbols"]]


def reaction(minute_closes, ts, minutes=60):
    """Giá đổi bao nhiêu trong tối đa `minutes` phút sau bài đăng.

    minute_closes: [(giây lúc đóng nến, giá)] nến 1 phút, có ít nhất 6 giờ trước bài đăng.
    z là mức đổi chia cho dao động thông thường của coin trong cùng khoảng thời gian.
    """
    before = [c for t, c in minute_closes if t <= ts]
    after = [c for t, c in minute_closes if ts < t <= ts + minutes * 60 + 59]
    if len(before) < 360 or len(after) < 5:
        return None
    sd = float(np.diff(np.log(before)).std())
    move = math.log(after[-1] / before[-1])
    return {"minutes": len(after), "change": math.exp(move) - 1,
            "z": move / max(sd * math.sqrt(len(after)), 1e-9)}


def adjust(action, events, now):
    """events: [(post, reaction)]. Trả về (kết luận mới, lý do hoặc None).

    Bài đăng chỉ có thể CHẶN một lệnh, không bao giờ tự tạo lệnh hay tăng xác suất.
    """
    if action == "CHỜ":
        return action, None
    for post, r in events:
        if r is None:
            if now - post["ts"] < 900:
                return "CHỜ", f"{post['author']} vừa đăng bài, chưa rõ giá phản ứng thế nào"
            continue
        if abs(r["z"]) < 3:
            continue
        if (r["z"] > 0) != (action == "MUA"):
            return "CHỜ", f"giá phản ứng mạnh ngược hướng sau bài của {post['author']}"
        if now - post["ts"] < 3600:
            return "CHỜ", (f"giá đang giật mạnh sau bài của {post['author']},"
                           " đợi đủ 60 phút để không đuổi giá")
    return action, None
