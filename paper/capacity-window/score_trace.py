"""Rolling forecasts against observed allocations. See PLAN.md for scope."""
import json
import math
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


if __name__ == '__main__':
    data = json.loads(Path(sys.argv[1]).read_text())
    series = weekly({int(k): v for k, v in data['daily'].items()})
    print(json.dumps({'class': 'DERIVED', 'weekly_gpu_hours': series,
                      'by_horizon': {h: score(series, h) for h in (1, 4, 13)}}, indent=2))
