"""Gộp các quy tắc của trader nổi tiếng thành MỘT kết luận kèm xác suất. Không gọi mạng.

Mỗi quy tắc bỏ phiếu +1 (tăng), -1 (giảm) hoặc 0. Xác suất KHÔNG lấy từ số phiếu mà
lấy từ lịch sử: những ngày có tổng phiếu giống hôm nay thì sau đó giá tăng bao nhiêu lần.
"""
import math

import numpy as np

from strategies import WARMUP, ema, hold_between, rolling

PRIOR = 10  # kéo xác suất về 50% khi còn ít mẫu
BUY, SELL = 0.55, 0.45


def turtle(h, l, c):
    """+1: đang trong lệnh mua kiểu Turtle, -1: phía bán, 0: đứng ngoài."""
    def prev(x, n, fn):
        out = np.full(len(x), np.nan)
        out[1:] = rolling(x, n, fn)[:-1]
        return out
    long = hold_between(c > prev(h, 20, np.max), c < prev(l, 10, np.min))
    short = hold_between(c < prev(l, 20, np.min), c > prev(h, 10, np.max))
    return long - short


def votes(h, l, c):
    d = np.diff(c, prepend=c[0])
    up, down = ema(np.maximum(d, 0), 1 / 14), ema(np.maximum(-d, 0), 1 / 14)
    rsi = 100 * up / np.maximum(up + down, 1e-300)
    macd = ema(c, 2 / 13) - ema(c, 2 / 27)
    tide = ema(c, 2 / (13 * 7 + 1))  # xấp xỉ EMA 13 tuần bằng nến ngày
    slope, mom = np.zeros(len(c)), np.zeros(len(c))
    slope[7:] = np.sign(tide[7:] - tide[:-7])
    mom[30:] = np.sign(c[30:] - c[:-30])
    side = lambda x: np.nan_to_num(np.sign(x))
    return {
        "Paul Tudor Jones: giá so với MA 200 ngày": side(c - rolling(c, 200, np.mean)),
        "Richard Dennis (Turtle): phá đỉnh/đáy 20 ngày": turtle(h, l, c),
        "Alexander Elder: hướng EMA 13 tuần": slope,
        "Giá so với MA 20 ngày": side(c - rolling(c, 20, np.mean)),
        "Đà giá 30 ngày": mom,
        "Gerald Appel: MACD": side(macd - ema(macd, 2 / 10)),
        "Welles Wilder: RSI quá bán/quá mua": np.where(rsi < 30, 1, np.where(rsi > 70, -1, 0)),
    }


def prob(k, n, days):
    """Các ngày liền nhau chồng lên nhau nên số mẫu độc lập chỉ khoảng n / days."""
    n_eff = n / days
    k_eff = k / days
    return (k_eff + PRIOR / 2) / (n_eff + PRIOR), n_eff


def horizon(score, c, days):
    up = c[days:] > c[:-days]  # up[t]: giá sau `days` ngày cao hơn ngày t
    sc = score[:len(up)]
    now = len(c) - 1

    def estimate(t):
        """Chỉ dùng các ngày mà kết quả đã biết tại thời điểm t."""
        s, u = sc[WARMUP:t - days + 1], up[WARMUP:t - days + 1]
        like = np.abs(s - score[t]) <= 1
        p, n = prob(u[like].sum(), like.sum(), days)
        return p, n, prob(u.sum(), len(u), days)[0]

    p, n, base = estimate(now)
    # Chấm điểm dự báo trong quá khứ (điểm Brier) so với chỉ đoán theo mức nền.
    gain, err = [], []
    for t in range(WARMUP + 365, len(up), days):
        q, _, b = estimate(t)
        gain.append((b - up[t]) ** 2 - (q - up[t]) ** 2)
        err.append((q - up[t]) ** 2)
    gain = np.array(gain)
    sd = gain.std(ddof=1) if len(gain) > 1 else 0
    z = float(gain.mean() / (sd / math.sqrt(len(gain)))) if sd > 0 else 0.0
    # Ngưỡng 1% một phía vì mỗi lần chạy kiểm tra nhiều coin và nhiều tầm nhìn.
    proven = z > 2.33 and float(np.mean(err)) < 0.25
    margin = 1.96 * math.sqrt(p * (1 - p) / (n + PRIOR))
    action = "MUA" if p >= BUY else "BÁN" if p <= SELL else "CHỜ"
    return {"days": days, "p": p, "lo": max(0, p - margin), "hi": min(1, p + margin),
            "n": n, "base": base, "proven": proven, "action": action}


def first_touch(h, l, c, atr, days, side, reward):
    """Thử vào lệnh ở mọi ngày trong quá khứ, thoát khi chạm cắt lỗ, chốt lời hoặc hết hạn.

    side=1 là mua, -1 là phía giảm. Cắt lỗ cách 2N, chốt lời cách 2N * reward. Nếu một
    nến chạm cả hai thì tính là lỗ. Trả về (kết quả 1/-1/0, lãi lỗ tính theo R).
    """
    n = len(c) - days
    risk = 2 * atr[:n]
    stop, target = c[:n] - side * risk, c[:n] + side * risk * reward
    result, open_ = np.zeros(n), np.ones(n, bool)
    for j in range(1, days + 1):
        hi, lo = h[j:j + n], l[j:j + n]
        lost = open_ & ((lo <= stop) if side > 0 else (hi >= stop))
        won = open_ & ~lost & ((hi >= target) if side > 0 else (lo <= target))
        result[lost], result[won] = -1, 1
        open_ &= ~(lost | won)
    r = np.where(result > 0, reward, np.where(result < 0, -1, side * (c[days:] - c[:n]) / risk))
    return result, r


def trade_plan(h, l, c, atr, score, days, side, reward, cost):
    result, r = first_touch(h, l, c, atr, days, side, reward)
    like = np.abs(score[WARMUP:len(r)] - score[-1]) <= 1
    result, r = result[WARMUP:][like], r[WARMUP:][like]
    n = len(r) / days
    risk = 2 * atr[-1]
    # Kéo kỳ vọng về 0 khi ít mẫu, rồi trừ phí hai chiều.
    edge = (r.mean() * n / (n + PRIOR) if len(r) else 0.0) - 2 * cost * c[-1] / risk
    return {"stop": float(c[-1] - side * risk), "target": float(c[-1] + side * risk * reward),
            "risk": float(risk / c[-1]), "reward": reward, "n": n, "ev": float(edge),
            "p_target": float((result > 0).mean()) if len(r) else 0.0,
            "p_stop": float((result < 0).mean()) if len(r) else 0.0}


def signal(h, l, c, horizons=(1, 7, 30), main=7, reward=1.5, cost=0.0015,
           short=False):
    h, l, c = (np.asarray(v, dtype=float) for v in (h, l, c))
    if len(c) < WARMUP + 365 + 10 * max(horizons):
        raise ValueError(f"Cần ít nhất {WARMUP + 365 + 10 * max(horizons)} nến ngày,"
                         f" chỉ có {len(c)}")
    v = votes(h, l, c)
    score = sum(v.values())
    true_range = np.maximum(h[1:], c[:-1]) - np.minimum(l[1:], c[:-1])
    atr = ema(np.concatenate([[h[0] - l[0]], true_range]), 1 / 20)
    rows = [horizon(score, c, d) for d in sorted({*horizons, main})]
    chosen = next(r for r in rows if r["days"] == main)
    action, plan, why = chosen["action"], None, "không bên nào đủ lệch"
    if action != "CHỜ":
        plan = trade_plan(h, l, c, atr, score, main, 1 if action == "MUA" else -1, reward, cost)
        if (action == "MUA" or short) and plan["ev"] <= 0:
            action, why = "CHỜ", f"nghiêng {action.lower()} nhưng kỳ vọng sau phí âm ({plan['ev']:+.2f}R)"
        elif (action == "MUA" or short) and plan["risk"] > 0.4:
            action, why = "CHỜ", "biến động quá lớn, không đặt được mức cắt lỗ hợp lý"
    return {"price": float(c[-1]), "score": int(score[-1]), "action": action,
            "why": why, "plan": plan,
            "votes": {k: int(x[-1]) for k, x in v.items()}, "rows": rows,
            "main": chosen}
