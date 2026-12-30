"""Repository CI guardrail self-check and anti-regression tests (DG001-DG011)."""

from __future__ import annotations

import itertools
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import ci_guardrails as cg  # noqa: E402


class TestCIGuardrails(unittest.TestCase):
    def test_live_repository_has_zero_guardrail_violations(self) -> None:
        violations = cg.check_repository(
            ROOT,
            source_dirs=('src', 'tools'),
            typed_dirs=('src',),
        )
        self.assertEqual(violations, [], f"Guardrail violations: {violations}")

    def assertRule(self, rule: str, source: str, expected: bool) -> None:
        violations = cg.check_python_source("src/example.py", source, rules=(rule,))
        self.assertEqual([v.rule for v in violations], [rule] if expected else [], source)

    def test_thresholds_distinguish_a_fraction_metric_from_exact_currency(self) -> None:
        self.assertRule("DG004", "def f(x): return abs(exact(x)) > Fraction(1, 100)", False)
        for value in ("x", "fraction", "r['fraction']", "impact", "pnl", "exact(x) - unsafe"):
            with self.subTest(value=value):
                self.assertRule("DG004", f"def f(): return abs({value}) > Fraction(1, 100)", True)
        self.assertRule("DG004", "def f(): return x is not None and abs(x) > limit", True)

    def test_exact_values_must_still_be_bound_at_the_comparison(self) -> None:
        for statements, forbidden in (
            ("pnl = exact(x)", False),
            ("pnl = x\n    pnl = exact(y)", False),
            ("pnl = exact(x)\n    pnl = y", True),
            ("pnl = exact(x)\n    pnl += y", True),
            ("if x: pnl = exact(x)", True),
            ("pnl = exact(x)\n    if x: pnl = y", True),
        ):
            with self.subTest(statements=statements):
                source = f"def t(x, y, pnl):\n    {statements}\n    return abs(pnl) > Fraction(1, 100)"
                self.assertRule("DG004", source, forbidden)

    def test_finite_guard_must_be_executable_and_precede_the_comparison(self) -> None:
        for statement, forbidden in (
            ("# isfinite validation missing", True),
            ('"math.isfinite(pnl)"', True),
            ("math.isfinite(pnl)", True),
            ("if not math.isfinite(other): raise ValueError", True),
            ("if not math.isfinite(pnl): raise ValueError\n    pnl = other", True),
            ("def unrelated(): return math.isfinite(pnl)", True),
            ("if not math.isfinite(pnl): raise ValueError", False),
            ("_require_finite(pnl)", False),
        ):
            with self.subTest(statement=statement):
                self.assertRule("DG004", f"def t(pnl, other):\n    {statement}\n    return abs(pnl) > 0", forbidden)
        self.assertRule("DG004", "def t(pnl): return abs(pnl) > 0 or not math.isfinite(pnl)", True)

    def test_unpacking_copies_the_mapping_but_not_nested_mutables(self) -> None:
        for value, escapes in [('("count", True)', False), ('1', False), ('[]', True), ('({},)', True)]:
            with self.subTest(value=value):
                source = f'SHARED = {{"field": {value}}}\ndef f(): return '
                self.assertRule("DG005", source + '{**SHARED}', escapes)
                self.assertRule("DG005", source + '{"field": SHARED}', True)
                self.assertRule("DG005", source + 'SHARED', True)

        for write in ("SHARED['field'] = []", "SHARED.update(field=[])", "SHARED = {'field': []}"):
            self.assertRule("DG005", f"SHARED = {{}}\n{write}\ndef f(): return {{**SHARED}}", True)

    def test_fabric_contract_checks_require_calls_and_distinguish_consumers(self) -> None:
        offer = "def qualify_offer(offer: CapacityOffer, req: WorkloadRequirement): "
        self.assertRule("DG008", offer + "return offer.fabric_qualified is True", False)
        self.assertRule("DG008", offer + "return True", True)
        self.assertRule("DG008", offer + 'return {"fabric_qualified": offer.fabric_qualified is True}', True)
        self.assertRule("DG008", offer + "return bool(offer.fabric_qualified)", True)
        island = "def qualify(job: Job, islands: Sequence[Island]): "
        checks = "return _island_checks(job, islands) + _site_checks(job)"
        self.assertRule("DG008", island + checks, False)
        self.assertRule("DG008", island + "return _island_checks(job, islands)", True)
        self.assertRule("DG008", "def qualify(job: Job, fabric: dict): " + checks, True)
        for name in ("qualify", "qualify_offer", "fabric_gate", "fabric_gates", "check_qualification"):
            gate = f"def {name}(fabric): return "
            with self.subTest(name=name):
                self.assertRule("DG008", gate + "True  # check_workload_requirements(fabric)", True)
                self.assertRule("DG008", gate + "check_workload_requirements_stub(fabric)", True)
                self.assertRule("DG008", gate + "contract.check_workload_requirements(fabric)", False)
        self.assertRule("DG008", "d = {'requires_checkpoint_storage': True}", True)

    def test_unmounted_previews_even_with_an_explanation(self) -> None:
        fields = ("cost_per_token_usd", "goodput", "tokens_per_minute_at_slo", "payback_months")
        labels = ("", " # contract_preview", ', "preview_only": True', ', "economics_unavailable_reason": "offline"')
        for mode, field, label in itertools.product(("mode", "binding_mode"), fields, labels):
            for value, forbidden in (("12.5", True), ("None", False)):
                with self.subTest(mode=mode, field=field, label=label, value=value):
                    source = f'def preview(): return {{"{mode}": "contract_stub_component_unmounted", "{field}": {value}'
                    source += (label + "}") if label.startswith(",") else ("}" + label)
                    self.assertRule("DG009", source, forbidden)

    def test_unmounted_preview_bindings_and_mixed_metrics(self) -> None:
        prefix = 'MODE = "contract_stub_component_unmounted"\ndef preview():\n'
        for value, forbidden in (("-1", True), ("0", True), ("+3.5", True), ("None", False)):
            with self.subTest(value=value):
                source = prefix + f'    price: float | None = {value}\n'
                source += '    return {"binding_mode": MODE, "goodput": None, "price_plan_usd": price}'
                self.assertRule("DG009", source, forbidden)
        late_mode = 'def preview(): return {"mode": MODE, "goodput": 1, "preview_only": True}\n'
        self.assertRule("DG009", late_mode + 'MODE = "contract_stub_component_unmounted"', True)
        self.assertRule("DG009", prefix + '    return {"mode": MODE}', True)
        self.assertRule("DG009", prefix + '    return _withhold_economics(MODE)', False)
        self.assertRule("DG009", 'def preview(): return {"mode": "mounted", "goodput": 12.5}', False)

    def test_each_unmounted_metric_must_be_withheld_independently(self) -> None:
        for expr in ("1/4", "-(1 + 2)", "price", "quote()", "0 if price else None", "'0.25'", "None"):
            with self.subTest(expr=expr):
                source = ('def f(price): return {"mode":"contract_stub_component_unmounted", '
                          '"goodput": None, "cost_per_token_usd": ' + expr + '}')
                self.assertRule("DG009", source, expr != "None")
        prefix = 'def f(x):\n    price = None\n    if x: price = 1/4\n'
        self.assertRule("DG009", prefix + '    return {"mode":"contract_stub_component_unmounted", '
                        '"goodput": None, "price_job_usd": price}', True)

    def test_workflow_and_typed_source_must_both_be_checked(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            workflow = root / ".github/workflows/ci.yml"
            workflow.parent.mkdir(parents=True)
            module = root / "src/example.py"
            module.parent.mkdir()
            workflow.write_text("- uses: actions/checkout@v6\n")
            module.write_text("def scores(rows): yield from rows\n")
            findings = cg.check_repository(root, typed_dirs=("src",))
            self.assertEqual([(v.rule, v.path) for v in findings], [
                ("DG011", ".github/workflows/ci.yml"), ("DG011", "src/example.py"),
            ])
            workflow.write_text("- uses: actions/checkout@v6\n  with:\n    persist-credentials: false\n")
            module.write_text("def scores(rows) -> Iterator[dict]: yield from rows\n")
            self.assertEqual(cg.check_repository(root, typed_dirs=("src",)), [])

    def test_guardrails_reject_core_anti_patterns_and_accept_clean_fixes(self) -> None:
        cases = [
            (
                "DG001",
                "src/m.py",
                'import json\ndef f(d: dict) -> str:\n    return json.dumps(d)\n',
                'import json\ndef f(d: dict) -> str:\n    return json.dumps(d, allow_nan=False)\n',
            ),
            (
                "DG002",
                "src/m.py",
                'def f(x: object) -> bool:\n    return isinstance(x, int)\n',
                'def f(x: object) -> bool:\n    return isinstance(x, int) and not isinstance(x, bool)\n',
            ),
            (
                "DG003",
                "src/m.py",
                'from datetime import date\ndef f(s: str) -> date:\n    return date.fromisoformat(s)\n',
                'import re\nfrom datetime import date\nISO_DATE_RE = re.compile(r"^\\d{4}-\\d{2}-\\d{2}$")\ndef f(s: str) -> date:\n    return date.fromisoformat(s)\n',
            ),
            (
                "DG004",
                "src/m.py",
                'def f(pnl: float, limit: float) -> bool:\n    return abs(pnl) > limit\n',
                'import math\ndef f(pnl: float, limit: float) -> bool:\n    return (not math.isfinite(pnl)) or abs(pnl) > limit\n',
            ),
            (
                "DG005",
                "src/m.py",
                'SHARED = [{"a": 1}]\ndef f() -> dict:\n    return {"x": SHARED}\n',
                'import copy\nSHARED = [{"a": 1}]\ndef f() -> dict:\n    return {"x": copy.deepcopy(SHARED)}\n',
            ),
            (
                "DG006",
                "src/m.py",
                'DENY = ["".join(["a", "b"])]\n',
                'def clean(s: str) -> bool:\n    return bool(s)\n',
            ),
            (
                "DG007",
                "src/m.py",
                'def f() -> dict:\n    return {"evidence": "PRODUCTION_QUALIFIED"}\n',
                'def f(e: str) -> dict:\n    if e == "PRODUCTION_QUALIFIED":\n        raise ValueError("refuse")\n    return {"evidence": "SIMULATED"}\n',
            ),
            (
                "DG010",
                "src/m.py",
                'import os, signal\ndef pause(pid: int) -> None:\n    os.kill(pid, signal.SIGSTOP)\n',
                'import os, signal\ndef pause(pid: int) -> None:\n    """Never use SIGSTOP."""\n    os.kill(pid, signal.SIGINT)\n',
            ),
        ]
        for rule, rel, buggy, clean in cases:
            with self.subTest(rule=rule):
                self.assertIn(rule, {v.rule for v in cg.check_python_source(rel, buggy)})
                self.assertEqual(cg.check_python_source(rel, clean), [])


if __name__ == "__main__":
    unittest.main()
