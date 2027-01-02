"""Repository CI guardrail self-check and anti-regression tests (DG001-DG011)."""

from __future__ import annotations

import contextlib
import io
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

    def assertRule(self, rule: str, source: str, expected: bool, path: str = "src/example.py") -> None:
        violations = cg.check_python_source(path, source, rules=(rule,))
        self.assertEqual([v.rule for v in violations], [rule] if expected else [], source)

    def test_dg001_follows_json_imports_only(self) -> None:
        for name, args in (("dump", "x, fp"), ("dumps", "x")):
            for statement, fn in (
                ("import json as j", f"j.{name}"),
                (f"from json import {name}", name),
                (f"from json import {name} as encode", "encode"),
            ):
                with self.subTest(statement=statement):
                    prefix = f"{statement}\ndef f(x, fp): return {fn}({args}"
                    self.assertRule("DG001", prefix + ")", True)
                    self.assertRule("DG001", prefix + ", allow_nan=True)", True)
                    self.assertRule("DG001", prefix + ", allow_nan=False)", False)
        self.assertRule("DG001", "from pickle import dump\ndump(x, fp)", False)
        self.assertRule("DG001", "def dumps(x): return str(x)\ndumps(1)", False)
        self.assertRule("DG001", "from json import dumps\ndef f(dumps): return dumps(1)", False)
        self.assertRule("DG001", "def f():\n    from json import dumps\n    return dumps(1)\n"
                        "def g(dumps): return dumps(1)", True)

    def test_dg002_bool_in_rejected_tuple(self) -> None:
        for guard, forbidden in (
            ("isinstance(x, (bool, str))", False),
            ("isinstance(x, (str, bool))", False),
            ("isinstance(y, (bool, str))", True),
            ("isinstance(x, (float, str))", True),
            ("not isinstance(x, (bool, str))", True),
            ("isinstance(x, (bool, str)) and y", True),
        ):
            source = f"def valid(x, y):\n    if {guard}: return False\n    return isinstance(x, int)"
            self.assertRule("DG002", source, forbidden)

    def test_bindings_at_each_use(self) -> None:
        for stmt in ("xs = [dumps for dumps in [1]]\ns = dumps(1)", "dumps = dumps(1)"):
            with self.subTest(stmt=stmt):
                self.assertRule("DG001", "from json import dumps\n" + stmt, True)
        self.assertRule("DG002", "def f(x, y):\n    if isinstance(x, (bool, str)): return False\n"
                        "    x = y\n    return isinstance(x, int)", True)

    def test_dg002_checks_each_expression_in_its_own_scope(self) -> None:
        for guard, forbidden in (
            ("if isinstance(self.rack_u_height, bool): raise ValueError", True),
            ("def other(self): return isinstance(self.available_rack_slots, bool)", True),
            ("# isinstance(self.available_rack_slots, bool)", True),
            ("if isinstance(self.available_rack_slots, bool): raise ValueError", False),
            ("if type(self.available_rack_slots) is bool: raise ValueError", False),
        ):
            with self.subTest(guard=guard):
                source = f"def check(self):\n    {guard}\n    return isinstance(self.available_rack_slots, int)"
                self.assertRule("DG002", source, forbidden)
        self.assertRule("DG002", "def f(x):\n    if not isinstance(x, bool): return isinstance(x, int)", False)
        self.assertRule("DG002", "def f(x):\n    if isinstance(x, bool): return\n    return lambda x: isinstance(x, int)", True)

    def test_dg002_requires_every_input_to_be_checked(self) -> None:
        week = "def valid(p): return isinstance(p.week, int) and _is_finite_number(p.week)"
        self.assertRule("DG002", week, False)
        self.assertRule("DG002", week.replace("number(p.week)", "number(p.cost)"), True)
        pair = (
            "def agree(a, b):\n    if isinstance(a, bool) or isinstance(b, bool): return a is b\n"
            "    return all(isinstance(v, (int, float)) for v in (a, b))"
        )
        self.assertRule("DG002", pair, False)
        self.assertRule("DG002", pair.replace(" or isinstance(b, bool)", ""), True)

    DATE_RE = 'import re\nfrom datetime import date\nISO_DATE_RE = re.compile(r"^\\d{4}-\\d{2}-\\d{2}$")\n'

    def test_dg003_requires_an_executed_guard_for_the_same_input(self) -> None:
        for guard, forbidden in (
            ("", True),  # Unused compiled regex from the previous clean fixture.
            ("# canonical YYYY-MM-DD", True),
            ('"canonical YYYY-MM-DD"', True),
            ("ISO_DATE_RE.fullmatch(s)", True),
            ("if not ISO_DATE_RE.fullmatch(other): return None", True),
            ("if not ISO_DATE_RE.fullmatch(s): pass", True),
            ("if not ISO_DATE_RE.fullmatch(s): return None\n    s = other", True),
            ('if not re.fullmatch(".*", s): return None', True),
            ("if not ISO_DATE_RE.fullmatch(s): return None", False),
            ('if not re.fullmatch("[0-9]{4}-[0-9]{2}-[0-9]{2}", s): raise ValueError', False),
        ):
            source = self.DATE_RE + f"def f(s, other):\n    {guard}\n    return date.fromisoformat(s)"
            self.assertRule("DG003", source, forbidden)
        valid = self.DATE_RE + "def f(s):\n    if ISO_DATE_RE.fullmatch(s): return date.fromisoformat(s)\n"
        self.assertRule("DG003", valid, False)
        self.assertRule("DG003", valid + "    return date.fromisoformat(s)", True)
        self.assertRule("DG003", "from datetime import datetime\ndatetime.fromisoformat(s)", False)

    def test_dg003_round_trip_is_per_parse(self) -> None:
        good = ("from datetime import date\ndef f(s, other):\n    d = date.fromisoformat(s)\n"
                "    if d.isoformat() != s: raise ValueError\n    return d\n")
        self.assertRule("DG003", good, False)
        self.assertRule("DG003", good.replace("!= s", "!= other"), True)
        self.assertRule("DG003", good.replace("d.isoformat()", "other.isoformat()"), True)
        self.assertRule("DG003", good.replace("raise ValueError", "pass"), True)
        self.assertRule("DG003", good + "def g(s): return date.fromisoformat(s)", True)
        self.assertRule("DG003", good.replace("return d", "return date.fromisoformat(other)"), True)

    def test_dg003_must_not_rebind_or_return_invalid_input(self) -> None:
        self.assertRule("DG003", self.DATE_RE + "def f(s, y):\n    if ISO_DATE_RE.fullmatch(s):\n"
                        "        s = y\n        return date.fromisoformat(s)", True)
        self.assertRule("DG003", "def f(s):\n    d = date.fromisoformat(s)\n"
                        "    if d.isoformat() != s: return d\n    return d", True)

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

    OFFER_PATH = "src/ledgerline/billing/planning.py"
    OFFER = "def qualify_offer(offer: CapacityOffer, req: WorkloadRequirement): "
    ISLAND_PATH = "src/ledgerline/capacity_window/physical.py"
    ISLAND = "def qualify(job: Job, islands: Sequence[Island]): "
    CHECKS = "return _island_checks(job, islands) + _site_checks(job)"

    def test_dg008_consumers_are_exact_module_level_definitions(self) -> None:
        for path, source in (
            (self.OFFER_PATH, self.OFFER + "return offer.fabric_qualified is True"),
            (self.ISLAND_PATH, self.ISLAND + self.CHECKS),
        ):
            with self.subTest(path=path):
                self.assertRule("DG008", source, False, path)
                self.assertRule("DG008", source, True)
                self.assertRule("DG008", source, True, "src/copy/" + path)
                self.assertRule("DG008", source.replace("def qualify", "def other_qualify"), True, path)
                for scope in ("class Other:", "def wrapper():"):
                    self.assertRule("DG008", scope + "\n    " + source, True, path)
                self.assertRule("DG008", source + "\ndef fabric_gate(doc): return True", True, path)

    def test_dg008_offer_must_consult_a_strict_flag_in_its_own_body(self) -> None:
        for body in (
            "return True", "return bool(offer.fabric_qualified)", "return offer.fabric_qualified == True",
            "return req.fabric_qualified is True", 'return {"fabric_qualified": offer.fabric_qualified is True}',
            "offer.fabric_qualified is True; return True", "unused = offer.fabric_qualified is True; return True",
            "\n    if offer.fabric_qualified is not True: pass\n    return True",
            "\n    if offer.fabric_qualified is not True: ...\n    return True",
            "\n    return True\n    if offer.fabric_qualified is not True: return False",
            "\n    if False:\n        if offer.fabric_qualified is not True: return False\n    return True",
            "\n    def unused(): return offer.fabric_qualified is True\n    return True",
            "unused = lambda: offer.fabric_qualified is True; return True",
            "profile = offer.fabric_profile; return offer.fabric_qualified is True",
        ):
            with self.subTest(body=body):
                self.assertRule("DG008", self.OFFER + body, True, self.OFFER_PATH)
        guard = "\n    if offer.fabric_qualified is not True: return False\n    return True"
        self.assertRule("DG008", self.OFFER.replace("CapacityOffer", "dict") + guard, True, self.OFFER_PATH)
        self.assertRule("DG008", self.OFFER + guard, False, self.OFFER_PATH)

    def test_dg008_island_ranking_requires_both_checks_in_scope(self) -> None:
        for body in (
            "return _island_checks(job, islands)", "return _site_checks(job)",
            "_site_checks(job); return _island_checks(job, islands)",
            "\n    def unused(): return _site_checks(job)\n    return _island_checks(job, islands)",
            "return _island_checks(job, islands) + other._site_checks(job)",
        ):
            with self.subTest(body=body):
                self.assertRule("DG008", self.ISLAND + body, True, self.ISLAND_PATH)
        for changed in ("fabric: dict", "islands: Sequence[Fabric]", "islands", "islands: Sequence[Island], **kw"):
            bad = self.ISLAND.replace("islands: Sequence[Island]", changed)
            self.assertRule("DG008", bad + self.CHECKS, True, self.ISLAND_PATH)

    def test_dg008_only_canonical_provider_definitions_are_special(self) -> None:
        provider = "src/ledgerline/fabric.py"
        validator = "def validate_fabric_qualification_profile(doc): return _profile_errors(doc)"
        emitter = 'def to_fabric_qualification_profile(self): return {"schema": FABRIC_QUALIFICATION_SCHEMA}'
        for path in ("src/other_fabric.py", "src/else/fabric.py", "src/contracts.py", "src/fabric_cost_per_bit.py"):
            with self.subTest(path=path):
                self.assertRule("DG008", validator, True, path)
        self.assertRule("DG008", validator, False, provider)
        self.assertRule("DG008", validator.replace("_profile_errors(doc)", "True"), True, provider)
        self.assertRule("DG008", "class Other:\n    " + validator, True, provider)
        self.assertRule("DG008", "class Other:\n    " + emitter, True, provider)
        self.assertRule("DG008", "class FabricClusterSpec:\n    " + emitter, False, provider)
        self.assertRule("DG008", "def fabric_gate(doc): return True", True, provider)
        self.assertRule("DG008", "def fabric_gate(doc): return check_workload_requirements(doc)", False, provider)

    def test_fabric_contract_checks_require_calls_and_reject_legacy_keys(self) -> None:
        hidden = "def fabric_gate(doc):\n    def unused(): return check_workload_requirements(doc)\n    return True"
        self.assertRule("DG008", hidden, True)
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

    def test_dg011_checks_packaged_schemas_and_existing_json_targets(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            files = ("src/ledgerline/schemas/foo.json", "src/ledgerline/schemas/sub/foo.schema.json",
                     "schemas/v1/foo.json", "bom/item.json", "evidence.json")
            for path, content in zip(files, ("{broken", '{"n": NaN}', "Infinity", "-Infinity", "{"), strict=True):
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).write_text(content)
            self.assertCountEqual([(v.rule, v.path) for v in cg.check_repository(root)], [("DG011", p) for p in files])
            for path in files:
                (root / path).write_text('{"n": 1}')
            self.assertEqual(cg.check_repository(root), [])

    def test_dg011_checks_every_checkout_with_its_own_inputs(self) -> None:
        checkout = "- uses: actions/checkout@v6\n"
        inputs = "  with:\n    persist-credentials: false\n"
        safe = checkout + inputs
        cases = (
            (safe + checkout, 1),
            (checkout + safe, 1),
            (checkout * 2 + "- uses: some/action@v1\n" + inputs, 2),
            (checkout + "  # persist-credentials: false\n", 1),
            (checkout + "  env:\n    persist-credentials: false\n", 1),
            (checkout + "  persist-credentials: false\n", 1),
            (checkout + "  with: {persist-credentials: false-ish}\n", 1),
            (checkout + "  with: {persist-credentials: true}\n", 1),
            ("- name: checkout\n  uses: 'actions/checkout@v6'\n", 1),
            ('- {uses: "actions/checkout@v6", with: {fetch-depth: 0}}\n', 1),
            ('- {uses: "actions/checkout@v6", with: {persist-credentials: false}}\n', 0),
            ("- name: pull\n  uses: 'actions/checkout@v6'\n  with: {'persist-credentials': 'false'}\n", 0),
            (safe + safe, 0),
            ("# " + checkout, 0),
        )
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            workflows = root / ".github/workflows"
            workflows.mkdir(parents=True)
            for suffix, (text, count) in itertools.product(("yml", "yaml"), cases):
                with self.subTest(suffix=suffix, text=text):
                    workflow = workflows / ("test." + suffix)
                    workflow.write_text(text)
                    findings = cg.check_repository(root)
                    self.assertEqual([(v.rule, v.path) for v in findings], [("DG011", ".github/workflows/" + workflow.name)] * count)
                    workflow.write_text("")

    def test_dg011_checks_permissions_and_existing_workflow_rules(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            workflow = root / ".github/workflows/ci.yaml"
            workflow.parent.mkdir(parents=True)
            for setting in ("permissions: write-all", "permissions: 'write-all'", 'permissions: {contents: "write"}',
                            "permissions:\n  contents: write", "on: pull_request_target",
                            "on: [push, pull_request_target]", "- continue-on-error: true"):
                with self.subTest(setting=setting):
                    workflow.write_text(setting)
                    self.assertEqual([v.rule for v in cg.check_repository(root)], ["DG011"])
            workflow.write_text("permissions: {contents: read}  # permissions: write-all\n")
            self.assertEqual(cg.check_repository(root), [])

    def test_dg011_multiline_settings_and_recovery(self) -> None:
        cases = (
            ("on: [push,\n  pull_request_target]", "pull_request_target", "pull_request", "pull_request_target"),
            ("permissions: {\n  contents: write }", "write", "read", "read-only"),
            ("permissions: {issues: read,\n  contents: write}", "write", "read", "read-only"),
            ("- {run: x,\n   continue-on-error: true}", "true", "false", "continue-on-error"),
            ("- {run: 'echo # text\n    }, example',\n   continue-on-error: true}", "true", "false", "continue-on-error"),
            ("on:\n  [push,  # second event\n   'pull_request_target']", "pull_request_target", "pull_request", "pull_request_target"),
            ("permissions:\n  write-all", "write-all", "read-all", "read-only"),
            ('permissions:\n  contents:\n    "write"', "write", "read", "read-only"),
            ("- run: test\n  continue-on-error:\n    true", "true", "false", "continue-on-error"),
        )
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            workflow = root / ".github/workflows/ci.yaml"
            workflow.parent.mkdir(parents=True)
            for source, bad, good, reason in cases:
                with self.subTest(source=source):
                    workflow.write_text(source)
                    failures = cg.check_repository(root)
                    self.assertEqual([v.rule for v in failures], ["DG011"])
                    self.assertIn(reason, failures[0].message)
                    workflow.write_text(source.replace(bad, good))
                    self.assertEqual(cg.check_repository(root), [])

    def test_dg011_multiline_checkout_owns_its_inputs(self) -> None:
        safe = "- uses: actions/checkout@v6\n  with: {persist-credentials: false}\n"
        for value in ("\n    actions/checkout@v4", " >-\n    actions/checkout@v4",
                      "\n    'actions/checkout@v4'", " |-\n    actions/checkout@v4", ' "actions/chec\\\n    kout@v4"'):
            with self.subTest(value=value):
                step = "- uses:" + value + "\n"
                fix = "  with:\n    persist-credentials:\n      'false'\n"
                self.assertEqual([v.line for v in cg._workflow_violations("ci.yml", step + safe)], [1])
                self.assertEqual(list(cg._workflow_violations("ci.yml", step + fix + safe)), [])
        flow = ("steps: [\n  {uses: actions/checkout@v6, with: {persist-credentials: false}},\n"
                "  {name: 'Pull #2, verify ]', uses: 'actions/checkout@v4',\n"
                "   with: {fetch-depth: 1, # persist-credentials: false\n          persist-credentials: true}}\n]")
        self.assertEqual([v.rule for v in cg._workflow_violations("ci.yml", flow)], ["DG011"])
        self.assertEqual(list(cg._workflow_violations("ci.yml", flow.replace("true", "false"))), [])

    def test_dg011_multiline_scripts_comments_and_expressions_are_data(self) -> None:
        workflow = (
            "on: [push, # pull_request_target\n     pull_request]\n"
            "steps:\n  - run: |\n      echo '{'\n      # malformed sample\n      uses: actions/checkout@v6\n"
            "      permissions: write-all\n  - name: 'example # with: {persist-credentials: true}'\n"
            "    run: \"echo 'continue-on-error: true'\"\n"
            "    if: ${{ contains(github.ref, 'pull_request_target') }}\n"
            "  - run: \"echo\n      uses: actions/checkout@v6\n      done\"\n"
        )
        self.assertEqual(list(cg._workflow_violations("ci.yml", workflow)), [])
        workflow += "  - run: echo it's ready\n  - uses: actions/checkout@v6\n  - run: echo it's complete\n"
        self.assertEqual([v.rule for v in cg._workflow_violations("ci.yml", workflow)], ["DG011"])

    def test_dg011_shell_quotes_cannot_hide_the_next_step(self) -> None:
        for command in ("""sed 's/[",]//g' a.txt""", """grep -c '["]' a.csv"""):
            with self.subTest(command=command):
                steps = f'- run: {command}\n- uses: actions/checkout@v4\n- run: echo "done"'
                findings = list(cg._workflow_violations("ci.yml", steps))
                self.assertEqual([(v.rule, v.line) for v in findings], [("DG011", 2)])
                fixed = steps.replace("@v4\n", "@v4\n  with: {persist-credentials: false}\n")
                self.assertEqual(list(cg._workflow_violations("ci.yml", fixed)), [])

    def test_dg011_plain_continuations_keep_their_original_style(self) -> None:
        for prefix in ('"first', "'second", '["third', '{"fourth'):
            with self.subTest(prefix=prefix):
                steps = (f"- run: echo begin\n    {prefix}\n- uses: actions/checkout@v6\n"
                         "- run: echo \"done\"\n- run: echo 'finish'")
                self.assertEqual([v.line for v in cg._workflow_violations("ci.yml", steps)], [3])
        steps = '- {run: echo data:"text, continue-on-error: true}\n- uses: actions/checkout@v4\n- run: echo "done"'
        self.assertCountEqual([v.line for v in cg._workflow_violations("ci.yml", steps)], [1, 2])

    def test_dg011_wrapped_plain_flow_values_do_not_hide_siblings(self) -> None:
        for quote in ("'", '"'):
            label = f"name: checkout\n    {quote}details"
            tail = f"\n- run: echo {quote}done{quote}"
            for fields, expected in (
                (label + ",\n    uses: actions/checkout@v4", [1]),
                ("uses: actions/checkout@v4, " + label + ",\n    with: {persist-credentials: false}", []),
                (f"run: echo one\n    {quote}details, # comment\n    continue-on-error: true", [1]),
            ):
                with self.subTest(fields=fields):
                    steps = "- {" + fields + "}" + tail
                    self.assertEqual([v.line for v in cg._workflow_violations("ci.yml", steps)], expected)
            steps = "- {" + label + ", run: echo ok}\n- uses: actions/checkout@v4" + tail
            with self.subTest(steps=steps):
                self.assertEqual([v.line for v in cg._workflow_violations("ci.yml", steps)], [3])

    def test_dg011_punctuation_inside_plain_scalars_is_data(self) -> None:
        for delimiter, quote in itertools.product("[{,:", "'\""):
            value = f"prefix{delimiter}{quote}text"
            for start in (f"name: {value}", f"'name':\n  {value}", f'"name": first\n  {value}'):
                with self.subTest(start=start):
                    doc = (start + "\non: [push, pull_request_target]\npermissions: {contents: write}\n"
                           "jobs:\n  build:\n    steps:\n      - run: echo ok\n        continue-on-error: true\n"
                           f"      - uses: actions/checkout@v6\n      - run: echo {quote}done{quote}")
                    first = start.count("\n") + 2
                    self.assertCountEqual([v.line for v in cg._workflow_violations("ci.yaml", doc)],
                                          [first, first + 1, first + 6, first + 7])
            command = f'- "run": # plain value\n    echo {value}\n'
            source = command + f'- {{uses: actions/checkout@v6}}\n- run: echo {quote}done{quote}'
            with self.subTest(command=command):
                self.assertEqual([v.line for v in cg._workflow_violations("ci.yml", source)], [3])

    def test_cli_rejects_each_invalid_rule_or_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            (root / "src").mkdir()
            (root / "tools").mkdir()
            (root / "file").touch()
            args = ["--root", directory]
            for option in ("--rules", "--source-dirs", "--typed-dirs"):
                good = "DG001" if option == "--rules" else "src"
                invalid = ["DG999"] if option == "--rules" else ["srcc", "file", "../", directory]
                for value in ("", " ", good + ",", invalid[0], *(good + "," + bad for bad in invalid)):
                    with self.subTest(option=option, value=value):
                        err = io.StringIO()
                        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                            with self.assertRaises(SystemExit) as stop:
                                cg.main(args + [option, value])
                        self.assertEqual(stop.exception.code, 2)
                        self.assertIn(option, err.getvalue().split("error:")[-1])
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cg.main(args + ["--rules", "DG001,DG011", "--typed-dirs", "src, tools"]), 0)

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
                self.DATE_RE + 'def f(s: str) -> date:\n    if not ISO_DATE_RE.fullmatch(s): raise ValueError\n    return date.fromisoformat(s)\n',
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
