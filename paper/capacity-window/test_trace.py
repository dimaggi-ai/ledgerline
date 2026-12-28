import unittest
from score_trace import predict, score, weekly


class TraceTests(unittest.TestCase):
    def setUp(self):
        self.days = {d: 1.0 for d in range(182) if d != 172}
        self.weeks = weekly(self.days)

    def test_gap_is_not_zero_or_compressed(self):
        self.assertNotIn(24, self.weeks)
        self.assertEqual(self.weeks[25], 7)
        for h in (1, 4, 13):
            result = score(self.weeks, h)
            self.assertNotIn(24-h, result['origins'])
            self.assertEqual(result['pairs'], {1: 16, 4: 14, 13: 5}[h])
            self.assertEqual(result['scores']['trend']['wape_pct'], 0)

    def test_coverage_and_invalid_hours(self):
        for change in ({172: 1}, {5: -1}, {6: float('nan')}):
            with self.assertRaises(ValueError):
                weekly({**self.days, **change})

    def test_target_only_enters_error(self):
        weeks = {i: 10 for i in range(8)}
        self.assertEqual(predict(list(weeks.values()), 1)['persistence'], 10)
        result = score({**weeks, 8: 20}, 1)
        self.assertEqual(result['scores']['persistence']['bias_pct'], -50)
        self.assertEqual(result['scores']['trend']['wape_pct'], 50)

    def test_growth_on_exact_log_line(self):
        import math
        from ledgerline.capacity_window.study import host_shape
        history = [math.exp(i/100) for i in range(8)]
        for h in (1, 4, 13):
            out = predict(history, h)
            self.assertAlmostEqual(out['level'], history[-1])
            self.assertAlmostEqual(out['trend'], history[-1]*math.exp(.09*(1-.9**h)))
            expected = history[-1]*math.exp(.09*(1-.9**39)*h/39)
            self.assertAlmostEqual(out['generator'], expected*host_shape('inference_mixed')[1, h-1])

    def test_missing_week_never_used_in_history(self):
        for h in (1, 4, 13):
            result = score(self.weeks, h)
            self.assertEqual(result['origins'], [i for i in range(7, 24) if i+h in self.weeks])

    def test_published_tables(self):
        import json
        from pathlib import Path
        root = Path(__file__).parent
        obs = json.loads((root / 'observed.json').read_text())
        self.assertEqual(len(obs['footer_and_columns_sha256']), 61)
        self.assertEqual(obs['rows'], 145083117)
        series = weekly({int(k): v for k,v in obs['daily'].items()})
        expected = json.loads((root / 'scores.json').read_text())
        self.assertEqual({str(i): v for i,v in series.items()}, expected['weekly_gpu_hours'])
        text = (root / 'README.md').read_text()
        for h in (1, 4, 13):
            row = score(series, h)
            self.assertEqual(row, expected['by_horizon'][str(h)])
            for name, item in row['scores'].items():
                wins = '—' if name == 'persistence' else item['wins']
                cell = f"{item['wape_pct']:.2f}% / {item['bias_pct']:+.2f}% / {wins}"
                self.assertIn(cell, text.replace('**', ''))

    def test_sensitivity_and_plain_host(self):
        import math
        from score_trace import excluded
        from ledgerline.capacity_window.study import host_shape
        counts = {str(i): 100 for i in self.days}
        counts['40'] = 49
        counts['80'] = 50
        data = {'daily_rows': counts, 'rows': sum(counts.values()), 'violations': {'90': 1}}
        self.assertEqual(excluded(data), [0, 40, 90, 181])
        self.assertIsNone(score({}, 13)['scores'])
        h = 4
        out = predict([math.exp(i/100) for i in range(8)], h)
        self.assertAlmostEqual(out['plain_host'], math.exp(.11)*host_shape('inference_mixed')[1, h-1])

    def test_published_sensitivity(self):
        import json
        from pathlib import Path
        from score_trace import excluded
        root = Path(__file__).parent
        obs = json.loads((root / 'observed.json').read_text())
        series = weekly({int(k): v for k,v in obs['daily'].items()})
        expected = json.loads((root / 'scores.json').read_text())
        self.assertEqual(excluded(obs), expected['excluded_days_sensitivity'])
        clean = {i:v for i,v in series.items() if i not in {d//7 for d in excluded(obs)}}
        for h in (1, 4, 13):
            self.assertEqual(score(clean, h), expected['sensitivity'][str(h)])
