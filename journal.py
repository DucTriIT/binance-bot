"""Nhật ký của bot và báo cáo đánh giá.

Ghi mọi kết luận, kể cả CHỜ và tín hiệu bạn không vào lệnh, rồi tự chấm điểm khi hết tầm nhìn.
Nhờ vậy đánh giá được cả bot lẫn từng quy tắc, không chỉ những lệnh đã bấm.
"""
import csv
import hashlib
import io
import json
import math
import sqlite3
import time
import zipfile
from pathlib import Path

from market import FIELDS, SIGNED, STRENGTH

HERE = Path(__file__).parent
STORE = HERE / "journal.db"
ENOUGH = 30  # số mẫu độc lập tối thiểu trước khi rút ra kết luận

SCHEMA = """
CREATE TABLE IF NOT EXISTS signals(
  id INTEGER PRIMARY KEY, ts REAL, symbol TEXT, mode TEXT, candle REAL, verdict TEXT,
  raw TEXT, action TEXT, why TEXT, p REAL, lo REAL, hi REAL, base REAL, proven INTEGER,
  score INTEGER, votes TEXT, price REAL, risk REAL, reward REAL, ev REAL, cost REAL,
  hold REAL, version TEXT,
  resolved INTEGER DEFAULT 0, up INTEGER, change REAL, outcome TEXT, r REAL, exit_ts REAL,
  UNIQUE(symbol, mode, candle, verdict, version));
CREATE TABLE IF NOT EXISTS orders(
  id TEXT PRIMARY KEY, signal INTEGER, mode TEXT, symbol TEXT, side TEXT, opened REAL, closed REAL,
  signal_price REAL, entry REAL, stop REAL, target REAL, qty TEXT, value REAL, leverage INTEGER,
  balance REAL, risk_usdt REAL, pnl REAL, why TEXT, version TEXT);
CREATE TABLE IF NOT EXISTS features(
  signal INTEGER PRIMARY KEY, funding REAL, oi_change REAL, long_short REAL,
  volume_ratio REAL, taker_buy REAL, btc_change REAL, btc_score REAL);
CREATE TABLE IF NOT EXISTS events(ts REAL, kind TEXT, text TEXT);
CREATE TABLE IF NOT EXISTS versions(version TEXT PRIMARY KEY, first_seen REAL, config TEXT);
"""


def version_of(cfg):
    """Dấu vân tay của code và cấu hình, để biết kết quả thuộc phiên bản nào."""
    h = hashlib.sha256(json.dumps(cfg, sort_keys=True).encode())
    for path in sorted(HERE.glob("*.py")):
        h.update(path.read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()[:8]


def score_path(candles, start, price, hold, side, risk, reward, cost):
    """Chấm một tín hiệu bằng nến thật. candles: [(mở, cao, thấp, đóng, lúc đóng)] theo giây.

    Trả về None nếu nến chưa phủ hết tầm nhìn. Nếu một nến chạm cả hai mức thì tính là lỗ.
    """
    path = [k for k in candles if k[0] >= start and k[4] <= start + hold + 1]
    if not path or path[-1][4] < start + hold * 0.98:
        return None
    last = path[-1][3]
    out = {"up": int(last > price), "change": last / price - 1, "outcome": None, "r": None,
           "exit_ts": path[-1][4]}
    if side:
        stop, target = price * (1 - side * risk), price * (1 + side * risk * reward)
        gain, out["outcome"] = side * (last / price - 1) / risk, "hết hạn"
        for _, high, low, _, closed in path:
            if (low <= stop) if side > 0 else (high >= stop):
                gain, out["outcome"], out["exit_ts"] = -1.0, "cắt lỗ", closed
                break
            if (high >= target) if side > 0 else (low <= target):
                gain, out["outcome"], out["exit_ts"] = reward, "chốt lời", closed
                break
        out["r"] = gain - 2 * cost / risk
    return out


def spread(values):
    """Trung bình và biên sai số 95%."""
    n = len(values)
    mean = sum(values) / n
    if n < 2:
        return mean, float("inf")
    return mean, 1.96 * math.sqrt(sum((v - mean) ** 2 for v in values) / (n - 1) / n)


def one_at_a_time(rows):
    """Bỏ tín hiệu ra khi lệnh trước của cùng coin chưa thoát, giống như giao dịch thật."""
    busy, kept = {}, []
    for r in sorted(rows, key=lambda r: r["ts"]):
        key = (r["symbol"], r["mode"])
        if r["ts"] >= busy.get(key, 0):
            busy[key] = r["exit_ts"]
            kept.append(r)
    return kept


class Journal:
    def __init__(self, cfg):
        self.db = sqlite3.connect(STORE, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        # Nhật ký tạo từ bản cũ có thể thiếu cột của các yếu tố thêm sau.
        have = {r["name"] for r in self.rows("PRAGMA table_info(features)")}
        for name in FIELDS:
            if name not in have:
                self.run(f"ALTER TABLE features ADD COLUMN {name} REAL")
        self.version = version_of(cfg)
        self.run("INSERT OR IGNORE INTO versions VALUES(?,?,?)",
                 (self.version, time.time(), json.dumps(cfg, ensure_ascii=False)))

    def run(self, sql, args=()):
        """Ghi nhật ký hỏng thì báo ra màn hình, không được làm dừng bot."""
        try:
            with self.db:
                return self.db.execute(sql, args)
        except sqlite3.Error as e:
            print(f"Không ghi được nhật ký: {e}")
            return None

    def rows(self, sql, args=()):
        return [dict(r) for r in self.db.execute(sql, args)]

    def event(self, kind, text):
        self.run("INSERT INTO events VALUES(?,?,?)", (time.time(), kind, text))

    def signal(self, **v):
        v["version"] = self.version
        self.run(f"INSERT OR IGNORE INTO signals({','.join(v)}) VALUES({','.join('?' * len(v))})",
                 tuple(v.values()))
        found = self.rows("SELECT id FROM signals WHERE symbol=? AND mode=? AND candle=? AND verdict=?"
                          " AND version=?", (v["symbol"], v["mode"], v["candle"], v["verdict"], self.version))
        return found[0]["id"] if found else None

    def has_features(self, signal):
        return bool(self.rows("SELECT 1 FROM features WHERE signal=?", (signal,)))

    def features(self, signal, values):
        cols = [c for c in FIELDS if c in values]
        self.run(f"INSERT OR IGNORE INTO features({','.join(['signal', *cols])})"
                 f" VALUES({','.join('?' * (len(cols) + 1))})", (signal, *(values[c] for c in cols)))

    def opened(self, trade):
        cols = ("id", "signal", "mode", "symbol", "side", "opened", "signal_price", "entry", "stop",
                "target", "qty", "value", "leverage", "balance", "risk_usdt")
        self.run(f"INSERT OR REPLACE INTO orders({','.join(cols)},version) VALUES({','.join('?' * len(cols))},?)",
                 (*(trade.get(c) for c in cols), self.version))

    def closed(self, key, pnl, why):
        self.run("UPDATE orders SET closed=?, pnl=?, why=? WHERE id=?", (time.time(), pnl, why, key))

    def month_pnl(self, mode):
        """Lãi/lỗ của các lệnh bot đã đóng từ đầu tháng này (giờ máy tính)."""
        now = time.localtime()
        start = time.mktime((now.tm_year, now.tm_mon, 1, 0, 0, 0, 0, 0, -1))
        return self.rows("SELECT COALESCE(SUM(pnl), 0) AS x FROM orders WHERE mode=? AND closed>=?",
                         (mode, start))[0]["x"]

    def resolve(self, candles, limit=20):
        """Chấm điểm các tín hiệu đã hết tầm nhìn. candles(symbol, mode, từ, đến) lấy nến."""
        for s in self.rows("SELECT * FROM signals WHERE resolved=0 AND ts+hold<? ORDER BY ts LIMIT ?",
                           (time.time() - 3600, limit)):
            side = {"MUA": 1, "BÁN": -1}.get(s["raw"], 0) if s["risk"] else 0
            out = score_path(candles(s["symbol"], s["mode"], s["ts"], s["ts"] + s["hold"]),
                             s["ts"], s["price"], s["hold"], side, s["risk"], s["reward"], s["cost"])
            if out is None:
                # Sàn thiếu nến: đánh dấu để không thử lại mãi, và không tính vào báo cáo.
                self.run("UPDATE signals SET resolved=-1 WHERE id=?", (s["id"],))
                continue
            self.run("UPDATE signals SET resolved=1, up=?, change=?, outcome=?, r=?, exit_ts=? WHERE id=?",
                     (out["up"], out["change"], out["outcome"], out["r"], out["exit_ts"], s["id"]))

    def review(self, days=30, check_minutes=5):
        since = time.time() - days * 86400
        sig = self.rows("SELECT * FROM signals WHERE ts>=?", (since,))
        done = [s for s in sig if s["resolved"] == 1]
        lines = [f"ĐÁNH GIÁ {days} NGÀY QUA"]
        beats = self.rows("SELECT ts FROM events WHERE kind='sống' AND ts>=?", (since,))
        if beats:
            span = max(time.time() - beats[0]["ts"], 60)
            alive = min(1, len(beats) * check_minutes * 60 / span)
            lines.append(f"Bot chạy khoảng {alive:.0%} thời gian trong {span / 86400:.0f} ngày có dữ liệu")
        lines.append(f"Kết luận đã ghi: {len(sig)}, đã chấm điểm: {len(done)}")
        versions = {s["version"] for s in sig}
        if len(versions) > 1:
            lines.append(f"Lưu ý: kỳ này có {len(versions)} phiên bản code/cấu hình, số liệu bị trộn lẫn")

        for mode in ("FUTURES", "SPOT"):
            rows = [s for s in done if s["mode"] == mode]
            waiting = sum(s["mode"] == mode and s["resolved"] == 0 for s in sig)
            lines.append(f"\n== {mode} ==")
            if not rows:
                lines.append(f"Chưa có tín hiệu nào hết tầm nhìn ({waiting} đang chờ)")
                continue
            lines += self.quality(rows) + self.results(rows)
        lines += self.demo(since) + self.rules(done) + self.trials(since)
        return "\n".join(lines)

    def quality(self, rows):
        """Xác suất bot nói có khớp thực tế không."""
        rows = list({(r["symbol"], r["candle"]): r for r in rows}.values())
        lines = ["Xác suất tăng, bot nói so với thực tế:"]
        for name, lo, hi in (("nghiêng giảm", 0, .45), ("trung tính", .45, .55), ("nghiêng tăng", .55, 1.01)):
            part = [r for r in rows if (lo < r["p"] <= hi if name == "nghiêng giảm" else
                                        lo < r["p"] < hi if name == "trung tính" else lo <= r["p"])]
            if part:
                lines.append(f"  {name}: nói {sum(r['p'] for r in part) / len(part):.0%},"
                             f" thực tế {sum(r['up'] for r in part) / len(part):.0%} ({len(part)} lần)")
        mine = sum((r["p"] - r["up"]) ** 2 for r in rows) / len(rows)
        base = sum((r["base"] - r["up"]) ** 2 for r in rows) / len(rows)
        lines.append(f"  Sai số dự báo {mine:.3f}, đoán theo mức nền {base:.3f}"
                     f" ({'tốt hơn' if mine < base else 'KHÔNG tốt hơn'} mức nền)")
        return lines

    def results(self, rows):
        plans = [r for r in rows if r["r"] is not None]
        sent = one_at_a_time([r for r in plans if r["action"] != "CHỜ"])
        groups = [("Mọi tín hiệu đã báo", sent)]
        for side in ("MUA", "BÁN"):
            groups.append(({"MUA": "Phía tăng", "BÁN": "Phía giảm"}[side], [r for r in sent if r["raw"] == side]))
        groups += [("Độ tin cậy khá", [r for r in sent if r["proven"]]),
                   ("NGHIÊNG (tin cậy thấp)", [r for r in sent if not r["proven"]]),
                   ("Bị bot chặn thành CHỜ", one_at_a_time([r for r in plans if r["action"] == "CHỜ"]))]
        groups += [(f"Coin {s}", [r for r in sent if r["symbol"] == s]) for s in sorted({r["symbol"] for r in sent})]
        lines = ["Nếu làm theo tín hiệu, sau phí (1R = số tiền mất khi cắt lỗ):"]
        for name, part in groups:
            if part:
                mean, margin = spread([r["r"] for r in part])
                note = (" CHƯA ĐỦ MẪU" if len(part) < ENOUGH else
                        " có lợi thế" if mean > margin else " đang lỗ rõ" if mean < -margin else " chưa rõ ràng")
                wins = sum(r["r"] > 0 for r in part) / len(part)
                size = f" ±{margin:.2f}" if margin < 100 else ""
                lines.append(f"  {name}: {len(part)} lệnh, thắng {wins:.0%}, trung bình {mean:+.2f}R{size},"
                             f" tổng {sum(r['r'] for r in part):+.1f}R ->{note}")
        return lines if len(lines) > 1 else ["Không có tín hiệu mua/bán nào."]

    def demo(self, since):
        rows = self.rows("SELECT * FROM orders WHERE opened>=?", (since,))
        lines = ["\n== LỆNH DEMO BẠN ĐÃ BẤM =="]
        closed = [r for r in rows if r["closed"] and r["pnl"] is not None]
        if not closed:
            return lines + [f"Chưa có lệnh nào đóng ({len(rows)} lệnh đã mở)"]
        pnl = [r["pnl"] for r in closed]
        lines.append(f"  {len(closed)} lệnh đã đóng, thắng {sum(p > 0 for p in pnl) / len(pnl):.0%},"
                     f" tổng {sum(pnl):+,.2f} USDT")
        multiples = [r["pnl"] / r["risk_usdt"] for r in closed if r["risk_usdt"]]
        if multiples:
            lines.append(f"  Trung bình {spread(multiples)[0]:+.2f}R mỗi lệnh")
        slips = [(r["entry"] / r["signal_price"] - 1) * (-1 if r["side"].endswith("SHORT") else 1)
                 for r in closed if r["signal_price"]]
        if slips:
            lines.append(f"  Giá khớp lệch bất lợi trung bình {spread(slips)[0]:+.2%} so với lúc báo")
        return lines

    def rules(self, done):
        """Mỗi quy tắc bỏ phiếu đúng hướng bao nhiêu lần."""
        tally = {}
        for r in {(r["symbol"], r["mode"], r["candle"]): r for r in done}.values():
            for rule, vote in json.loads(r["votes"]).items():
                if vote:
                    tally.setdefault((r["mode"], rule), []).append((vote > 0) == bool(r["up"]))
        if not tally:
            return []
        lines = ["\n== TỪNG QUY TẮC, đoán đúng hướng (các lần liền nhau chồng lên nhau, chỉ để tham khảo) =="]
        for (mode, rule), hits in sorted(tally.items(), key=lambda t: (t[0][0], -sum(t[1]) / len(t[1]))):
            lines.append(f"  {mode} {rule}: {sum(hits) / len(hits):.0%} ({len(hits)} lần)")
        return lines

    def trials(self, since):
        """Yếu tố đang thử: khi giá trị cao và khi thấp, kết quả có khác nhau không.

        Yếu tố có hướng thì đo tỷ lệ giá tăng. Yếu tố đo độ mạnh thì đo tỷ lệ phiếu đúng hướng.
        """
        everything = self.rows("SELECT f.*, s.ts, s.mode, s.symbol, s.candle, s.up, s.score, s.resolved, s.hold"
                               " FROM features f JOIN signals s ON s.id=f.signal")
        rows = [r for r in everything if r["ts"] >= since]
        if not rows:
            return []
        lines = ["\n== YẾU TỐ ĐANG THỬ (chỉ ghi lại, chưa dùng ra tín hiệu) =="]
        for name, title in FIELDS.items():
            have = [r for r in rows if r[name] is not None]
            strength = name in STRENGTH
            good = lambda r: (r["score"] > 0) == bool(r["up"]) if strength else bool(r["up"])
            found = []
            for mode, step in (("FUTURES", 4 * 3600), ("SPOT", 86400)):
                part = list({(r["symbol"], r["candle"]): r for r in have
                             if r["mode"] == mode and r["resolved"] == 1
                             and not (strength and r["score"] == 0)}.values())
                if not part:
                    continue
                if name in SIGNED:
                    found += self.signed(name, mode, step, everything)
                    continue
                # Các tín hiệu liền nhau dùng chung phần lớn đường giá nên số mẫu thật ít hơn.
                real = len(part) * step / part[0]["hold"]
                if real < 2 * ENOUGH:
                    continue
                part.sort(key=lambda r: r[name])
                half = len(part) // 2
                low, high = (sum(map(good, x)) / len(x) for x in (part[:half], part[half:]))
                margin = 1.96 * math.sqrt((low * (1 - low) + high * (1 - high)) / (real / 2))
                note = "đáng xem kỹ" if abs(high - low) > margin else "chưa thấy khác biệt"
                found.append(f"{mode} cao {high:.0%} / thấp {low:.0%}"
                             f" {'phiếu đúng hướng' if strength else 'giá tăng'} -> {note}")
            lines.append(f"  {title}: đã ghi {len(have)}/{len(rows)}. " + ("; ".join(found) or "Chưa đủ mẫu"))
        return lines

    def signed(self, name, mode, step, rows):
        """So lúc yếu tố dương với lúc âm. Một bài thường ảnh hưởng mọi coin cùng lúc,
        nên các coin trên cùng một nến chỉ tính là một mẫu."""
        rates, counts = [], []
        for side in (1, -1):
            part = {(r["symbol"], r["candle"]): r for r in rows if r["mode"] == mode and r["resolved"] == 1
                    and r[name] is not None and r[name] * side > 0}.values()
            if not part:
                return []
            rates.append(sum(r["up"] for r in part) / len(part))
            counts.append(len({r["candle"] for r in part}) * step / next(iter(part))["hold"])
        if min(counts) < ENOUGH:
            return []
        margin = 1.96 * math.sqrt(sum(p * (1 - p) / n for p, n in zip(rates, counts)))
        note = "đáng xem kỹ" if abs(rates[0] - rates[1]) > margin else "chưa thấy khác biệt"
        return [f"{mode} tích cực {rates[0]:.0%} / tiêu cực {rates[1]:.0%} giá tăng -> {note}"]

    def export(self, text):
        """Gói toàn bộ số liệu thành một file zip để mở bằng Excel hoặc gửi đi phân tích."""
        path = HERE / f"review-{time.strftime('%Y-%m-%d')}.zip"
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("report.txt", text.encode("utf-8-sig"))
            for table in ("signals", "features", "orders", "events", "versions"):
                cur = self.db.execute(f"SELECT * FROM {table}")
                out = io.StringIO()
                w = csv.writer(out, lineterminator="\n")
                w.writerow([d[0] for d in cur.description])
                w.writerows(cur)
                z.writestr(f"{table}.csv", out.getvalue().encode("utf-8-sig"))
        return path
