"""Phân tích chu kỳ và xác suất. Chỉ dùng toán, không gọi mạng."""
import math

import numpy as np


def periodogram(r, min_period=4, max_period=None):
    """Trả về (chu kỳ tính bằng số nến, công suất / công suất trung bình)."""
    n = len(r)
    max_period = max_period or n / 8  # cần ít nhất 8 vòng lặp trong dữ liệu
    x = (r - r.mean()) * np.hanning(n)
    power = np.abs(np.fft.rfft(x)) ** 2
    freq = np.fft.rfftfreq(n)
    keep = (freq >= 1 / max_period) & (freq <= 1 / min_period)
    p = power[keep]
    return 1 / freq[keep], p / max(p.mean(), 1e-300)


def dominant_cycle(r, sims=500, seed=0):
    """Chu kỳ mạnh nhất và p-value.

    Giả thuyết không: lợi suất không có chu kỳ. Mô phỏng bằng cách đảo dấu ngẫu
    nhiên từng nến, nhờ đó giữ nguyên các giai đoạn biến động mạnh/yếu. So đỉnh
    CAO NHẤT với đỉnh cao nhất nên đã tính đến việc dò nhiều chu kỳ cùng lúc.
    """
    rng = np.random.default_rng(seed)
    periods, power = periodogram(r)
    i = int(power.argmax())
    centered = r - r.mean()
    null = [
        periodogram(centered * rng.choice([-1.0, 1.0], len(r)))[1].max()
        for _ in range(sims)
    ]
    p = (1 + sum(v >= power[i] for v in null)) / (sims + 1)
    return float(periods[i]), float(power[i]), p


def cycle_forecast(train, horizon):
    """Khớp sóng sin của chu kỳ mạnh nhất, trả về tổng lợi suất dự báo."""
    periods, power = periodogram(train)
    w = 2 * math.pi / periods[power.argmax()]
    t = np.arange(len(train))
    design = np.column_stack([np.sin(w * t), np.cos(w * t)])
    coef, *_ = np.linalg.lstsq(design, train - train.mean(), rcond=None)
    f = np.arange(len(train), len(train) + horizon)
    return float((coef[0] * np.sin(w * f) + coef[1] * np.cos(w * f)).sum())


def binom_p_two_sided(k, n):
    """p-value hai phía của k/n so với 50%."""
    if n == 0:
        return 1.0
    logs = [math.lgamma(n + 1) - math.lgamma(i + 1) - math.lgamma(n - i + 1)
            - n * math.log(2) for i in range(max(k, n - k), n + 1)]
    return min(1.0, 2 * sum(math.exp(v) for v in logs))


def beta_interval(k, n, seed=0):
    """Xác suất hậu nghiệm (tiên nghiệm đều) và khoảng tin cậy 95%."""
    draws = np.random.default_rng(seed).beta(k + 1, n - k + 1, 20000)
    lo, hi = np.quantile(draws, [0.025, 0.975])
    return (k + 1) / (n + 2), float(lo), float(hi)


def walk_forward(r, train, horizon):
    """Kiểm tra trên dữ liệu chưa thấy: mỗi lần chỉ dùng quá khứ để đoán tương lai.

    Trả về mảng (dự báo tăng?, thực tế tăng?); các đoạn không chồng lên nhau.
    """
    rows = []
    for s in range(train, len(r) - horizon + 1, horizon):
        actual = r[s:s + horizon].sum()
        if actual != 0:
            rows.append((cycle_forecast(r[s - train:s], horizon) > 0, actual > 0))
    return np.array(rows, dtype=bool).reshape(-1, 2)


def bootstrap_paths(r, horizon, paths=5000, block=6, seed=0):
    """Giả lập đường giá từ các khối lợi suất lịch sử, chỉnh theo biến động gần đây.

    Đã bỏ xu hướng trung bình, vì xu hướng quá khứ không đáng tin để ngoại suy.
    """
    rng = np.random.default_rng(seed)
    x = r - r.mean()
    x = x * (x[-min(100, len(x)):].std() / max(x.std(), 1e-12))
    blocks = math.ceil(horizon / block)
    starts = rng.integers(0, len(x) - block + 1, (paths, blocks))
    idx = (starts[..., None] + np.arange(block)).reshape(paths, -1)[:, :horizon]
    return np.cumsum(x[idx], axis=1)


def analyze(closes, horizon=24, train=500, touch_pct=3.0, sims=500):
    closes = np.asarray(closes, dtype=float)
    r = np.diff(np.log(closes))
    if len(r) < train + 30 * horizon:
        raise ValueError(f"Cần ít nhất {train + 30 * horizon + 1} nến, chỉ có {len(closes)}")

    period, strength, p_cycle = dominant_cycle(r, sims)
    wf = walk_forward(r, train, horizon)
    hits, n = int((wf[:, 0] == wf[:, 1]).sum()), len(wf)
    signal_up = cycle_forecast(r[-train:], horizon) > 0
    same = wf[wf[:, 0] == signal_up]
    p_up, lo, hi = beta_interval(int(same[:, 1].sum()), len(same))
    paths = bootstrap_paths(r, horizon)
    q = np.quantile(paths[:, -1], [0.05, 0.5, 0.95])
    p_hit = binom_p_two_sided(hits, n)
    return {
        "price": float(closes[-1]), "period": period, "strength": strength,
        "p_cycle": p_cycle, "signal_up": bool(signal_up),
        "hits": hits, "tests": n, "p_hit": p_hit,
        "p_up": p_up, "p_up_lo": lo, "p_up_hi": hi, "n_same": len(same),
        "base_up": float(wf[:, 1].mean()),
        "range": [float(closes[-1] * math.exp(v)) for v in q],
        "touch_up": float((paths.max(1) >= math.log(1 + touch_pct / 100)).mean()),
        "touch_down": float((paths.min(1) <= math.log(1 - touch_pct / 100)).mean()),
        # Chỉ coi là có tín hiệu khi qua CẢ hai kiểm định và đoán đúng hơn 50%.
        "edge": p_cycle < 0.05 and p_hit < 0.05 and hits * 2 > n,
    }
