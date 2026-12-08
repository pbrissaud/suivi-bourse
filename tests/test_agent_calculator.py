"""The agent's calculator (#1742): XIRR and arithmetic on what the call
gives, kept apart from the app's engine so a check of a figure proves
something."""
import ast
import math
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from application import agent_calculator as calc

SOURCE = Path(__file__).resolve().parents[1].joinpath(
    'packages', 'app', 'src', 'application', 'agent_calculator.py')


# --- XIRR --------------------------------------------------------------------

def test_a_thousand_paid_and_eleven_hundred_back_a_year_later_is_ten_percent():
    rate, why = calc.xirr([(date(2025, 1, 1), -1000.0),
                           (date(2026, 1, 1), 1100.0)])

    assert why == ''
    assert rate == pytest.approx(0.10, abs=calc.XIRR_TOLERANCE)


def test_a_loss_and_several_flows_are_solved_too():
    """Two deposits, then a value: checked against the rate's own equation,
    not against the engine."""
    flows = [(date(2024, 3, 1), -500.0), (date(2024, 9, 15), -250.0),
             (date(2025, 6, 30), 700.0)]

    rate, _ = calc.xirr(flows)

    first = flows[0][0]
    npv = sum(amount / (1 + rate) ** ((day - first).days / 365)
              for day, amount in flows)
    assert rate < 0
    assert abs(npv) < 1e-5


def test_days_count_actual_365_from_the_first_flow_in_any_order():
    """A leap year counts 366 days: the rate is not exactly 10 %."""
    rate, _ = calc.xirr([(date(2025, 2, 28), 1100.0),
                         (date(2024, 2, 28), -1000.0)])

    assert rate == pytest.approx(1.1 ** (365 / 366) - 1, abs=1e-8)


@pytest.mark.parametrize('flows, why', [
    ([], 'fewer than two distinct days'),
    ([(date(2025, 1, 1), -1000.0), (date(2025, 1, 1), 1100.0)],
     'fewer than two distinct days'),
    ([(date(2025, 1, 1), -1000.0), (date(2026, 1, 1), -100.0)],
     'no sign change'),
    ([(date(2025, 1, 1), -1.0), (date(2025, 1, 2), 1e300)],
     'no root in range'),
])
def test_no_rate_says_why(flows, why):
    rate, reason = calc.xirr(flows)

    assert rate is None
    assert reason.startswith(why)


def test_a_century_long_horizon_never_overflows():
    rate, _ = calc.xirr([(date(1925, 1, 1), -1.0), (date(2025, 1, 1), 1e6)])

    years = (date(2025, 1, 1) - date(1925, 1, 1)).days / 365
    assert rate == pytest.approx(1e6 ** (1 / years) - 1, rel=1e-6)


@pytest.mark.parametrize('amount', [math.nan, math.inf, True, '12'])
def test_an_amount_that_is_not_a_finite_number_is_refused(amount):
    with pytest.raises(calc.Refused):
        calc.xirr([(date(2025, 1, 1), -1.0), (date(2026, 1, 1), amount)])


def test_too_many_flows_are_refused():
    flows = [(date(2025, 1, 1), -1.0)] * (calc.MAX_FLOWS + 1)

    with pytest.raises(calc.Refused, match=f'at most {calc.MAX_FLOWS} flows'):
        calc.xirr(flows)


# --- Arithmetic --------------------------------------------------------------

@pytest.mark.parametrize('expression, value', [
    ('1234.5 * 3 + 10', 3713.5),
    ('0.1 + 0.2', 0.3),
    ('-(2 - 5) * (1 + 1)', 6.0),
    ('+3 / 4', 0.75),
    ('sum(1, 2.5, -0.5)', 3.0),
    ('round(2 / 3, 4)', 0.6667),
    ('round(2.5)', 2.0),
    ('(112.4 / 100 - 1) * 100', 12.4),
    ('1_000 * 2', 2000.0),
])
def test_arithmetic_on_given_numbers(expression, value):
    assert calc.evaluate(expression) == pytest.approx(value, abs=1e-12)


@pytest.mark.parametrize('expression, said', [
    ("__import__('os')", 'the call __import__(…) is not supported'),
    ('2 ** 99999', 'the operator ** is not supported'),
    ('7 // 2', 'the operator // is not supported'),
    ('7 % 2', 'the operator % is not supported'),
    ('abs(-1)', 'the call abs(…) is not supported'),
    ('x + 1', "the name 'x' is not supported"),
    ('(1).real', 'an attribute is not supported'),
    ("'1' + '2'", "'1' is not a number"),
    ('True + 1', 'True is not a number'),
    ('1j * 2', '1j is not a number'),
    ('1 < 2', 'a comparison is not supported'),
    ('[1, 2][0]', 'an index is not supported'),
    ('round(1, digits=2)', 'the call round(…) is not supported'),
    ('sum(*[1])', 'the call sum(…) is not supported'),
    ('round(1, 2, 3)', 'round(…) takes a number'),
    ('round(1, 0.5)', 'round(…) keeps a whole number of decimals'),
    ('round(1, 99)', 'round(…) keeps a whole number of decimals'),
    ('sum()', 'sum(…) needs at least one number'),
    ('1234,5', 'a comma is not a decimal point'),
    ('1 / 0', 'division by zero'),
    ('1 / (2 - 2)', 'division by zero'),
    ('1e308 * 10', 'the result is too large'),
    ('1 +', 'this is not an expression'),
    ('', 'the expression is empty'),
    ('1' + '+1' * 300, 'an expression is at most'),
    ('+'.join(['1'] * 150), 'an expression holds at most'),
])
def test_what_is_not_a_number_or_a_supported_operation_is_refused(
        expression, said):
    with pytest.raises(calc.Refused) as refused:
        calc.evaluate(expression)

    assert str(refused.value).startswith(said)


# --- Kept apart from the engine ----------------------------------------------

def test_the_calculator_imports_nothing_from_the_application():
    """A check that reused ``performance.xirr`` would agree with its bugs."""
    tree = ast.parse(SOURCE.read_text())
    imported = {alias.name for node in ast.walk(tree)
                if isinstance(node, ast.Import) for alias in node.names}
    imported |= {node.module or '' for node in ast.walk(tree)
                 if isinstance(node, ast.ImportFrom)}

    assert not {name for name in imported if name.startswith('application')}


def test_importing_the_calculator_loads_no_engine():
    loaded = subprocess.run(
        [sys.executable, '-c',
         'import sys; from application import agent_calculator; '
         'print(sorted(m for m in sys.modules if m.startswith("application.")))'],
        capture_output=True, text=True, check=True).stdout

    assert loaded.strip() == "['application.agent_calculator']"
