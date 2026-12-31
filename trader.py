"""Đặt lệnh trên tài khoản DEMO của Binance (tiền ảo). Không có địa chỉ tiền thật trong file này.

Nguyên tắc: không bao giờ để một vị thế mở mà không có cắt lỗ. Nếu đặt cắt lỗ/chốt lời
thất bại sau khi đã vào lệnh, bot đóng vị thế ngay.
"""
import hashlib
import hmac
import json
import math
import time
import uuid
from decimal import ROUND_DOWN, Decimal
from pathlib import Path
from urllib.parse import urlencode

import requests

FUTURES_URL = "https://demo-fapi.binance.com"
SPOT_URL = "https://demo-api.binance.com"
STORE = Path(__file__).parent / "trades.json"


class TradeError(Exception):
    def __init__(self, text, code=None):
        super().__init__(text)
        self.code = code


def floor_to(value, step):
    step = Decimal(str(step))
    return (Decimal(str(value)) / step).to_integral_value(ROUND_DOWN) * step


def plain(d):
    return format(d.normalize(), "f")


def leverage_for(stop, limit):
    """Đòn bẩy lớn nhất mà điểm thanh lý vẫn xa ít nhất gấp đôi mức cắt lỗ."""
    return max(1, min(int(limit), math.floor(1 / (2 * stop + 0.02))))


class Client:
    def __init__(self, base, time_path, key, secret):
        self.base, self.time_path, self.key, self.secret = base, time_path, key, secret
        self.offset, self.info = None, {}

    def send(self, method, path, signed=True, **params):
        try:
            headers = {}
            if signed:
                if self.offset is None:
                    server = requests.get(self.base + self.time_path, timeout=10).json()["serverTime"]
                    self.offset = server - int(time.time() * 1000)
                params.update(recvWindow=5000, timestamp=int(time.time() * 1000) + self.offset)
                query = urlencode(params)
                sign = hmac.new(self.secret.encode(), query.encode(), hashlib.sha256).hexdigest()
                query += "&signature=" + sign
                headers["X-MBX-APIKEY"] = self.key
            else:
                query = urlencode(params)
            res = requests.request(method, f"{self.base}{path}?{query}", headers=headers, timeout=10)
            data = res.json()
        except (requests.RequestException, ValueError, KeyError) as e:
            # Không đưa nội dung lỗi vào vì URL chứa chữ ký.
            raise TradeError(f"Không kết nối được Binance Demo ({type(e).__name__})") from None
        if res.status_code >= 400:
            code = data.get("code") if isinstance(data, dict) else None
            if code == -1021:
                self.offset = None
            msg = data.get("msg") if isinstance(data, dict) else ""
            raise TradeError(f"Binance Demo từ chối ({code}): {msg}", code)
        return data

    def rules(self, symbol, path, query=None):
        if symbol not in self.info:
            info = self.send("GET", path, signed=False, **(query or {}))
            found = next((s for s in info["symbols"] if s["symbol"] == symbol), None)
            if found is None:
                raise TradeError(f"{symbol} không có trên tài khoản Demo")
            f = {x["filterType"]: x for x in found["filters"]}
            lot, market = f["LOT_SIZE"], f.get("MARKET_LOT_SIZE", {})
            notional = f.get("NOTIONAL") or f.get("MIN_NOTIONAL") or {}
            self.info[symbol] = {
                "step": max(Decimal(lot["stepSize"]), Decimal(market.get("stepSize", "0"))),
                "min_qty": Decimal(lot["minQty"]), "tick": Decimal(f["PRICE_FILTER"]["tickSize"]),
                "min_notional": float(notional.get("minNotional") or notional.get("notional") or 5),
                "types": found.get("orderTypes", []), "base": found.get("baseAsset"),
                "quote": found.get("quoteAsset")}
        return self.info[symbol]


class Futures:
    def __init__(self, key, secret, cfg):
        self.c = Client(FUTURES_URL, "/fapi/v1/time", key, secret)
        self.cfg = cfg

    def price(self, symbol):
        return float(self.c.send("GET", "/fapi/v1/premiumIndex", signed=False, symbol=symbol)["markPrice"])

    def positions(self):
        return {p["symbol"]: p for p in self.c.send("GET", "/fapi/v3/positionRisk")
                if float(p["positionAmt"]) != 0}

    def stops(self):
        """Giá cắt lỗ đang chờ trên sàn của từng coin, dạng {coin: [giá]}."""
        found = {}
        for o in self.c.send("GET", "/fapi/v1/openAlgoOrders"):
            if o.get("orderType") in ("STOP_MARKET", "STOP"):
                found.setdefault(o["symbol"], []).append(float(o["triggerPrice"]))
        return found

    def balance(self):
        row = next((b for b in self.c.send("GET", "/fapi/v3/balance") if b["asset"] == "USDT"), None)
        if row is None:
            raise TradeError("Tài khoản futures Demo không có USDT")
        return float(row["balance"]), float(row["availableBalance"])

    def plan(self, symbol, side, stop, reward):
        """Tính khối lượng theo số dư sao cho chạm cắt lỗ chỉ mất risk_percent % vốn."""
        rule = self.c.rules(symbol, "/fapi/v1/exchangeInfo")
        held = self.positions()
        if symbol in held:
            raise TradeError(f"Đang có vị thế {symbol} rồi, không mở thêm")
        if len(held) >= self.cfg["max_open"]:
            raise TradeError(f"Đã có {len(held)} vị thế mở, tối đa là {self.cfg['max_open']}")
        total, free = self.balance()
        price, cost = self.price(symbol), self.cfg["cost_percent"] / 100
        lev = leverage_for(stop, self.cfg["max_leverage"])
        value = min(total * self.cfg["risk_percent"] / 100 / (stop + 2 * cost),
                    total * self.cfg["max_margin_percent"] / 100 * lev, free * 0.95 * lev)
        qty = floor_to(value / price, rule["step"])
        value = float(qty) * price
        if qty < rule["min_qty"] or value < rule["min_notional"]:
            raise TradeError("Số dư quá nhỏ so với mức rủi ro đã đặt, không mở lệnh")
        sign = 1 if side == "LONG" else -1
        return {"price": price, "qty": plain(qty), "value": value, "leverage": lev,
                "margin": value / lev, "balance": total, "loss": value * (stop + 2 * cost),
                "stop": price * (1 - sign * stop), "target": price * (1 + sign * stop * reward),
                "liquidation": price * (1 - sign * (1 / lev - 0.01))}

    def open(self, symbol, side, stop, reward, plan):
        if self.c.send("GET", "/fapi/v1/positionSide/dual")["dualSidePosition"]:
            raise TradeError("Tài khoản đang ở Hedge Mode. Vào cài đặt futures Demo đổi sang One-way Mode")
        rule, sign = self.c.rules(symbol, "/fapi/v1/exchangeInfo"), 1 if side == "LONG" else -1
        self.c.send("DELETE", "/fapi/v1/algoOpenOrders", symbol=symbol)  # dọn lệnh sót lại
        try:
            self.c.send("POST", "/fapi/v1/marginType", symbol=symbol, marginType="ISOLATED")
        except TradeError as e:
            if e.code != -4046:  # -4046: vốn đã là ISOLATED
                raise
        self.c.send("POST", "/fapi/v1/leverage", symbol=symbol, leverage=plan["leverage"])
        enter, leave = ("BUY", "SELL") if sign > 0 else ("SELL", "BUY")
        try:
            self.c.send("POST", "/fapi/v1/order", symbol=symbol, side=enter, type="MARKET",
                        quantity=plan["qty"], newClientOrderId="bot" + uuid.uuid4().hex[:20])
            pos = None
            for _ in range(5):
                pos = self.positions().get(symbol)
                if pos:
                    break
                time.sleep(1)
            if not pos:
                raise TradeError("Lệnh chưa khớp")
            entry = float(pos["entryPrice"])
            prices = {"STOP_MARKET": entry * (1 - sign * stop),
                      "TAKE_PROFIT_MARKET": entry * (1 + sign * stop * reward)}
            liq = float(pos.get("liquidationPrice") or 0)
            if liq > 0 and (prices["STOP_MARKET"] - liq) * sign <= 0:
                raise TradeError("Điểm thanh lý gần hơn cắt lỗ")
            for kind, trigger in prices.items():
                self.c.send("POST", "/fapi/v1/algoOrder", algoType="CONDITIONAL", symbol=symbol,
                            side=leave, type=kind, closePosition="true", workingType="MARK_PRICE",
                            triggerPrice=plain(floor_to(trigger, rule["tick"])))
        except TradeError as e:
            self.rescue(symbol, e)
        return {"entry": entry, "stop": prices["STOP_MARKET"], "target": prices["TAKE_PROFIT_MARKET"],
                "qty": plan["qty"], "liquidation": liq}

    def rescue(self, symbol, reason):
        try:
            closed = self.close(symbol)
            if not closed:
                time.sleep(3)  # lệnh có thể khớp trễ nếu vừa mất mạng, nên kiểm tra lại lần nữa
                closed = self.close(symbol)
        except TradeError:
            raise TradeError(f"{reason}. KHÔNG đóng lại được, hãy vào Binance Demo kiểm tra và tự"
                             f" đóng {symbol} NGAY") from None
        raise TradeError(f"{reason}. " + ("Bot đã đóng vị thế để không bị hở cắt lỗ" if closed
                                          else "Không có vị thế nào được mở")) from None

    def close(self, symbol, trade=None):
        pos = self.positions().get(symbol)
        if pos:
            amount = Decimal(pos["positionAmt"])
            self.c.send("POST", "/fapi/v1/order", symbol=symbol, type="MARKET", reduceOnly="true",
                        side="SELL" if amount > 0 else "BUY", quantity=plain(abs(amount)))
        self.c.send("DELETE", "/fapi/v1/algoOpenOrders", symbol=symbol)
        return bool(pos)

    def is_open(self, trade):
        return trade["symbol"] in self.positions()

    def profit(self, trade):
        rows = self.c.send("GET", "/fapi/v1/userTrades", symbol=trade["symbol"],
                           startTime=int(trade["opened"] * 1000) - 5000, limit=500)
        return sum(float(r["realizedPnl"]) - float(r["commission"]) for r in rows)


class Spot:
    def __init__(self, key, secret, cfg):
        self.c = Client(SPOT_URL, "/api/v3/time", key, secret)
        self.cfg = cfg

    def rules(self, symbol):
        return self.c.rules(symbol, "/api/v3/exchangeInfo", {"symbol": symbol})

    def price(self, symbol):
        return float(self.c.send("GET", "/api/v3/ticker/price", signed=False, symbol=symbol)["price"])

    def cash(self, quote="USDT"):
        """(còn trống, đang nằm trong lệnh chờ)"""
        rows = self.c.send("GET", "/api/v3/account", omitZeroBalances="true")["balances"]
        row = next((b for b in rows if b["asset"] == quote), {"free": 0, "locked": 0})
        return float(row["free"]), float(row.get("locked", 0))

    def plan(self, symbol, side, stop, reward):
        if side != "MUA":
            raise TradeError("Spot chỉ có lệnh mua")
        rule, price = self.rules(symbol), self.price(symbol)
        rows = self.c.send("GET", "/api/v3/account", omitZeroBalances="true")["balances"]
        free = next((float(b["free"]) for b in rows if b["asset"] == rule["quote"]), 0.0)
        cost = self.cfg["cost_percent"] / 100
        value = min(free * self.cfg["risk_percent"] / 100 / (stop + 2 * cost),
                    free * self.cfg["max_position_percent"] / 100)
        value = math.floor(value * 100) / 100
        # Phần bán ra lúc cắt lỗ cũng phải đủ mức tối thiểu của sàn.
        if value * (1 - stop) * 0.99 < rule["min_notional"]:
            raise TradeError("Số dư quá nhỏ so với mức rủi ro đã đặt, không mở lệnh")
        return {"price": price, "qty": None, "value": value, "leverage": 1, "margin": value,
                "balance": free, "loss": value * (stop + 2 * cost), "stop": price * (1 - stop),
                "target": price * (1 + stop * reward), "liquidation": 0}

    def open(self, symbol, side, stop, reward, plan):
        rule = self.rules(symbol)
        try:
            buy = self.c.send("POST", "/api/v3/order", symbol=symbol, side="BUY", type="MARKET",
                              quoteOrderQty=f"{plan['value']:.2f}", newOrderRespType="FULL")
        except TradeError as e:
            if e.code is None:
                raise TradeError(f"{e}. Không rõ lệnh mua {symbol} đã khớp chưa, hãy kiểm tra trên"
                                 " Binance Demo") from None
            raise
        got = Decimal(buy["executedQty"])
        if got <= 0:
            raise TradeError("Lệnh mua không khớp")
        entry = float(buy["cummulativeQuoteQty"]) / float(got)
        fee = sum((Decimal(f["commission"]) for f in buy.get("fills", [])
                   if f["commissionAsset"] == rule["base"]), Decimal(0))
        qty = floor_to(got - fee, rule["step"])
        stop_price, target = entry * (1 - stop), entry * (1 + stop * reward)
        tick = lambda v: plain(floor_to(v, rule["tick"]))
        below = {"belowType": "STOP_LOSS", "belowStopPrice": tick(stop_price)}
        if "STOP_LOSS" not in rule["types"]:
            below = {"belowType": "STOP_LOSS_LIMIT", "belowStopPrice": tick(stop_price),
                     "belowPrice": tick(stop_price * 0.98), "belowTimeInForce": "GTC"}
        try:
            oco = self.c.send("POST", "/api/v3/orderList/oco", symbol=symbol, side="SELL",
                              quantity=plain(qty), aboveType="LIMIT_MAKER", abovePrice=tick(target), **below)
        except TradeError as e:
            try:
                self.sell(symbol, qty)
            except TradeError:
                raise TradeError(f"{e}. ĐÃ MUA nhưng chưa có cắt lỗ và không bán lại được, hãy vào"
                                 f" Binance Demo kiểm tra {symbol} NGAY") from None
            raise TradeError(f"{e}. Bot đã bán lại để không bị hở cắt lỗ") from None
        return {"entry": entry, "stop": stop_price, "target": target, "qty": plain(qty),
                "liquidation": 0, "list": oco["orderListId"]}

    def sell(self, symbol, qty):
        self.c.send("POST", "/api/v3/order", symbol=symbol, side="SELL", type="MARKET",
                    quantity=plain(Decimal(qty)))

    def is_open(self, trade):
        state = self.c.send("GET", "/api/v3/orderList", orderListId=trade["list"])
        return state["listOrderStatus"] != "ALL_DONE"

    def close(self, symbol, trade):
        self.c.send("DELETE", "/api/v3/orderList", symbol=symbol, orderListId=trade["list"])
        self.sell(symbol, trade["qty"])
        return True

    def profit(self, trade):
        rows = self.c.send("GET", "/api/v3/myTrades", symbol=trade["symbol"],
                           startTime=int(trade["opened"] * 1000) - 5000, limit=500)
        return sum(float(r["quoteQty"]) * (-1 if r["isBuyer"] else 1) for r in rows)


def money(v):
    return f"{v:,.2f}" if v >= 100 else f"{v:.6g}"


class Desk:
    """Xử lý nút bấm: đề nghị -> xem trước -> xác nhận -> theo dõi đến khi đóng.

    say(text, buttons) gửi tin, buttons là [(chữ, dữ liệu)].
    """

    def __init__(self, markets, say, journal=None):
        self.journal = journal
        self.markets, self.say, self.offers = markets, say, {}
        self.trades = json.loads(STORE.read_text(encoding="utf-8")) if STORE.exists() else []

    def save(self):
        temp = STORE.with_suffix(".tmp")
        temp.write_text(json.dumps(self.trades, ensure_ascii=False, indent=1), encoding="utf-8")
        temp.replace(STORE)

    def offer(self, mode, symbol, side, price, stop, reward, hold, valid, signal=None):
        """Nút cho một tín hiệu, hoặc None nếu chưa có API key Demo."""
        if mode not in self.markets:
            return None
        now = time.time()
        self.offers = {k: o for k, o in self.offers.items() if o["until"] > now}
        key = uuid.uuid4().hex[:12]
        self.offers[key] = {"mode": mode, "symbol": symbol, "side": side, "price": price, "stop": stop,
                            "reward": reward, "hold": hold, "until": now + valid, "signal": signal}
        return (f"{side} NGAY {symbol} (tiền ảo)", "open:" + key)

    def log(self, text):
        if self.journal:
            self.journal.event("nút bấm", text)

    def tap(self, data):
        action, _, key = data.partition(":")
        o = self.offers.get(key)
        self.log(f"{action} {o['side']} {o['symbol']} {o['mode']}" if o else f"{action} {key}")
        try:
            if action == "close":
                self.close(key)
            elif action in ("open", "yes", "no"):
                self.order(action, key)
        except TradeError as e:
            self.log(f"không thực hiện: {e}")
            self.say(f"KHÔNG THỰC HIỆN: {e}", [])

    def order(self, action, key):
        o = self.offers.pop(key, None)  # lấy ra khỏi danh sách nên bấm hai lần không đặt hai lệnh
        if action == "no":
            self.say("Đã huỷ, không có lệnh nào được đặt.", [])
            return
        if o is None or time.time() > o["until"]:
            raise TradeError("Nút này đã hết hạn hoặc đã dùng. Nhắn /signal để lấy tín hiệu mới")
        market = self.markets[o["mode"]]
        plan = market.plan(o["symbol"], o["side"], o["stop"], o["reward"])
        self.check_lock(o["mode"], plan["balance"] if o["mode"] == "FUTURES" else self.spot_total(plan["balance"]))
        moved = plan["price"] / o["price"] - 1
        if abs(moved) > o["stop"] / 4:
            raise TradeError(f"Giá đã đi {moved:+.1%} so với lúc có tín hiệu, bỏ lệnh này")
        if action == "open":
            self.offers[key] = {**o, "until": time.time() + 120}
            self.say(self.preview(o, plan), [("XÁC NHẬN", "yes:" + key), ("Huỷ", "no:" + key)])
            return
        done = market.open(o["symbol"], o["side"], o["stop"], o["reward"], plan)
        trade = {"id": key, "mode": o["mode"], "symbol": o["symbol"], "side": o["side"],
                 "opened": time.time(), "hold": o["hold"], "reminded": False,
                 "signal": o["signal"], "signal_price": o["price"], "value": plan["value"],
                 "leverage": plan["leverage"], "balance": plan["balance"], "risk_usdt": plan["loss"], **done}
        self.trades.append(trade)
        self.save()
        if self.journal:
            self.journal.opened(trade)
        text = (f"ĐÃ VÀO LỆNH (tiền ảo): {o['side']} {o['symbol']} {o['mode']}\n"
                f"  Giá khớp {money(done['entry'])}, khối lượng {done['qty']}\n"
                f"  CẮT LỖ {money(done['stop'])}, CHỐT LỜI {money(done['target'])}, đã đặt sẵn trên sàn")
        if done["liquidation"]:
            text += f"\n  Thanh lý {money(done['liquidation'])}"
        self.say(text, [("Đóng lệnh ngay", "close:" + key)])

    def month_loss(self, mode, balance):
        """(lãi/lỗ tháng này, % lỗ so với vốn đầu tháng, mức khóa %)."""
        pnl = self.journal.month_pnl(mode) if self.journal else 0
        start = balance - pnl
        return pnl, max(0, -pnl / start * 100) if start > 0 else 0, self.markets[mode].cfg["max_month_loss_percent"]

    def spot_total(self, free):
        """Vốn spot: tiền còn trống cộng số tiền đã bỏ vào các lệnh bot đang giữ."""
        return free + sum(t["value"] for t in self.trades if t["mode"] == "SPOT")

    def check_lock(self, mode, balance):
        pnl, loss, limit = self.month_loss(mode, balance)
        if limit and loss >= limit:
            raise TradeError(f"Đã lỗ {-pnl:,.2f} USDT ({loss:.1f}%) trong tháng này, chạm mức khóa {limit:g}%."
                             f" Nút đặt lệnh {mode} mở lại vào đầu tháng sau")

    def month_line(self, mode, balance):
        pnl, loss, limit = self.month_loss(mode, balance)
        lock = " -> ĐANG KHÓA nút đặt lệnh" if limit and loss >= limit else f" (khóa khi lỗ {limit:g}%)" if limit else ""
        return f"  Lãi/lỗ lệnh bot đã đóng tháng này: {pnl:+,.2f} USDT{lock}"

    def overview(self):
        """Số dư, vị thế và tổng rủi ro của tài khoản Demo."""
        if not self.markets:
            return "Chưa có API key Demo. Chạy setup-demo.bat trên máy tính, rồi mở lại start.bat."
        lines = ["TÀI KHOẢN DEMO (tiền ảo)"]
        for mode, show in (("FUTURES", self.futures_overview), ("SPOT", self.spot_overview)):
            lines.append(f"\n== {mode} ==")
            try:
                lines += show(self.markets[mode])
            except (TradeError, KeyError, ValueError) as e:
                lines.append(f"  Không đọc được: {e if isinstance(e, TradeError) else type(e).__name__}")
        return "\n".join(lines)

    def futures_overview(self, market):
        total, free = market.balance()
        held = market.positions()
        floating = sum(float(p.get("unRealizedProfit", 0)) for p in held.values())
        lines = [f"  Số dư {total:,.2f} USDT, còn trống {free:,.2f}",
                 f"  Lãi/lỗ đang chạy {floating:+,.2f} USDT", self.month_line("FUTURES", total),
                 f"  Vị thế đang mở: {len(held)}/{market.cfg['max_open']}"]
        try:
            stops = market.stops() if held else {}
        except TradeError as e:
            return lines + [f"  Không kiểm tra được cắt lỗ: {e}"] + [f"  - {s}" for s in held]
        risk, bare = 0.0, []
        for symbol, p in held.items():
            qty, mark = float(p["positionAmt"]), float(p["markPrice"])
            side = 1 if qty > 0 else -1
            lines.append(f"\n  {symbol} {'LONG' if side > 0 else 'SHORT'}, giá trị {abs(qty) * mark:,.0f} USDT,"
                         f" {float(p.get('unRealizedProfit', 0)):+,.2f} USDT\n"
                         f"    Vào {money(float(p['entryPrice']))}, hiện tại {money(mark)}")
            if symbol in stops:
                stop = max(stops[symbol]) if side > 0 else min(stops[symbol])
                loss = max(0, (mark - stop) * qty)
                risk += loss
                lines.append(f"    Cắt lỗ {money(stop)}, chạm thì giảm thêm {loss:,.2f} USDT so với bây giờ")
            else:
                bare.append(symbol)
                lines.append("    KHÔNG CÓ CẮT LỖ trên sàn")
        if held:
            lines.append(f"\n  Nếu mọi cắt lỗ cùng khớp: giảm khoảng {risk:,.2f} USDT ({risk / max(total, 1e-9):.1%} số dư)")
        if bare:
            lines.append(f"  CẢNH BÁO: {', '.join(bare)} chưa có cắt lỗ, nên con số trên chưa gồm rủi ro của lệnh này")
        return lines

    def spot_overview(self, market):
        free, locked = market.cash()
        held = [t for t in self.trades if t["mode"] == "SPOT"]
        lines = [f"  USDT còn trống {free:,.2f}" + (f", đang nằm trong lệnh chờ {locked:,.2f}" if locked else ""),
                 self.month_line("SPOT", self.spot_total(free)), f"  Lệnh bot đang giữ: {len(held)}"]
        for t in held:
            now = market.price(t["symbol"])
            lines.append(f"  - {t['symbol']}: mua {money(t['entry'])}, hiện tại {money(now)}"
                         f" ({now / t['entry'] - 1:+.1%}), cắt lỗ {money(t['stop'])}, chốt lời {money(t['target'])}")
        return lines

    def preview(self, o, p):
        lines = [f"XÁC NHẬN LỆNH (tiền ảo): {o['side']} {o['symbol']} {o['mode']}",
                 f"  Giá hiện tại {money(p['price'])}",
                 f"  CẮT LỖ {money(p['stop'])}, CHỐT LỜI {money(p['target'])}",
                 f"  Giá trị lệnh {p['value']:,.0f} USDT trên số dư {p['balance']:,.0f} USDT"]
        if o["mode"] == "FUTURES":
            lines += [f"  Ký quỹ cô lập {p['margin']:,.0f} USDT, đòn bẩy {p['leverage']}x",
                      f"  Thanh lý ước tính {money(max(p['liquidation'], 0))}, xa hơn cắt lỗ"]
        lines += [f"  Chạm cắt lỗ mất khoảng {p['loss']:,.1f} USDT ({p['loss'] / p['balance']:.1%} số dư)",
                  "Nút có hiệu lực 2 phút."]
        return "\n".join(lines)

    def close(self, key):
        trade = next((t for t in self.trades if t["id"] == key), None)
        if trade is None:
            raise TradeError("Lệnh này đã đóng rồi")
        market = self.markets[trade["mode"]]
        if market.is_open(trade):
            market.close(trade["symbol"], trade)
        self.finish(trade, "Đã đóng theo yêu cầu")

    def finish(self, trade, why):
        self.trades.remove(trade)
        self.save()
        try:
            pnl = self.markets[trade["mode"]].profit(trade)
            result = f"{pnl:+,.2f} USDT"
        except TradeError:
            pnl, result = None, "chưa lấy được, xem trên Binance Demo"
        if self.journal:
            self.journal.closed(trade["id"], pnl, why)
        self.say(f"LỆNH ĐÃ ĐÓNG (tiền ảo): {trade['side']} {trade['symbol']} {trade['mode']}\n"
                 f"  {why}. Lãi/lỗ: {result}", [])

    def check(self):
        """Báo khi lệnh chạm cắt lỗ/chốt lời, và nhắc khi quá thời hạn của tín hiệu."""
        for trade in list(self.trades):
            market = self.markets.get(trade["mode"])
            if market is None:
                continue
            try:
                if not market.is_open(trade):
                    if trade["mode"] == "FUTURES":
                        market.close(trade["symbol"])  # huỷ lệnh cắt lỗ/chốt lời còn sót
                    self.finish(trade, "Chạm cắt lỗ hoặc chốt lời, hoặc bạn đã tự đóng")
                elif not trade["reminded"] and time.time() - trade["opened"] > trade["hold"]:
                    trade["reminded"] = True
                    self.save()
                    self.say(f"{trade['side']} {trade['symbol']} {trade['mode']} đã quá thời hạn của tín hiệu."
                             " Nên đóng lệnh.", [("Đóng lệnh ngay", "close:" + trade["id"])])
            except TradeError as e:
                print(f"Không kiểm tra được lệnh {trade['symbol']}: {e}")
