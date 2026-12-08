"""The built-in agent's calculator (#1742): XIRR over dated amounts and plain
arithmetic over numbers, both given in the call.

It exists so the agent can check a figure the app states (#1612). A check
that reused the app's engine would agree with any bug in it, so this module
imports **nothing** from the application: not ``application.performance``,
not ``portfolio_view``, not ``perf_series`` (``tests/test_agent_calculator``
holds that). It shares one convention with the engine on purpose, the day
count: actual/365 from the first flow, so a correct figure matches.

Anything that is not a number or a supported operation raises
:class:`Refused`; the toolset turns it into a refusal the page draws as
*refused* (#1721).
"""
import ast
import decimal
import math
from datetime import date
from typing import Callable, Dict, Iterable, List, Optional, Tuple

#: The most flows one XIRR takes, and the longest expression.
MAX_FLOWS = 2000
MAX_EXPRESSION = 500
#: The most syntax nodes an expression may hold, literals and operators.
MAX_NODES = 200
#: ``round(x, n)`` keeps at most this many decimals.
MAX_DIGITS = 12

#: The solver's bracket on ``ln(1 + rate)``: a rate from −99.9999 % to
#: 999 900 % a year. A root outside it is *no root in range*.
_LOG_LOW = math.log(1e-6)
_LOG_HIGH = math.log(1e4)
#: The rate is found to within this, as a fraction (1e-9 is a millionth of
#: a basis point), and stated in every answer.
XIRR_TOLERANCE = 1e-9
_MAX_STEPS = 200


class Refused(ValueError):
    """Not a number, not a supported operation, or past a cap: the reason is
    one sentence the agent relays."""


# --- XIRR --------------------------------------------------------------------

def xirr(flows: Iterable[Tuple[date, float]]) -> Tuple[Optional[float], str]:
    """``(rate, why)``: the annualised rate of ``flows`` (investor sign: paid
    in is negative), or ``None`` and why there is none.

    The rate ``r`` solves ``Σ amount × (1 + r)^-(days since the first flow /
    365) = 0``. It is searched as ``x = ln(1 + r)`` by bisection: the value
    of each term is ``amount × e^(-x × t)``, and only the sign of the sum
    matters, so the sum is taken after dividing by its largest exponential
    and never overflows, however long the horizon.
    """
    flows = list(flows)
    if len(flows) > MAX_FLOWS:
        raise Refused(f'at most {MAX_FLOWS} flows are taken, '
                      f'and {len(flows)} were given')
    for _, amount in flows:
        if isinstance(amount, bool) or not isinstance(amount, (int, float)) \
                or not math.isfinite(amount):
            raise Refused(f'{amount!r} is not a finite amount')
    if len({day for day, _ in flows}) < 2:
        return None, 'fewer than two distinct days: an annualised rate needs a horizon'
    paid_in = any(amount < 0 for _, amount in flows)
    got_back = any(amount > 0 for _, amount in flows)
    if not (paid_in and got_back):
        return None, ('no sign change: a rate needs money paid in (negative) '
                      'and money got back or held (positive)')

    first = min(day for day, _ in flows)
    terms = [((day - first).days / 365.0, float(amount)) for day, amount in flows]

    def sign(x: float) -> int:
        top = max(-x * t for t, _ in terms)
        total = math.fsum(amount * math.exp(-x * t - top) for t, amount in terms)
        return (total > 0) - (total < 0)

    low, high = _LOG_LOW, _LOG_HIGH
    s_low, s_high = sign(low), sign(high)
    if s_low == 0:
        return math.expm1(low), ''
    if s_high == 0:
        return math.expm1(high), ''
    if s_low == s_high:
        return None, ('no root in range: no rate from -99.9999 % to '
                      '999,900 % a year balances these flows')
    for _ in range(_MAX_STEPS):
        mid = (low + high) / 2.0
        if math.expm1(high) - math.expm1(low) < XIRR_TOLERANCE:
            break
        s_mid = sign(mid)
        if s_mid == 0:
            return math.expm1(mid), ''
        if s_mid == s_low:
            low = mid
        else:
            high = mid
    return math.expm1((low + high) / 2.0), ''


# --- Arithmetic --------------------------------------------------------------

_BINARY: Dict[type, Callable] = {
    ast.Add: lambda a, b: a + b,
    ast.Sub: lambda a, b: a - b,
    ast.Mult: lambda a, b: a * b,
    ast.Div: lambda a, b: a / b,
}
_UNARY: Dict[type, Callable] = {
    ast.USub: lambda a: -a,
    ast.UAdd: lambda a: +a,
}
_NAMED = ('sum', 'round')


def _context() -> decimal.Context:
    """Exact enough for money, and loud: every overflow, an invalid
    operation and a division by zero raise instead of giving ``inf``."""
    return decimal.Context(
        prec=34, Emax=999_999, Emin=-999_999,
        traps=[decimal.Overflow, decimal.InvalidOperation,
               decimal.DivisionByZero])


def evaluate(expression: str) -> float:
    """The value of ``expression``: numbers, ``+ - * /``, parentheses, a sign,
    ``sum(a, b, …)`` and ``round(x[, digits])``, and nothing else.

    Parsed by Python's own parser, then walked: only the nodes above are
    evaluated, so a name, an attribute, a call to anything else, a power or
    a comprehension is refused before any of it runs. Never ``eval``.
    Reckoned in decimal, so ``0.1 + 0.2`` is ``0.3``.
    """
    if not isinstance(expression, str) or not expression.strip():
        raise Refused('the expression is empty')
    if len(expression) > MAX_EXPRESSION:
        raise Refused(f'an expression is at most {MAX_EXPRESSION} characters, '
                      f'and this one is {len(expression)}')
    try:
        tree = ast.parse(expression.strip(), mode='eval')
    except (SyntaxError, ValueError, MemoryError, RecursionError) as exc:
        raise Refused(f'this is not an expression the calculator reads ({exc.__class__.__name__})') from exc
    if sum(1 for _ in ast.walk(tree)) > MAX_NODES:
        raise Refused(f'an expression holds at most {MAX_NODES} numbers and operators')
    try:
        with decimal.localcontext(_context()):
            value = _walk(tree.body)
            result = float(value)
    except decimal.DivisionByZero as exc:
        raise Refused('division by zero') from exc
    except (decimal.Overflow, OverflowError) as exc:
        raise Refused('the result is too large to be a figure') from exc
    except decimal.InvalidOperation as exc:
        raise Refused('this operation has no numeric result') from exc
    except RecursionError as exc:
        raise Refused('the expression is nested too deeply') from exc
    if not math.isfinite(result):
        raise Refused('the result is too large to be a figure')
    return result


def _walk(node: ast.AST) -> decimal.Decimal:
    if isinstance(node, ast.Constant):
        value = node.value
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise Refused(f'{value!r} is not a number')
        return decimal.Decimal(repr(value))
    if isinstance(node, ast.BinOp):
        apply = _BINARY.get(type(node.op))
        if apply is None:
            raise Refused(f'the operator {_symbol(node.op)} is not supported: '
                          f'only + - * / are')
        left, right = _walk(node.left), _walk(node.right)
        if isinstance(node.op, ast.Div) and right == 0:
            raise decimal.DivisionByZero
        return apply(left, right)
    if isinstance(node, ast.UnaryOp):
        apply = _UNARY.get(type(node.op))
        if apply is None:
            raise Refused(f'the operator {_symbol(node.op)} is not supported')
        return apply(_walk(node.operand))
    if isinstance(node, ast.Call):
        return _call(node)
    if isinstance(node, ast.Tuple):
        raise Refused('a comma is not a decimal point here: write 1234.5, '
                      'not 1234,5')
    raise Refused(f'{_kind(node)} is not supported: only numbers, + - * /, '
                  f'parentheses, sum(…) and round(…) are')


def _call(node: ast.Call) -> decimal.Decimal:
    name = node.func.id if isinstance(node.func, ast.Name) else None
    if name not in _NAMED or node.keywords or any(
            isinstance(arg, ast.Starred) for arg in node.args):
        raise Refused(f'the call {ast.unparse(node.func)}(…) is not supported: '
                      f'only sum(a, b, …) and round(x, digits) are')
    args = [_walk(arg) for arg in node.args]
    if name == 'sum':
        if not args:
            raise Refused('sum(…) needs at least one number')
        total = decimal.Decimal(0)
        for arg in args:
            total += arg
        return total
    if len(args) not in (1, 2):
        raise Refused('round(…) takes a number and, optionally, a count of decimals')
    digits = 0
    if len(args) == 2:
        if args[1] != args[1].to_integral_value() or not 0 <= args[1] <= MAX_DIGITS:
            raise Refused(f'round(…) keeps a whole number of decimals from 0 '
                          f'to {MAX_DIGITS}')
        digits = int(args[1])
    return args[0].quantize(decimal.Decimal(1).scaleb(-digits),
                            rounding=decimal.ROUND_HALF_EVEN)


def _symbol(op: ast.AST) -> str:
    return {ast.Pow: '**', ast.FloorDiv: '//', ast.Mod: '%',
            ast.MatMult: '@', ast.LShift: '<<', ast.RShift: '>>',
            ast.BitOr: '|', ast.BitAnd: '&', ast.BitXor: '^',
            ast.Invert: '~', ast.Not: 'not'}.get(type(op), type(op).__name__)


def _kind(node: ast.AST) -> str:
    return {ast.Name: f"the name {getattr(node, 'id', '')!r}",
            ast.Attribute: 'an attribute',
            ast.Compare: 'a comparison',
            ast.BoolOp: 'a boolean operation',
            ast.Subscript: 'an index',
            ast.Lambda: 'a function'}.get(type(node), f'a {type(node).__name__}')


def flows_of(rows: List[dict]) -> List[Tuple[date, float]]:
    """The ``[{day, amount}]`` the tool takes, as pairs."""
    return [(row['day'], row['amount']) for row in rows]
