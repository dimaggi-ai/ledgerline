"""Rolling forecasts against observed allocations. See PLAN.md for scope."""
import json
import math
from statistics import median
from pathlib import Path
import sys

from ledgerline.capacity_window.forecast import fit_baseline
from ledgerline.capacity_window.study import host_shape


def weekly(daily):
    if set(daily) != set(range(182)) - {172}:
        raise ValueError("unexpected day coverage")
    if any(not math.isfinite(v) or v < 0 for v in daily.values()):
        raise ValueError("invalid allocation")
    return {i: math.fsum(daily[d] for d in range(7*i, 7*i+7))
            for i in range(26) if all(d in daily for d in range(7*i, 7*i+7))}


def reach(h):
    return sum(0.9**i for i in range(1, h+1))


def predict(history, h):
    fit = fit_baseline(history, window=8, recent=4)
    shape = host_shape('inference_mixed')[1, h-1]
    return {
        'persistence': history[-1],
        'trend': fit.level * math.exp(fit.growth * reach(h)),
        'generator': fit.level * math.exp(fit.growth * h * reach(39)/39) * shape,
        'plain_host': fit.level * math.exp(fit.growth * h) * shape,
        'level': fit.level,
    }


def score(series, h):
    pairs = []
    for origin in sorted(series):
        history = [series.get(i, 0) for i in range(origin-7, origin+1)]
        if min(history) <= 0 or origin+h not in series:
            continue
        pairs.append((origin, series[origin+h], predict(history, h)))
    total = math.fsum(y for _, y, _ in pairs)
    if not pairs:
        return {'pairs': 0, 'origins': [], 'scores': None}
    if total <= 0:
        raise ValueError('undefined WAPE')
    results = {}
    for name in pairs[0][2]:
        errors = [p[name]-y for _, y, p in pairs]
        results[name] = {
            'wape_pct': round(100*math.fsum(map(abs, errors))/total, 6),
            'bias_pct': round(100*math.fsum(errors)/total, 6),
            'wins': sum(int(abs(p[name]-y) < abs(p['persistence']-y)) for _, y, p in pairs),
        }
    return {'pairs': len(pairs), 'origins': [i for i, _, _ in pairs], 'scores': results}


def excluded(data):
    counts = {int(k): v for k,v in data['daily_rows'].items()}
    if set(counts) != set(range(182)) - {172} or sum(counts.values()) != data['rows']:
        raise ValueError('row coverage')
    drop = {0, 181} | set(map(int, data['violations']))
    for day, n in counts.items():
        nearby = [m for d,m in counts.items() if 0 < abs(day-d) <= 3]
        if n < median(nearby)/2:
            drop.add(day)
    return sorted(drop)


if __name__ == '__main__':
    data = json.loads(Path(sys.argv[1]).read_text())
    series = weekly({int(k): v for k, v in data['daily'].items()})
    drop = excluded(data)
    clean = {k:v for k,v in series.items() if k not in {d//7 for d in drop}}
    print(json.dumps({'class': 'DERIVED', 'weekly_gpu_hours': series,
                      'excluded_days_sensitivity': drop,
                      'sensitivity': {h: score(clean, h) for h in (1, 4, 13)},
                      'by_horizon': {h: score(series, h) for h in (1, 4, 13)}}, indent=2))
