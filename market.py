"""Thu thập các yếu tố ĐANG THỬ: ADX, nến ngày, funding, open interest, khối lượng, hướng BTC, AI chấm bài đăng.

Chỉ ghi vào nhật ký để đánh giá sau. Không được dùng để ra tín hiệu.
"""
import time

import numpy as np
import requests

from strategies import ema

URL = "https://fapi.binance.com"  # dữ liệu công khai của sàn thật, không cần API key
FIELDS = {"funding": "Funding rate", "oi_change": "Open interest đổi trong 24 giờ",
          "long_short": "Tỷ lệ tài khoản Long/Short", "volume_ratio": "Khối lượng so với trung bình 20 nến",
          "taker_buy": "Tỷ lệ mua chủ động", "btc_change": "BTC đổi trong nến gần nhất",
          "btc_score": "Tổng phiếu kỹ thuật của BTC", "adx": "ADX (độ mạnh xu hướng)",
          "daily_score": "Tổng phiếu trên nến ngày (cho futures)",
          "ai_mood": "AI chấm bài đăng 24 giờ qua"}
# Các yếu tố đo độ mạnh, không có hướng: phải hỏi "phiếu kỹ thuật có đúng hơn không",
# chứ không phải "giá có hay tăng hơn không".
STRENGTH = {"adx", "volume_ratio", "oi_change"}
# Các yếu tố có dấu và thường bằng 0 hoặc trống: so nhóm dương với nhóm âm, trên toàn bộ nhật ký.
SIGNED = {"ai_mood"}


def adx(h, l, c, n=14):
    """ADX của Welles Wilder. Thường coi trên 25 là có xu hướng, dưới 20 là đi ngang."""
    up, down = np.diff(h), -np.diff(l)
    plus = np.where((up > down) & (up > 0), up, 0.0)
    minus = np.where((down > up) & (down > 0), down, 0.0)
    true_range = np.maximum(h[1:], c[:-1]) - np.minimum(l[1:], c[:-1])
    span = np.maximum(ema(true_range, 1 / n), 1e-300)
    p, m = ema(plus, 1 / n) / span, ema(minus, 1 / n) / span
    return float(100 * ema(np.abs(p - m) / np.maximum(p + m, 1e-300), 1 / n)[-1])


def candle_features(k):
    """Từ nến đã có sẵn: khối lượng nến cuối so với 20 nến trước, và tỷ lệ mua chủ động."""
    volume = [float(row[5]) for row in k[-21:]]
    usual = sum(volume[:-1]) / max(len(volume) - 1, 1)
    last = k[-1]
    h, l, c = (np.array([float(row[i]) for row in k[-300:]]) for i in (2, 3, 4))
    return {"adx": adx(h, l, c), "volume_ratio": volume[-1] / usual if usual > 0 else None,
            "taker_buy": float(last[9]) / volume[-1] if len(last) > 9 and volume[-1] > 0 else None,
            "change": float(k[-1][4]) / float(k[-2][4]) - 1}


class FuturesData:
    def __init__(self):
        self.cache, self.pause = {}, 0

    def ask(self, path, **params):
        res = requests.get(URL + path, params=params, timeout=8)
        res.raise_for_status()
        return res.json()

    def read(self, symbol):
        """Trả về các giá trị lấy được. Lỗi thì nghỉ một giờ để không làm chậm bot."""
        kept = self.cache.get(symbol)
        if kept and time.time() - kept[0] < 600:
            return kept[1]
        if time.time() < self.pause:
            return {}
        try:
            funding = float(self.ask("/fapi/v1/premiumIndex", symbol=symbol)["lastFundingRate"])
            oi = [float(r["sumOpenInterest"]) for r in
                  self.ask("/futures/data/openInterestHist", symbol=symbol, period="4h", limit=7)]
            ratio = self.ask("/futures/data/globalLongShortAccountRatio", symbol=symbol, period="4h", limit=1)
            data = {"funding": funding,
                    "oi_change": oi[-1] / oi[0] - 1 if len(oi) == 7 and oi[0] > 0 else None,
                    "long_short": float(ratio[-1]["longShortRatio"]) if ratio else None}
        except (requests.RequestException, ValueError, KeyError, TypeError) as e:
            self.pause = time.time() + 3600
            code = getattr(getattr(e, "response", None), "status_code", None)
            reason = "bị chặn ở khu vực này" if code in (403, 451) else f"lỗi {code or type(e).__name__}"
            print(f"Chưa lấy được funding/open interest ({reason}), thử lại sau 1 giờ. Tín hiệu không bị ảnh hưởng.")
            return {}
        self.cache[symbol] = (time.time(), data)
        return data
