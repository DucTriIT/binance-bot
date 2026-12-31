"""So sánh các thuật toán mua/bán phổ biến trên nến ngày. Không gọi mạng.

Mỗi thuật toán trả về mảng vị thế: 1 = giữ coin, 0 = giữ USDT. Vị thế ở nến t chỉ
dùng dữ liệu đến hết nến t, và chỉ hưởng lợi suất từ nến t+1. Tham số là các giá trị
kinh điển, cố ý không dò tìm bộ số đẹp nhất để tránh khớp quá mức vào quá khứ.
"""
import numpy as np

from cycles import cycle_forecast

WARMUP = 200  # mọi thuật toán bắt đầu tính điểm từ cùng một nến


def rolling(x, n, fn):
    out = np.full(len(x), np.nan)
    out[n - 1:] = fn(np.lib.stride_tricks.sliding_window_view(x, n), axis=1)
    return out


def ema(x, alpha):
    out = np.empty(len(x))
    out[0] = x[0]
    for i in range(1, len(x)):
        out[i] = out[i - 1] + alpha * (x[i] - out[i - 1])
    return out


def hold_between(enter, leave):
    """Mua khi có tín hiệu vào, giữ đến khi có tín hiệu ra."""
    out, on = np.zeros(len(enter)), False
    for i in range(len(enter)):
        on = not leave[i] if on else bool(enter[i])
        out[i] = on
    return out


def ma_cross(o, h, l, c):
    return (rolling(c, 50, np.mean) > rolling(c, 200, np.mean)).astype(float)


def momentum(o, h, l, c):
    out = np.zeros(len(c))
    out[30:] = c[30:] > c[:-30]
    return out


def donchian(o, h, l, c):
    top, low = np.full(len(c), np.nan), np.full(len(c), np.nan)
    top[1:] = rolling(h, 20, np.max)[:-1]
    low[1:] = rolling(l, 10, np.min)[:-1]
    return hold_between(c > top, c < low)


def macd(o, h, l, c):
    line = ema(c, 2 / 13) - ema(c, 2 / 27)
    return (line > ema(line, 2 / 10)).astype(float)


def rsi_reversal(o, h, l, c):
    d = np.diff(c, prepend=c[0])
    up, down = ema(np.maximum(d, 0), 1 / 14), ema(np.maximum(-d, 0), 1 / 14)
    rsi = 100 * up / np.maximum(up + down, 1e-300)
    return hold_between(rsi < 30, rsi > 50)


def bollinger(o, h, l, c):
    mid, sd = rolling(c, 20, np.mean), rolling(c, 20, np.std)
    return hold_between(c < mid - 2 * sd, c > mid)


def candles(o, h, l, c):
    """Nến nhấn chìm tăng hoặc nến búa sau 5 nến giảm, giữ 5 nến."""
    body = np.abs(c - o)
    engulf, falling = np.zeros(len(c), bool), np.zeros(len(c), bool)
    engulf[1:] = (c[:-1] < o[:-1]) & (c[1:] > o[1:]) & (c[1:] >= o[:-1]) & (o[1:] <= c[:-1])
    falling[5:] = c[4:-1] < c[:-5]
    hammer = ((np.minimum(o, c) - l >= 2 * body) & (h - np.maximum(o, c) <= body) & (body > 0))
    hit = (engulf | hammer) & falling
    out = np.zeros(len(c))
    for i in np.flatnonzero(hit):
        out[i:i + 5] = 1
    return out


def fourier(o, h, l, c):
    r, out = np.diff(np.log(c)), np.zeros(len(c))
    for i in range(WARMUP, len(c)):
        out[i] = cycle_forecast(r[max(0, i - 365):i], 1) > 0
    return out


def weekday(o, h, l, c):
    """Giữ qua ngày mai nếu thứ đó trong tuần có lợi suất trung bình dương 1 năm qua."""
    r, out = np.diff(np.log(c), prepend=np.log(c[0])), np.zeros(len(c))
    for i in range(WARMUP, len(c)):
        past = np.arange(i - 6, max(0, i - 364), -7)  # cùng thứ với ngày i+1
        out[i] = r[past].mean() > 0
    return out


STRATEGIES = {
    "MA 50/200": ma_cross,
    "Đà giá 30 ngày": momentum,
    "Phá đỉnh Donchian": donchian,
    "MACD": macd,
    "RSI bắt đáy": rsi_reversal,
    "Bollinger bắt đáy": bollinger,
    "Mẫu hình nến": candles,
    "Chu kỳ Fourier": fourier,
    "Chu kỳ thứ/tuần": weekday,
}


def stats(net):
    equity = np.concatenate([[1.0], np.cumprod(1 + net)])
    drawdown = (equity / np.maximum.accumulate(equity) - 1).min()
    return {"cagr": float(equity[-1] ** (365 / len(net)) - 1), "maxdd": float(drawdown)}


def timing(pos, r):
    """Lợi suất thêm được nhờ chọn thời điểm, so với giữ cùng tỷ lệ vốn mọi lúc."""
    return float((pos * r).mean() - pos.mean() * r.mean())


def compare(o, h, l, c, cost=0.0015, sims=2000, seed=0):
    """cost là phí + trượt giá cho mỗi lần mua hoặc bán."""
    o, h, l, c = (np.asarray(v, dtype=float) for v in (o, h, l, c))
    if len(c) < WARMUP + 365:
        raise ValueError(f"Cần ít nhất {WARMUP + 365} nến ngày, chỉ có {len(c)}")
    r = (c[1:] / c[:-1] - 1)[WARMUP:]
    full = {name: fn(o, h, l, c) for name, fn in STRATEGIES.items()}
    P = np.array([p[WARMUP:-1] for p in full.values()])

    # Kiểm định: xoay lệch tín hiệu so với giá. Cách này giữ nguyên số lệnh và thời
    # gian nắm giữ, chỉ phá việc chọn đúng thời điểm. Lấy giá trị LỚN NHẤT trong cả
    # nhóm để bù cho việc thử nhiều thuật toán cùng lúc.
    n = len(r)
    shifts = np.random.default_rng(seed).integers(20, n - 20, sims)
    null = np.array([P @ np.roll(r, s) for s in shifts]) / n
    mean, sd = null.mean(0), np.maximum(null.std(0), 1e-12)
    best_null = ((null - mean) / sd).max(1)
    z = (P @ r / n - mean) / sd

    rows = []
    for i, name in enumerate(full):
        pos = P[i]
        net = pos * r - np.abs(np.diff(pos, prepend=0)) * cost
        half = n // 2
        p = float((1 + (best_null >= z[i]).sum()) / (sims + 1)) if pos.std() > 0 else 1.0
        steady = timing(pos[:half], r[:half]) > 0 and timing(pos[half:], r[half:]) > 0
        s = stats(net)
        rows.append({"name": name, **s, "p": p, "held": float(pos.mean()),
                     "trades": int((np.diff(pos, prepend=0) > 0).sum()),
                     "now": bool(full[name][-1]),
                     "pass": p < 0.05 and steady and s["cagr"] > 0})
    return {"days": n, "hold": stats(r), "rows": rows}
