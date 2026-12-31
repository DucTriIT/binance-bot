"""Bot tín hiệu Binance: spot dài hạn, futures ngắn hạn. Chỉ đặt lệnh trên tài khoản DEMO.

  python bot.py setup     kết nối Telegram để nhận tin trên điện thoại
  python bot.py demo      nhập API key tài khoản Demo (tiền ảo) để bật nút đặt lệnh
  python bot.py signal    KẾT LUẬN mua/bán/chờ cho hiện tại, kèm xác suất
  python bot.py posts     bài đăng gần đây của người ảnh hưởng và phản ứng giá
  python bot.py ai        kiểm tra Claude Code dùng để chấm bài đăng (đang thử)
  python bot.py review    báo cáo đánh giá 30 ngày và xuất file số liệu
  python bot.py analyze   phân tích một lần
  python bot.py compare   so sánh 9 thuật toán trên nến ngày
  python bot.py watch     tự động theo dõi, có tín hiệu mới là báo ngay
"""
import json
import os
import subprocess
import sys
import tempfile
import time
from collections import deque
from getpass import getpass
from pathlib import Path

import requests

import ai
from cycles import analyze
from journal import Journal
from market import FuturesData, candle_features
from signals import signal
from social import Social, adjust, reaction
from strategies import compare
from trader import Desk, Futures, Spot, TradeError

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


SPOT = {"horizons": [7, 30], "main_days": 30, "capital_usdt": 1000, "risk_percent": 1,
        "max_position_percent": 25, "reward_ratio": 2, "cost_percent": 0.15,
        "max_month_loss_percent": 6}
FUTURES = {"interval": "4h", "candles": 9000, "horizons": [1, 6, 18], "main_bars": 6,
           "risk_percent": 1, "max_leverage": 3, "max_margin_percent": 25, "max_open": 3,
           "reward_ratio": 1.5, "cost_percent": 0.1, "max_month_loss_percent": 6}


def trade_link(symbol, mode):
    """Nút mở trang giao dịch thật của coin trên Binance."""
    quote = next((q for q in ("FDUSD", "USDT", "USDC") if symbol.endswith(q)), None)
    if quote is None:
        return []
    if mode == "FUTURES":
        url = f"https://www.binance.com/en/futures/{symbol}"
    else:
        url = f"https://www.binance.com/en/trade/{symbol[:-len(quote)]}_{quote}?type=spot"
    return [{"text": f"Mở {symbol} {mode} trên Binance", "url": url}]


JOURNAL = None  # được mở trong main()
OUTBOX = deque(maxlen=100)  # tin chưa gửi được, sẽ gửi lại theo đúng thứ tự


def notify(text, keyboard=()):
    """keyboard: danh sách các hàng nút theo định dạng của Telegram."""
    if JOURNAL:
        JOURNAL.event("tin nhắn", text)
    print(f"[{time.strftime('%d/%m %H:%M:%S')}] {text}\n", flush=True)
    token, chat = os.getenv("TELEGRAM_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if token and chat:
        body = {"chat_id": chat, "text": text[:4000], "disable_web_page_preview": True}
        if keyboard:
            body["reply_markup"] = {"inline_keyboard": [row for row in keyboard if row]}
        OUTBOX.append((time.time(), body))
        flush_outbox()


def flush_outbox():
    """Gửi các tin đang chờ. Mất mạng thì giữ lại để thử lần sau."""
    while OUTBOX:
        created, body = OUTBOX[0]
        late = time.time() - created
        if late > 60 and not body["text"].startswith("(Gửi trễ"):
            body["text"] = f"(Gửi trễ {late / 60:.0f} phút)\n{body['text']}"[:4096]
        try:
            res = requests.post(f"https://api.telegram.org/bot{os.getenv('TELEGRAM_TOKEN')}/sendMessage",
                                json=body, timeout=10)
        except requests.RequestException as e:
            # Không in nội dung lỗi vì URL chứa token.
            print(f"Chưa gửi được Telegram ({type(e).__name__}), còn {len(OUTBOX)} tin, sẽ thử lại")
            return
        if res.status_code == 429 or res.status_code >= 500:
            print(f"Telegram đang bận (mã {res.status_code}), sẽ thử lại")
            return
        if not res.ok:
            print(f"Telegram từ chối tin nhắn (mã {res.status_code})")
        OUTBOX.popleft()


def notify_long(text):
    """Chia tin dài thành nhiều tin, vì Telegram giới hạn khoảng 4.000 ký tự."""
    part = ""
    for line in text.split("\n"):
        if len(part) + len(line) > 3500:
            notify(part)
            part = ""
        part += line + "\n"
    notify(part)


def say(text, buttons):
    notify(text, [[{"text": label, "callback_data": data} for label, data in buttons]])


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
            if os.getenv("BOT_BRIEF"):
                hours = a["period"] * UNIT_HOURS[c["interval"][-1]] * int(c["interval"][:-1])
                print(f"{s}: chu kỳ {hours:.0f} giờ (p {a['p_cycle']:.2f}), từng đoán đúng"
                      f" {a['hits'] / a['tests']:.0%} -> "
                      + (f"nghiêng {'TĂNG' if a['signal_up'] else 'GIẢM'}" if a["edge"] else "ngẫu nhiên"))
                continue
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
        h = res["hold"]
        if os.getenv("BOT_BRIEF"):
            top = min(res["rows"], key=lambda r: r["p"])
            for r in res["rows"]:
                passed[r["name"]] = passed.get(r["name"], 0) + r["pass"]
            print(f"\n{s}, lãi/năm và mức sụt lớn nhất sau phí:\n"
                  f"  Mua rồi giữ: {h['cagr']:+.0%}, sụt {h['maxdd']:.0%}\n"
                  f"  Tốt nhất là {top['name']}: {top['cagr']:+.0%}, sụt {top['maxdd']:.0%},"
                  f" p {top['p']:.2f} {'ĐẠT' if top['pass'] else 'chưa đạt'}")
            continue
        print(f"\n{s}: {res['days']} ngày, đã trừ {c['cost_percent']:g}% mỗi lần mua hoặc bán")
        print(f"{'Thuật toán':<20}{'Lãi/năm':>9}{'Sụt max':>9}{'Lệnh':>6}{'Giữ':>6}{'p':>7}  Hiện tại")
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


def too_late(a, live, short):
    """Lý do không vào lệnh nếu giá hiện tại đã rời xa giá tính tín hiệu, hoặc None."""
    if a["action"] == "CHỜ" or (a["action"] == "BÁN" and not short):
        return None
    plan, gap = a["plan"], live / a["price"] - 1
    side = 1 if a["action"] == "MUA" else -1
    if (live - plan["stop"]) * side <= 0:
        return "giá hiện tại đã vượt mức cắt lỗ"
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
    judge = ai.Judge(cfg.get("ai", {}))
    groups, shown = {}, 0
    for p in sorted(social.posts.values(), key=lambda p: -p["ts"])[:200]:
        try:
            r = post_reaction(p["symbols"][0], p)
        except requests.RequestException as e:
            print(f"Không lấy được giá: {type(e).__name__}")
            break
        if shown < 15:
            print(f"[{p['symbols'][0]}]\n{describe(p, r)}\n    AI (đang thử): {judge.name(p)}")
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
        f"===== {symbol} SPOT (dài hạn)  {money(live)} =====",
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


def futures_report(symbol, a, closed_at, hours, events, live):
    m, plan = a["main"], a["plan"]
    names = {"MUA": "LONG (đánh lên)", "BÁN": "SHORT (đánh xuống)", "CHỜ": "CHỜ, không vào lệnh"}
    waiting = a["action"] == "CHỜ"
    if waiting:
        trust = f"Lý do: {a['why']}"
    elif m["proven"]:
        trust = "Độ tin cậy: khá, cách đoán này từng hơn mức nền"
    else:
        trust = "Độ tin cậy: THẤP, chưa chứng minh được là hơn may mắn"
    lines = [f"===== {symbol} FUTURES (ngắn hạn)  {money(live)} =====",
             f"KẾT LUẬN: {'' if waiting or m['proven'] else 'NGHIÊNG '}{names[a['action']]}",
             f"Tầm nhìn: {m['days'] * hours:g} giờ tới, tính từ nến đóng lúc {closed_at}",
             f"Xác suất: TĂNG {m['p']:.0%} / GIẢM {1 - m['p']:.0%}"
             f" (sai số: tăng {m['lo']:.0%}-{m['hi']:.0%})", trust]
    if not waiting:
        up = 1 if a["action"] == "MUA" else -1
        lines += [f"  Giá vào:   {money(a['price'])} (hiện tại {money(live)})",
                  f"  CẮT LỖ:    {money(plan['stop'])} ({-up * plan['risk']:+.1%})",
                  f"  CHỐT LỜI:  {money(plan['target'])} ({up * plan['risk'] * plan['reward']:+.1%})",
                  f"  Hết hạn:   sau {m['days'] * hours:g} giờ chưa chạm mức nào thì đóng lệnh",
                  f"  Quá khứ tương tự: chốt lời trước {plan['p_target']:.0%},"
                  f" cắt lỗ trước {plan['p_stop']:.0%}. Kỳ vọng sau phí {plan['ev']:+.2f}R",
                  "  Khối lượng và đòn bẩy được tính theo số dư khi bạn bấm nút."]
    lines.append(f"Phiếu kỹ thuật: tổng {a['score']:+d} trên {len(a['votes'])} quy tắc")
    if events:
        lines.append("Người ảnh hưởng, 24 giờ qua:")
        lines += [describe(p, r) for p, r in events[:2]]
    return "\n".join(lines)


class Analyst:
    """Tính kết luận, chỉ tải và tính lại phần nến khi có nến mới đóng."""

    def __init__(self, cfg, social, desk=None):
        self.cfg, self.social, self.desk, self.cache = cfg, social, desk, {}
        self.market = FuturesData()
        self.judge = ai.Judge(cfg.get("ai", {}))
        self.spot = {**SPOT, **cfg.get("signal", {})}
        self.futures = {**FUTURES, **cfg.get("futures", {})}

    def base(self, symbol, mode):
        kept = self.cache.get((symbol, mode))
        if kept and time.time() < kept[2]:
            return kept
        if mode == "SPOT":
            c, interval, count, main = self.spot, "1d", 5000, self.spot["main_days"]
        else:
            c = self.futures
            interval, count, main = c["interval"], c["candles"], c["main_bars"]
        k = raw_candles(symbol, interval, count)
        a = signal(*[[float(row[i]) for row in k] for i in (2, 3, 4)], horizons=c["horizons"],
                   main=main, reward=c["reward_ratio"], cost=c["cost_percent"] / 100,
                   short=mode == "FUTURES")
        a["candle"] = candle_features(k)
        closed = k[-1][6] / 1000
        hours = UNIT_HOURS[interval[-1]] * int(interval[:-1])
        kept = (a, closed, closed + hours * 3600 + 5, hours)
        self.cache[symbol, mode] = kept
        return kept

    def record_features(self, number, symbol, mode, a):
        """Ghi các yếu tố đang thử cho tín hiệu mới. Hỏng thì bỏ qua, không cản tín hiệu."""
        if number is None or JOURNAL.has_features(number):
            return
        values = {k: a["candle"][k] for k in ("adx", "volume_ratio", "taker_buy")}
        values.update(self.market.read(symbol))
        values["ai_mood"] = self.judge.mood(self.social.recent(symbol))
        try:
            btc = self.base("BTCUSDT", mode)[0]
            values.update(btc_change=btc["candle"]["change"], btc_score=btc["score"])
            if mode == "FUTURES":
                values["daily_score"] = self.base(symbol, "SPOT")[0]["score"]
        except (requests.RequestException, ValueError):
            pass
        JOURNAL.features(number, values)

    def evaluate(self, symbol, mode, events):
        a, closed, _, hours = self.base(symbol, mode)
        a, short = dict(a), mode == "FUTURES"
        live = float(get("/api/v3/ticker/price", symbol=symbol)["price"])
        action, why = adjust(a["action"], events, time.time())
        late = too_late(a, live, short)
        if late:
            action, why = "CHỜ", late
        if why:
            a.update(action=action, why=f"kỹ thuật báo {a['action']} nhưng {why}")
        action, m = a["action"], a["main"]
        closed_at = time.strftime("%H:%M %d/%m/%Y", time.localtime(closed))
        if short:
            text = futures_report(symbol, a, closed_at, hours, events, live)
            word = {"MUA": "LONG", "BÁN": "SHORT"}.get(action, action)
        else:
            text, word = signal_report(symbol, a, closed_at, self.spot, events, live), action
        verdict = ("NGHIÊNG " if action != "CHỜ" and not m["proven"] else "") + word
        plan, number, hold = a["plan"] or {}, None, m["days"] * hours * 3600
        if JOURNAL:
            c = self.futures if short else self.spot
            number = JOURNAL.signal(
                ts=time.time(), symbol=symbol, mode=mode, candle=closed, verdict=verdict,
                raw=m["action"], action=action, why=a["why"] if action == "CHỜ" else "", p=m["p"],
                lo=m["lo"], hi=m["hi"], base=m["base"], proven=int(m["proven"]), score=a["score"],
                votes=json.dumps(a["votes"], ensure_ascii=False), price=live, risk=plan.get("risk"),
                reward=plan.get("reward"), ev=plan.get("ev"), cost=c["cost_percent"] / 100, hold=hold)
            self.record_features(number, symbol, mode, a)
        order = None
        if action == "MUA" or (action == "BÁN" and short):
            order = {"mode": mode, "symbol": symbol, "side": word, "price": live,
                     "stop": a["plan"]["risk"], "reward": a["plan"]["reward"],
                     "hold": hold, "valid": 900 if short else 7200, "signal": number}
        return {"verdict": verdict, "text": text, "order": order, "mode": mode, "symbol": symbol,
                "brief": f"{verdict} (tăng {m['p']:.0%} trong"
                         f" {m['days'] * hours:g} giờ)" if short else
                         f"{verdict} (tăng {m['p']:.0%} trong {m['days']} ngày)",
                "why": a["why"] if action == "CHỜ" else ""}

    def all(self):
        results = {}
        for s in self.cfg["symbols"]:
            try:
                events = influence(self.social, s)
                for mode in ("FUTURES", "SPOT"):
                    try:
                        results[f"{s} {mode}"] = self.evaluate(s, mode, events)
                    except ValueError as e:
                        print(f"{s} {mode}: không kết luận được: {e}")
            except requests.RequestException as e:
                print(f"{s}: không lấy được dữ liệu: {type(e).__name__}")
        return results

    def send(self, r, head=""):
        """Gửi báo cáo đầy đủ kèm nút đặt lệnh Demo và nút mở Binance."""
        button = self.desk.offer(**r["order"]) if self.desk and r["order"] else None
        rows = [[{"text": button[0], "callback_data": button[1]}]] if button else []
        notify(head + r["text"], rows + [trade_link(r["symbol"], r["mode"])])

    def send_all(self, results):
        lines = [f"  {name}: {r['brief']}" for name, r in results.items()]
        notify("KẾT LUẬN HIỆN TẠI:\n" + ("\n".join(lines) or "  chưa lấy được dữ liệu"))
        for r in results.values():
            if r["order"] or not r["verdict"].endswith("CHỜ"):
                self.send(r)


def path_candles(symbol, mode, start, end):
    """Nến thật trong khoảng thời gian, để chấm điểm tín hiệu cũ."""
    k = get("/api/v3/klines", symbol=symbol, interval="5m" if mode == "FUTURES" else "1h",
            startTime=int(start * 1000), endTime=int(end * 1000) + 1000, limit=1000)
    return [(r[0] / 1000, float(r[2]), float(r[3]), float(r[4]), r[6] / 1000) for r in k]


def run_review(cfg):
    try:
        # Chấm nốt các tín hiệu đã hết hạn trước khi viết báo cáo.
        JOURNAL.resolve(path_candles, limit=2000)
    except requests.RequestException as e:
        print(f"Chưa chấm hết được các tín hiệu: {type(e).__name__}")
    text = JOURNAL.review(30, cfg.get("signal", {}).get("check_minutes", 5))
    print(text)
    print(f"\nSố liệu chi tiết: {JOURNAL.export(text)}")


def run_ai(cfg):
    if not ai.check():
        sys.exit(1)


def run_signal(cfg):
    social = Social(cfg.get("social", {}), cfg["symbols"])
    social.poll()
    for r in Analyst(cfg, social).all().values():
        notify(r["text"], [trade_link(r["symbol"], r["mode"])])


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

    def active(self, symbol):
        """Các tín hiệu đang có của coin, ví dụ "SPOT NGHIÊNG BÁN". Chuỗi rỗng nếu đều CHỜ."""
        return ", ".join(f"{name.split()[1]} {verdict}" for name, verdict in self.current.items()
                         if name.split()[0] == symbol and verdict != "CHỜ")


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
    signals, inbox, job = SignalWatch(), Inbox(), Job()
    set_menu()
    desk = make_desk(cfg)
    check_every = cfg.get("signal", {}).get("check_minutes", 5) * 60
    summary_every = cfg.get("signal", {}).get("summary_hours", 12) * 3600
    last_week = time.strftime("%G-%V")
    next_check, next_summary = 0, time.time() + summary_every
    query = json.dumps(symbols, separators=(",", ":"))
    social, waiting = Social(cfg.get("social", {}), symbols), []
    analyst, next_trades = Analyst(cfg, social, desk), 0
    while True:
        try:
            for row in get("/api/v3/ticker/price", symbols=query):
                w.add(row["symbol"], time.time(), float(row["price"]))
                active = signals.active(row["symbol"])
                if active:  # coin đang CHỜ thì không báo giá chạy
                    for text in w.check(row["symbol"]):
                        notify(f"{text}\nTín hiệu hiện tại: {active}")
        except requests.RequestException as e:
            print(f"Lỗi mạng, sẽ thử lại: {e}")
        for p in social.poll():
            if time.time() - p["ts"] < 1800:  # bài cũ hơn chỉ lưu lại, không báo
                notify(f"{p['author']} vừa đăng ({', '.join(p['symbols'])}):\n"
                       f"{short(p['text'], 400)}\n{p['url']}")
                waiting.append(p)
        analyst.judge.tick(list(social.posts.values()))
        for p in [p for p in waiting if time.time() - p["ts"] >= 960]:
            waiting.remove(p)
            try:
                notify(f"Phản ứng của {p['symbols'][0]}:\n"
                       + describe(p, post_reaction(p["symbols"][0], p)))
            except requests.RequestException as e:
                print(f"Không đo được phản ứng giá: {type(e).__name__}")
        if time.time() >= next_check:
            next_check = time.time() + check_every
            JOURNAL.event("sống", "")
            try:
                JOURNAL.resolve(path_candles)
            except requests.RequestException as e:
                print(f"Chưa chấm điểm được tín hiệu cũ: {type(e).__name__}")
            results = analyst.all()
            first = not signals.current
            for name, r in results.items():
                old = signals.changed(name, r["verdict"], time.time())
                if old is None or (first and not old):
                    continue
                head = f"TÍN HIỆU ĐỔI: {old} -> {r['verdict']}\n" if old else ""
                if r["verdict"] == "CHỜ":
                    if old:
                        notify(f"{name}: {old} -> CHỜ. {r['why']}")
                else:
                    analyst.send(r, head)
            if first and results:
                analyst.send_all(results)
        if time.time() >= next_trades:
            next_trades = time.time() + 30
            desk.check()
        week = time.strftime("%G-%V")
        if week != last_week:
            last_week = week
            notify_long("BÁO CÁO TUẦN\n" + JOURNAL.review(30, check_every / 60))
        if summary_every and time.time() >= next_summary:
            next_summary = time.time() + summary_every
            notify("Bot vẫn đang chạy. Kết luận hiện tại:\n"
                   + "\n".join(f"  {s}: {v}" for s, v in signals.current.items()))
        job.check()
        flush_outbox()
        # Chờ tin nhắn trong lúc nghỉ, nên bấm nút là bot phản hồi gần như ngay.
        for kind, value in inbox.wait(cfg["poll_seconds"]):
            if kind == "tap":
                desk.tap(value)
                continue
            command = value.lower().split("@")[0].lstrip("/")
            if command == "signal":
                analyst.send_all(analyst.all())
            elif command == "report":
                notify_long(JOURNAL.review(30, check_every / 60))
            elif command == "balance":
                notify_long(desk.overview())
            elif command in ("compare", "analyze", "posts"):
                job.start(command)
            else:
                notify("Các lệnh:\n" + "\n".join(f"/{k} - {v}" for k, v in MENU.items()))


def make_desk(cfg):
    key, secret = os.getenv("BINANCE_DEMO_KEY"), os.getenv("BINANCE_DEMO_SECRET")
    markets = {}
    if key and secret:
        markets = {"FUTURES": Futures(key, secret, {**FUTURES, **cfg.get("futures", {})}),
                   "SPOT": Spot(key, secret, {**SPOT, **cfg.get("signal", {})})}
    return Desk(markets, say, JOURNAL)


def save_env(**values):
    path = HERE / ".env"
    old = path.read_text(encoding="utf-8-sig").splitlines() if path.exists() else []
    keep = [x for x in old if x.partition("=")[0].strip() not in values]
    path.write_text("\n".join([*keep, *(f"{k}={v}" for k, v in values.items())]) + "\n", encoding="utf-8")
    os.environ.update(values)


def ask_key(prompt, read):
    """Hỏi lại đến khi nhận đủ 64 ký tự, vì Ctrl+V trong cửa sổ cmd có thể không dán được gì."""
    while True:
        # Ctrl+V ở ô nhập ẩn có thể chỉ gửi một ký tự điều khiển, nên bỏ mọi ký tự lạ.
        value = "".join(ch for ch in read(prompt) if ch.isascii() and ch.isalnum())
        if len(value) == 64:
            print("   Đã nhận đủ 64 ký tự.")
            return value
        print(f"   Nhận được {len(value)} ký tự, cần 64. Bấm nút Copy trên Binance rồi dán lại"
              " bằng CHUỘT PHẢI.")


def run_demo(cfg):
    print("1. Đăng nhập Binance, mở https://demo.binance.com, vào API Management và tạo API key.\n"
          "   Chỉ dùng key của trang Demo. KHÔNG dán key tài khoản thật vào đây.")
    key = ask_key("2. Dán API key bằng chuột phải: ", input)
    secret = ask_key("3. Dán Secret key bằng chuột phải (sẽ không hiện ra màn hình) rồi Enter: ", getpass)
    if key == secret:
        sys.exit("Bạn vừa dán cùng một key hai lần. Chạy lại và dán Secret key ở bước 3.")
    ok = []
    for name, market in (("Futures", Futures(key, secret, FUTURES)), ("Spot", Spot(key, secret, SPOT))):
        try:
            if name == "Futures":
                print(f"   Futures Demo: kết nối được, số dư {market.balance()[0]:,.2f} USDT")
            else:
                market.c.send("GET", "/api/v3/account", omitZeroBalances="true")
                print("   Spot Demo: kết nối được")
            ok.append(name)
        except TradeError as e:
            print(f"   {name} Demo: {e}")
    if not ok:
        sys.exit("Chưa kết nối được. Kiểm tra lại key rồi chạy lại.")
    save_env(BINANCE_DEMO_KEY=key, BINANCE_DEMO_SECRET=secret)
    print("Đã lưu vào file .env trên máy này. Khởi động lại start.bat để bật nút đặt lệnh.")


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
    save_env(TELEGRAM_TOKEN=token, TELEGRAM_CHAT_ID=str(chat["id"]))
    print(f"Đã kết nối với {chat.get('first_name', 'bạn')}. Token chỉ lưu trong file .env trên máy này.")
    notify("Bot giá đã kết nối. Từ giờ tin sẽ gửi về đây.")


MENU = {"signal": "Kết luận hiện tại của tất cả các cặp", "report": "Đánh giá 30 ngày qua",
        "balance": "Số dư Demo, lệnh đang mở và tổng rủi ro",
        "compare": "So sánh 9 thuật toán trên lịch sử giá", "analyze": "Phân tích chu kỳ giá",
        "posts": "Bài của người ảnh hưởng và phản ứng giá", "help": "Danh sách lệnh"}


class Job:
    """Chạy phân tích nặng trong tiến trình riêng, để bot vẫn theo dõi giá và nhận nút bấm."""

    def __init__(self):
        self.process = None

    def start(self, name):
        if self.process:
            notify(f"Đang chạy /{self.name}, chờ xong rồi thử lại.")
            return
        self.name, self.began, self.out = name, time.time(), tempfile.TemporaryFile()
        # Để trống thông tin Telegram, nên tiến trình con chỉ in ra và bot chính gửi kết quả.
        env = {**os.environ, "BOT_BRIEF": "1", "TELEGRAM_TOKEN": "", "TELEGRAM_CHAT_ID": ""}
        self.process = subprocess.Popen([sys.executable, str(HERE / "bot.py"), name], env=env,
                                        stdin=subprocess.DEVNULL, stdout=self.out, stderr=subprocess.STDOUT)
        notify(f"Đang chạy /{name}, có thể mất vài phút. Xong bot sẽ gửi kết quả.")

    def check(self):
        if self.process is None:
            return
        late = time.time() - self.began > 900
        if self.process.poll() is None and not late:
            return
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait()
        self.out.seek(0)
        text = self.out.read().decode("utf-8", "replace").replace("\r", "").strip()
        self.out.close()
        failed, self.process = late or self.process.returncode, None
        if failed:
            print(text)
            notify(f"/{self.name} không chạy xong. Xem lỗi trong cửa sổ bot trên máy tính.")
        else:
            notify_long(f"KẾT QUẢ /{self.name}\n{text}")


def set_menu():
    """Hiện danh sách lệnh khi gõ / trong Telegram."""
    if not os.getenv("TELEGRAM_TOKEN"):
        return
    try:
        requests.post(f"https://api.telegram.org/bot{os.getenv('TELEGRAM_TOKEN')}/setMyCommands", timeout=10,
                      json={"commands": [{"command": k, "description": v} for k, v in MENU.items()]})
    except requests.RequestException as e:
        print(f"Chưa đặt được danh sách lệnh Telegram: {type(e).__name__}")


class Inbox:
    """Đọc lệnh bạn nhắn cho bot. Chỉ nhận từ đúng chat đã kết nối."""

    def __init__(self):
        self.token, self.chat = os.getenv("TELEGRAM_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
        self.offset = 0

    def wait(self, seconds):
        """Đợi tối đa `seconds` giây. Trả về [("text", chữ)] hoặc [("tap", dữ liệu nút)]."""
        if not (self.token and self.chat):
            time.sleep(seconds)
            return []
        api = f"https://api.telegram.org/bot{self.token}/"
        try:
            res = requests.get(api + "getUpdates", timeout=seconds + 10, params={
                "offset": self.offset, "timeout": seconds,
                "allowed_updates": '["message","callback_query"]'}).json()
        except (requests.RequestException, ValueError) as e:
            print(f"Không đọc được tin Telegram: {type(e).__name__}")
            time.sleep(seconds)
            return []
        if not res.get("ok"):
            print(f"Telegram báo lỗi {res.get('error_code')}. Có thể đang mở hai cửa sổ bot.")
            time.sleep(seconds)
        events = []
        for u in res.get("result", []):
            self.offset = u["update_id"] + 1
            tap = u.get("callback_query")
            m = tap.get("message", {}) if tap else u.get("message", {})
            sender = (tap or m).get("from", {}).get("id")
            if str(m.get("chat", {}).get("id")) != self.chat or str(sender) != self.chat:
                continue
            if tap:
                events.append(("tap", tap.get("data", "")))
                try:
                    requests.post(api + "answerCallbackQuery", json={"callback_query_id": tap["id"]}, timeout=10)
                except requests.RequestException:
                    pass  # chỉ để tắt biểu tượng chờ trên nút
            elif m.get("text") and time.time() - m.get("date", 0) < 120:
                events.append(("text", m["text"].strip()))
        return events


def load_env():
    path = HERE / ".env"
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            key, sep, value = line.partition("=")
            if sep and not key.strip().startswith("#"):
                os.environ.setdefault(key.strip(), value.strip())


COMMANDS = {"setup": run_setup, "demo": run_demo, "signal": run_signal, "ai": run_ai, "review": run_review, "posts": run_posts, "analyze": run_analysis, "compare": run_compare, "watch": watch}


def main():
    global JOURNAL
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")  # để Windows in được tiếng Việt
    if len(sys.argv) != 2 or sys.argv[1] not in COMMANDS:
        sys.exit(__doc__)
    load_env()
    cfg = json.loads((HERE / "config.json").read_text(encoding="utf-8-sig"))
    JOURNAL = Journal(cfg)
    try:
        COMMANDS[sys.argv[1]](cfg)
    except KeyboardInterrupt:
        print("Đã dừng.")
    except requests.RequestException as e:
        sys.exit(f"Không lấy được dữ liệu Binance: {e}")


if __name__ == "__main__":
    main()
