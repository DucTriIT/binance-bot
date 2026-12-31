"""Bot báo biến động giá Binance và phân tích chu kỳ. Chỉ đọc giá, không đặt lệnh.

  python bot.py setup     kết nối Telegram để nhận tin trên điện thoại
  python bot.py signal    KẾT LUẬN mua/bán/chờ cho hiện tại, kèm xác suất
  python bot.py posts     bài đăng gần đây của người ảnh hưởng và phản ứng giá
  python bot.py analyze   phân tích một lần
  python bot.py compare   so sánh 9 thuật toán trên nến ngày
  python bot.py watch     tự động theo dõi, có tín hiệu mới là báo ngay
"""
import json
import os
import sys
import time
from collections import deque
from pathlib import Path

import requests

from cycles import analyze
from signals import signal
from social import Social, adjust, reaction
from strategies import compare

HERE = Path(__file__).parent
# Máy chủ dữ liệu công khai của Binance, không cần API key.
HOSTS = ["https://data-api.binance.vision", "https://api.binance.com"]
UNIT_HOURS = {"m": 1 / 60, "h": 1, "d": 24, "w": 168}


def get(path, **params):
    error = None
    for host in HOSTS:
        try:
            res = requests.get(host + path, params=params, timeout=10)
            res.raise_for_status()
            return res.json()
        except requests.RequestException as e:
            error = e
    raise error


def raw_candles(symbol, interval, count):
    """Các nến đã đóng theo định dạng gốc của Binance, cũ trước mới sau."""
    rows, end = [], None
    while len(rows) < count + 1:
        params = {"symbol": symbol, "interval": interval, "limit": 1000}
        if end is not None:
            params["endTime"] = end
        page = get("/api/v3/klines", **params)
        rows = page + rows
        if len(page) < 1000:
            break
        end = page[0][0] - 1
    now = time.time() * 1000
    return [k for k in rows if k[6] < now][-count:]


def closed_candles(symbol, interval, count):
    """[(thời điểm đóng ms, giá đóng)]"""
    return [(k[6], float(k[4])) for k in raw_candles(symbol, interval, count)]


def trade_button(symbol):
    """Nút Telegram mở trang giao dịch spot của coin trên Binance."""
    quote = next((q for q in ("FDUSD", "USDT", "USDC") if symbol.endswith(q)), None)
    if quote is None:
        return {}
    pair = f"{symbol[:-len(quote)]}_{quote}"
    url = f"https://www.binance.com/en/trade/{pair}?type=spot"
    return {"reply_markup": {"inline_keyboard": [[{"text": f"Mở {pair} trên Binance", "url": url}]]}}


def notify(text, symbol=None):
    print(f"[{time.strftime('%d/%m %H:%M:%S')}] {text}\n", flush=True)
    token, chat = os.getenv("TELEGRAM_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if token and chat:
        try:
            res = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                                json={"chat_id": chat, "text": text[:4000],
                                      "disable_web_page_preview": True,
                                      **(trade_button(symbol) if symbol else {})}, timeout=10)
            if not res.ok:
                print(f"Telegram từ chối tin nhắn (mã {res.status_code})")
        except requests.RequestException as e:
            # Không in nội dung lỗi vì URL chứa token.
            print(f"Không gửi được Telegram: {type(e).__name__}")


def money(v):
    return f"{v:,.2f}" if v >= 100 else f"{v:.6g}"


def report(symbol, a, interval, horizon, touch):
    unit = UNIT_HOURS[interval[-1]] * int(interval[:-1])
    way = "TĂNG" if a["signal_up"] else "GIẢM"
    verdict = (f"Có dấu hiệu thống kê, chu kỳ đang nghiêng về {way}. Vẫn có thể sai."
               if a["edge"] else
               "CHƯA đủ bằng chứng là chu kỳ dự báo được giá. Coi như ngẫu nhiên.")
    return "\n".join([
        f"{symbol}  {money(a['price'])}  (dự báo {horizon * unit:g} giờ tới)",
        f"Chu kỳ mạnh nhất: {a['period'] * unit:.1f} giờ, p = {a['p_cycle']:.3f}",
        f"Kiểm tra quá khứ: đúng {a['hits']}/{a['tests']}"
        f" ({a['hits'] / a['tests']:.0%}), p = {a['p_hit']:.3f}",
        f"Chu kỳ đang báo {way}. P(giá tăng) = {a['p_up']:.0%}"
        f" (95%: {a['p_up_lo']:.0%}-{a['p_up_hi']:.0%}, {a['n_same']} mẫu;"
        f" mức nền {a['base_up']:.0%})",
        f"Vùng giá 90%: {money(a['range'][0])} - {money(a['range'][2])}",
        f"P(chạm +{touch:g}%) = {a['touch_up']:.0%},"
        f" P(chạm -{touch:g}%) = {a['touch_down']:.0%}",
        f"=> {verdict}",
    ])


def run_analysis(cfg):
    c = cfg["analysis"]
    for s in cfg["symbols"]:
        try:
            closes = [p for _, p in closed_candles(s, c["interval"], c["candles"])]
            a = analyze(closes, c["horizon"], c["train"], c["touch_pct"])
            notify(report(s, a, c["interval"], c["horizon"], c["touch_pct"]))
        except (requests.RequestException, ValueError) as e:
            print(f"{s}: không phân tích được: {e}")


def run_compare(cfg):
    c = {"days": 5000, "cost_percent": 0.15, **cfg.get("compare", {})}
    passed, tested = {}, 0
    for s in cfg["symbols"]:
        try:
            k = raw_candles(s, "1d", c["days"])
            ohlc = [[float(row[i]) for row in k] for i in (1, 2, 3, 4)]
            res = compare(*ohlc, cost=c["cost_percent"] / 100)
        except (requests.RequestException, ValueError) as e:
            print(f"{s}: không so sánh được: {e}")
            continue
        tested += 1
        print(f"\n{s}: {res['days']} ngày, đã trừ {c['cost_percent']:g}% mỗi lần mua hoặc bán")
        print(f"{'Thuật toán':<20}{'Lãi/năm':>9}{'Sụt max':>9}{'Lệnh':>6}{'Giữ':>6}{'p':>7}  Hiện tại")
        h = res["hold"]
        print(f"{'Mua rồi giữ':<20}{h['cagr']:>9.0%}{h['maxdd']:>9.0%}{1:>6}{1:>6.0%}{'-':>7}")
        for r in sorted(res["rows"], key=lambda r: r["p"]):
            passed[r["name"]] = passed.get(r["name"], 0) + r["pass"]
            print(f"{r['name']:<20}{r['cagr']:>9.0%}{r['maxdd']:>9.0%}{r['trades']:>6}"
                  f"{r['held']:>6.0%}{r['p']:>7.3f}  {'giữ coin' if r['now'] else 'đứng ngoài'}"
                  f"{'  << ĐẠT' if r['pass'] else ''}")
    if tested:
        good = [f"{n} ({v}/{tested} cặp)" for n, v in passed.items() if v]
        print("\n=> Đạt kiểm định: " + (", ".join(good) if good else
              "không có thuật toán nào. Chưa cái nào chứng tỏ được là hơn may mắn."))


def post_reaction(symbol, post):
    """Phản ứng giá trong 60 phút sau bài đăng, hoặc None nếu chưa đủ dữ liệu."""
    start = int((post["ts"] - 12 * 3600) * 1000)
    k = get("/api/v3/klines", symbol=symbol, interval="1m", startTime=start, limit=1000)
    now = time.time()
    return reaction([(r[6] / 1000, float(r[4])) for r in k if r[6] / 1000 < now], post["ts"])


def short(text, n=160):
    return text if len(text) <= n else text[:n].rstrip() + "..."


def describe(post, r):
    when = time.strftime("%H:%M %d/%m", time.localtime(post["ts"]))
    if r is None:
        moved = "chưa đủ dữ liệu giá"
    else:
        moved = (f"giá {r['change']:+.2%} sau {r['minutes']} phút,"
                 f" {'BẤT THƯỜNG' if abs(r['z']) >= 3 else 'trong mức dao động thường'}"
                 f" (z {r['z']:+.1f})")
    return f"  {when} {post['author']}: {moved}\n    \"{short(post['text'])}\"\n    {post['url']}"


def too_late(a, live):
    """Lý do không vào lệnh nếu giá hiện tại đã rời xa giá tính tín hiệu, hoặc None."""
    if a["action"] != "MUA":
        return None
    plan, gap = a["plan"], live / a["price"] - 1
    if live <= plan["stop"]:
        return "giá hiện tại đã thủng mức cắt lỗ"
    if abs(gap) > plan["risk"] / 4:
        return f"giá đã đi {gap:+.1%} so với lúc có tín hiệu, tỷ lệ lời/lỗ không còn đúng"
    return None


def influence(social, symbol):
    """[(bài, phản ứng)] trong 24 giờ qua, mạnh nhất trước, tối đa 10 bài mới nhất."""
    posts = sorted(social.recent(symbol), key=lambda p: -p["ts"])[:10]
    events = [(p, post_reaction(symbol, p)) for p in posts]
    return sorted(events, key=lambda e: -abs(e[1]["z"]) if e[1] else 0)


def run_posts(cfg, social=None):
    social = social or Social(cfg.get("social", {}), cfg["symbols"])
    social.poll()
    groups, shown = {}, 0
    for p in sorted(social.posts.values(), key=lambda p: -p["ts"])[:200]:
        try:
            r = post_reaction(p["symbols"][0], p)
        except requests.RequestException as e:
            print(f"Không lấy được giá: {type(e).__name__}")
            break
        if shown < 15:
            print(f"[{p['symbols'][0]}]\n{describe(p, r)}")
            shown += 1
        if r and r["minutes"] >= 60:
            groups.setdefault(p["author"], []).append(r)
    if not social.posts:
        print("Chưa có bài nào liên quan trong 7 ngày qua.")
    if groups:
        print("\nThống kê 60 phút sau bài đăng (cần khoảng 30 bài trở lên mới đáng tin):")
    for who, rs in sorted(groups.items(), key=lambda g: -len(g[1])):
        up = sum(r["change"] > 0 for r in rs)
        big = sum(abs(r["z"]) >= 3 for r in rs)
        size = sum(abs(r["change"]) for r in rs) / len(rs)
        print(f"  {who}: {len(rs)} bài, giá tăng sau {up}, đổi trung bình {size:.2%}, bất thường {big}")


def signal_report(symbol, a, closed_at, c, events, live):
    m, plan, action = a["main"], a["plan"], a["action"]
    if action == "CHỜ":
        head, trust = "CHỜ, không vào lệnh", a["why"]
    elif m["proven"]:
        head, trust = action, "khá, cách đoán này từng hơn mức nền"
    else:
        head, trust = "NGHIÊNG " + action, "THẤP, chưa chứng minh được là hơn may mắn"
    lines = [
        f"===== {symbol} SPOT  {money(live)} =====",
        f"KẾT LUẬN: {head}",
        f"Tầm nhìn: {m['days']} ngày tới, tính từ nến ngày đóng lúc {closed_at}",
        f"Xác suất: TĂNG {m['p']:.0%} / GIẢM {1 - m['p']:.0%}"
        f" (sai số: tăng {m['lo']:.0%}-{m['hi']:.0%})",
        f"{'Lý do' if action == 'CHỜ' else 'Độ tin cậy'}: {trust}",
    ]
    if action == "MUA":
        capital, risk_pct = c["capital_usdt"], c["risk_percent"]
        size = min(capital * risk_pct / 100 / plan["risk"], capital * c["max_position_percent"] / 100)
        loss = size * (plan["risk"] + 2 * c["cost_percent"] / 100)
        lines += [
            "KẾ HOẠCH LỆNH (spot, không đòn bẩy):",
            f"  Giá vào:   {money(a['price'])} (hiện tại {money(live)})",
            f"  CẮT LỖ:    {money(plan['stop'])} (-{plan['risk']:.1%})",
            f"  CHỐT LỜI:  {money(plan['target'])} (+{plan['risk'] * plan['reward']:.1%})",
            f"  Hết hạn:   sau {m['days']} ngày chưa chạm mức nào thì đóng lệnh",
            f"  Mua tối đa {size:,.0f} USDT trên vốn {capital:,.0f} USDT,"
            f" lỗ khoảng {loss:,.1f} USDT nếu chạm cắt lỗ",
        ]
    elif action == "BÁN":
        lines += [
            "KẾ HOẠCH (bán coin đang giữ hoặc đứng ngoài, không bán khống):",
            f"  Giá bán:            {money(a['price'])}",
            f"  Vùng xem mua lại:   {money(max(plan['target'], 0))}",
            f"  Nhận định sai nếu:  giá vượt {money(plan['stop'])}",
        ]
    if action != "CHỜ":
        good, bad = (("chạm chốt lời trước", "chạm cắt lỗ trước") if action == "MUA" else
                     ("xuống vùng mua lại trước", "vượt mức sai trước"))
        lines.append(f"  Quá khứ tương tự: {good} {plan['p_target']:.0%}, {bad} {plan['p_stop']:.0%},"
                     f" chưa chạm {1 - plan['p_target'] - plan['p_stop']:.0%}")
        if action == "MUA":
            lines.append(f"  Kỳ vọng sau phí: {plan['ev']:+.2f}R (1R = số tiền mất khi cắt lỗ)")
    if events:
        lines.append("Người ảnh hưởng, 24 giờ qua:")
        lines += [describe(p, r) for p, r in events[:3]]
    lines.append("Các tầm nhìn:")
    for r in a["rows"]:
        lines.append(f"  {r['days']:>2} ngày: {r['action']:<4} tăng {r['p']:.0%}"
                     f" (mức nền {r['base']:.0%}, khoảng {r['n']:.0f} mẫu độc lập)")
    lines.append(f"Phiếu kỹ thuật, tổng {a['score']:+d}:")
    names = {1: "tăng", -1: "giảm", 0: "trung lập"}
    lines += [f"  {names[v]:<10} {k}" for k, v in a["votes"].items()]
    return "\n".join(lines)


def evaluate(symbol, cfg, social):
    """(kết luận ngắn, báo cáo đầy đủ) cho một coin tại thời điểm hiện tại."""
    c = {"horizons": [1, 7, 30], "main_days": 7, "capital_usdt": 1000, "risk_percent": 1,
         "max_position_percent": 25, "reward_ratio": 1.5, "cost_percent": 0.15,
         **cfg.get("signal", {})}
    k = raw_candles(symbol, "1d", 5000)
    a = signal(*[[float(row[i]) for row in k] for i in (2, 3, 4)],
               horizons=c["horizons"], main=c["main_days"],
               reward=c["reward_ratio"], cost=c["cost_percent"] / 100)
    events = influence(social, symbol)
    live = float(get("/api/v3/ticker/price", symbol=symbol)["price"])
    action, why = adjust(a["action"], events, time.time())
    late = too_late(a, live)
    if late:
        action, why = "CHỜ", late
    if why:
        a.update(action=action, why=f"kỹ thuật báo {a['action']} nhưng {why}")
    closed_at = time.strftime("%H:%M %d/%m/%Y", time.localtime(k[-1][6] / 1000))
    weak = a["action"] != "CHỜ" and not a["main"]["proven"]
    verdict = ("NGHIÊNG " if weak else "") + a["action"]
    return verdict, signal_report(symbol, a, closed_at, c, events, live)


def evaluate_all(cfg, social):
    results = {}
    for s in cfg["symbols"]:
        try:
            results[s] = evaluate(s, cfg, social)
        except (requests.RequestException, ValueError) as e:
            print(f"{s}: không kết luận được: {e}")
    return results


def run_signal(cfg):
    social = Social(cfg.get("social", {}), cfg["symbols"])
    social.poll()
    for s, (_, text) in evaluate_all(cfg, social).items():
        notify(text, s)


class SignalWatch:
    """Chỉ báo khi kết luận đổi. Tránh báo lại cùng một lệnh khi giá dao động sát ngưỡng."""

    def __init__(self, repeat_minutes=60):
        self.repeat = repeat_minutes * 60
        self.current, self.sent = {}, {}

    def changed(self, symbol, verdict, now):
        """Kết luận cũ nếu cần báo (chuỗi rỗng ở lần đầu), None nếu không cần."""
        old = self.current.get(symbol)
        if verdict == old:
            return None
        if verdict != "CHỜ" and now - self.sent.get((symbol, verdict), float("-inf")) < self.repeat:
            return None  # giữ nguyên trạng thái cũ, sẽ xét lại ở lần kiểm tra sau
        self.current[symbol] = verdict
        self.sent[symbol, verdict] = now
        return old or ""


class PriceWatch:
    """Báo khi giá đổi quá ngưỡng so với đầu cửa sổ thời gian."""

    def __init__(self, rules, cooldown_min):
        self.rules = rules
        self.cooldown = cooldown_min * 60
        self.keep = max(r["minutes"] for r in rules) * 60
        self.history, self.last = {}, {}

    def add(self, symbol, ts, price):
        h = self.history.setdefault(symbol, deque())
        h.append((ts, price))
        # Giữ một điểm cũ hơn cửa sổ dài nhất để làm mốc so sánh.
        while len(h) > 1 and h[1][0] <= ts - self.keep:
            h.popleft()

    def check(self, symbol):
        h = self.history[symbol]
        now, price = h[-1]
        alerts = []
        for rule in self.rules:
            start = now - rule["minutes"] * 60
            ref = next(((t, p) for t, p in reversed(h) if t <= start), None)
            if ref is None or start - ref[0] > 180:  # thiếu dữ liệu, ví dụ vừa mất mạng
                continue
            change = (price / ref[1] - 1) * 100
            key = (symbol, rule["minutes"], change > 0)
            if (abs(change) >= rule["percent"]
                    and now - self.last.get(key, float("-inf")) >= self.cooldown):
                self.last[key] = now
                alerts.append(f"{symbol} {'TĂNG' if change > 0 else 'GIẢM'} {change:+.2f}%"
                              f" trong {rule['minutes']} phút: "
                              f"{money(ref[1])} -> {money(price)}")
        return alerts


def watch(cfg):
    w = PriceWatch(cfg["alerts"], cfg["cooldown_minutes"])
    symbols = cfg["symbols"]
    for s in symbols:
        for ts, price in closed_candles(s, "1m", w.keep // 60 + 2):
            w.add(s, ts / 1000, price)
    notify("Bắt đầu theo dõi " + ", ".join(symbols))
    signals, inbox = SignalWatch(), Inbox()
    check_every = cfg.get("signal", {}).get("check_minutes", 5) * 60
    summary_every = cfg.get("signal", {}).get("summary_hours", 12) * 3600
    next_check, next_summary = 0, time.time() + summary_every
    query = json.dumps(symbols, separators=(",", ":"))
    social, waiting = Social(cfg.get("social", {}), symbols), []
    while True:
        try:
            for row in get("/api/v3/ticker/price", symbols=query):
                w.add(row["symbol"], time.time(), float(row["price"]))
                for text in w.check(row["symbol"]):
                    notify(text)
        except requests.RequestException as e:
            print(f"Lỗi mạng, sẽ thử lại: {e}")
        for p in social.poll():
            if time.time() - p["ts"] < 1800:  # bài cũ hơn chỉ lưu lại, không báo
                notify(f"{p['author']} vừa đăng ({', '.join(p['symbols'])}):\n"
                       f"{short(p['text'], 400)}\n{p['url']}")
                waiting.append(p)
        for p in [p for p in waiting if time.time() - p["ts"] >= 960]:
            waiting.remove(p)
            try:
                notify(f"Phản ứng của {p['symbols'][0]}:\n"
                       + describe(p, post_reaction(p["symbols"][0], p)))
            except requests.RequestException as e:
                print(f"Không đo được phản ứng giá: {type(e).__name__}")
        for text in inbox.read():
            if text.lower().split("@")[0] in ("/signal", "signal"):
                for s, (_, answer) in evaluate_all(cfg, social).items():
                    notify(answer, s)
            else:
                notify("Nhắn /signal để xem kết luận ngay bây giờ.")
        if time.time() >= next_check:
            next_check = time.time() + check_every
            for s, (verdict, text) in evaluate_all(cfg, social).items():
                old = signals.changed(s, verdict, time.time())
                if old is not None:
                    head = f"TÍN HIỆU ĐỔI: {old} -> {verdict}\n" if old else ""
                    notify(head + text, s)
        if summary_every and time.time() >= next_summary:
            next_summary = time.time() + summary_every
            notify("Bot vẫn đang chạy. Kết luận hiện tại:\n"
                   + "\n".join(f"  {s}: {v}" for s, v in signals.current.items()))
        time.sleep(cfg["poll_seconds"])


def run_setup(cfg):
    print("1. Trong Telegram, chat với @BotFather, gõ /newbot và làm theo để lấy token.")
    token = input("2. Dán token vào đây rồi Enter: ").strip()
    api = f"https://api.telegram.org/bot{token}/"
    try:
        me = requests.get(api + "getMe", timeout=10).json()
        if not me.get("ok"):
            sys.exit("Token không đúng. Kiểm tra lại rồi chạy lại lệnh setup.")
        print(f"3. Trên điện thoại, mở https://t.me/{me['result']['username']}"
              " bấm Start và gửi một tin bất kỳ. Đang chờ tối đa 3 phút...")
        chat, end = None, time.time() + 180
        while chat is None and time.time() < end:
            res = requests.get(api + "getUpdates", params={"timeout": 20}, timeout=30).json()
            for u in res.get("result", []):
                if u.get("message", {}).get("chat", {}).get("type") == "private":
                    chat = u["message"]["chat"]
            time.sleep(1)
    except requests.RequestException as e:
        # Không in nội dung lỗi vì URL chứa token.
        sys.exit(f"Không kết nối được Telegram: {type(e).__name__}")
    if chat is None:
        sys.exit("Chưa nhận được tin nào. Chạy lại lệnh setup rồi nhắn cho bot.")
    path = HERE / ".env"
    old = path.read_text(encoding="utf-8-sig").splitlines() if path.exists() else []
    keep = [x for x in old if x.partition("=")[0].strip() not in ("TELEGRAM_TOKEN", "TELEGRAM_CHAT_ID")]
    path.write_text("\n".join([*keep, f"TELEGRAM_TOKEN={token}", f"TELEGRAM_CHAT_ID={chat['id']}"])
                    + "\n", encoding="utf-8")
    os.environ.update(TELEGRAM_TOKEN=token, TELEGRAM_CHAT_ID=str(chat["id"]))
    print(f"Đã kết nối với {chat.get('first_name', 'bạn')}. Token chỉ lưu trong file .env trên máy này.")
    notify("Bot giá đã kết nối. Từ giờ tin sẽ gửi về đây.")


class Inbox:
    """Đọc lệnh bạn nhắn cho bot. Chỉ nhận từ đúng chat đã kết nối."""

    def __init__(self):
        self.token, self.chat = os.getenv("TELEGRAM_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
        self.offset = 0

    def read(self):
        if not (self.token and self.chat):
            return []
        try:
            res = requests.get(f"https://api.telegram.org/bot{self.token}/getUpdates",
                               params={"offset": self.offset, "timeout": 0}, timeout=10).json()
        except requests.RequestException as e:
            print(f"Không đọc được tin Telegram: {type(e).__name__}")
            return []
        texts = []
        for u in res.get("result", []):
            self.offset = u["update_id"] + 1
            m = u.get("message", {})
            if (str(m.get("chat", {}).get("id")) == self.chat and m.get("text")
                    and time.time() - m.get("date", 0) < 120):  # bỏ tin cũ khi bot vừa mở lại
                texts.append(m["text"].strip())
        return texts


def load_env():
    path = HERE / ".env"
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            key, sep, value = line.partition("=")
            if sep and not key.strip().startswith("#"):
                os.environ.setdefault(key.strip(), value.strip())


COMMANDS = {"setup": run_setup, "signal": run_signal, "posts": run_posts, "analyze": run_analysis, "compare": run_compare, "watch": watch}


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")  # để Windows in được tiếng Việt
    if len(sys.argv) != 2 or sys.argv[1] not in COMMANDS:
        sys.exit(__doc__)
    load_env()
    cfg = json.loads((HERE / "config.json").read_text(encoding="utf-8-sig"))
    try:
        COMMANDS[sys.argv[1]](cfg)
    except KeyboardInterrupt:
        print("Đã dừng.")
    except requests.RequestException as e:
        sys.exit(f"Không lấy được dữ liệu Binance: {e}")


if __name__ == "__main__":
    main()
