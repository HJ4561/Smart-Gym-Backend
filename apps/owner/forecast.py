"""
Forecasts for the owner dashboard: plain, explainable statistics (no machine learning — one gym's
history is too short for it to do better, and the owner can see why a number is what it is).

  ≥ 24 months of history → "seasonal": last year's monthly pattern (each month's share of the year)
                            applied to last year's total × the year-on-year growth (whole years, kept
                            between ×0.67 and ×1.5). Two full years are needed so a gym's first months —
                            when it was still filling up — aren't mistaken for the season.
  3–23 months            → "trend": a straight line through the recent months, flattening out over time
                            (damped), so a few good months don't promise endless growth.
  < 3 months             → "too_little": the average so far, with a wide range.

Every value comes with a likely range (about 80%: low–high) from how far the method missed on the
history it was built from; it is never narrower than ±15%.
"""
from statistics import mean, pstdev

Z80 = 1.28          # ~80% of months land inside the range
MIN_SPREAD = 0.15   # never claim better than ±15%
DAMPING = 0.8


def _clamp(x, lo, hi):
    return max(lo, min(hi, x))


def forecast(history, horizon=13):
    """
    history: complete months, oldest → newest. Returns (method, [(value, low, high)] * horizon) where
    index 0 is the month after the last one in history (the current, unfinished month).
    """
    h = [float(v or 0) for v in history]
    while h and h[0] == 0:              # before this activity began
        h.pop(0)
    n = len(h)
    if n < 3:
        avg = mean(h) if h else 0.0
        spread = avg * 0.5
        return 'too_little', [(avg, max(0.0, avg - spread), avg + spread)] * horizon

    if n >= 24:
        last, before = h[-12:], h[-24:-12]
        growth = _clamp(sum(last) / sum(before), 0.67, 1.5) if sum(before) > 0 else 1.0
        avg = mean(last)
        index = [v / avg if avg else 1.0 for v in last]          # this month vs an average month
        preds = [avg * growth * index[i % 12] for i in range(horizon)]
        resid = [h[i] - h[i - 12] * growth for i in range(n - 12, n)]
        method = 'seasonal'
    else:
        w = h[-12:]
        m = len(w)
        xs = list(range(m))
        xm, ym = mean(xs), mean(w)
        sxx = sum((x - xm) ** 2 for x in xs)
        slope = sum((x - xm) * (y - ym) for x, y in zip(xs, w)) / sxx if sxx else 0.0
        level = ym + slope * (m - 1 - xm)          # the fitted value of the last month
        preds, step = [], 0.0
        for i in range(horizon):
            step += DAMPING ** (i + 1)
            preds.append(level + slope * step)
        resid = [y - (ym + slope * (x - xm)) for x, y in zip(xs, w)]
        method = 'trend'

    sigma = pstdev(resid) if len(resid) > 1 else 0.0
    out = []
    for p in preds:
        p = max(0.0, p)
        spread = max(Z80 * sigma, MIN_SPREAD * p)
        out.append((p, max(0.0, p - spread), p + spread))
    return method, out


def total(points):
    """Sum of monthly forecasts. The range adds up too: when a forecast is off, it is usually off the same
    way every month (the level was misjudged), so the months' errors don't cancel out."""
    value = sum(p[0] for p in points)
    half = sum((p[2] - p[1]) / 2 for p in points)
    return value, max(0.0, value - half), value + half
