"""The agent's interface — seven read tools, a sale simulator, the owner's
profile and two proposals, the only writes, on the one socket (#749, #1109,
#1116, #1119, #1270)."""
import json
from datetime import date, datetime, timedelta, timezone
from functools import cache
from typing import Any, Dict, List, NotRequired, Optional, TypedDict, Union

import duckdb
from pydantic import StrictFloat, TypeAdapter, ValidationError

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from application import account_facts
from application.account_facts import AccountsPayload
from application import benchmark_view
from application import event_proposals
from application import instants
from application import ledger
from application import portfolio_facts
from application import profile
from application import proposals
from application import rhythm
from application import simulation
from application import store as store_module

DEFAULT_HISTORY_WINDOW = timedelta(days=365)

DEFAULT_EVENT_LIMIT = 100

_ABSENCE = (
    "A null is never zero and never an error: it means this app has no figure "
    "to give for that field. Say so plainly rather than substituting a number."
)

_CURRENCY = (
    "Every amount in this answer is in `base_currency`, which is stated once "
    "for the whole payload. `base_currency` is null when nobody has answered "
    "the app's one required question yet; when it is null, report amounts "
    "without naming a currency rather than guessing one."
)

# **A backtick means served** (#958). Every member a description cites as
# present is in backticks, and `tests/test_mcp_server.py` resolves each one
# against the tool's published schema: its own path (`price.currency`), an
# argument (`limit`), a tool, or another tool's member (`list_positions.realised`).
# A member that is *not* served is written without them — THERE IS NO
# market_value MEMBER — and a served member written without them fails too, so
# a negation cannot quietly become a lie. Every member the schema publishes has
# to be cited at least once, by a name that picks it out alone.

LIST_POSITIONS_DESCRIPTION = f"""\
What the owner currently holds, one row per (account, symbol).

`positions` holds the rows. Each carries `account`, `symbol` and `name`;
`quantity`, `cost_basis`, `realised` and `dividends`; `price` and `converted`;
`terminal`; `closed_at` (the day a quantity-0 row was sold); and
`fundamentals`.

READ `cost_basis` AS A TOTAL. It is what the whole holding cost, summed over
every purchase — NOT a unit price and not a purchase price. The weighted average
paid per unit is `cost_basis` / `quantity`, and you must do that division
yourself.

THERE IS NO market_value MEMBER. It is yours to compute: the holding is worth
`quantity` x `converted.value`. The unrealised gain is served: `latent_gain` is
that value minus `cost_basis` and `latent_gain_pct` the same over `cost_basis`
(a ratio: 0.05 is 5%), both on the securities' cost only and never on what was
paid in; both are null while the line has no value, and `latent_gain` is zero on
a closed position. `day_change_pct` is the move of `converted.value` since the
previous close, a ratio, null when either price is unknown. Say you computed the market value; do not attribute it to
this app.

{_CURRENCY}

THIS TOOL IS THE ONE THAT HAS EXCEPTIONS TO THAT PARAGRAPH, and there are two.
`price` and `converted` are the same price twice: `price.value` is in the
instrument's OWN currency, which `price.currency` names on the row, observed at
`price.at`; and `converted.value` is that same price in `base_currency`, which
`converted.currency` repeats on the row, at `converted.rate` as of
`converted.rate_at`. Use `converted` for anything you add up or compare; use
`price` only to quote the instrument on its own exchange, and name
`price.currency` when you do. And `fundamentals` — what the instrument is rather
than what the holding is worth — is quoted in `fundamentals.currency`, its own:
`fundamentals.market_cap` especially is NOT in `base_currency` and must never be
added to one. Beside it, `fundamentals` names the listing
(`fundamentals.exchange`, `fundamentals.quote_type`), two ratios
(`fundamentals.dividend_yield`, `fundamentals.pe_ratio`) and the classification
(`fundamentals.sector`, `fundamentals.industry`, `fundamentals.country`). A fund
publishes no sector: that is a null, never a bucket to sum.

Two things about a row will mislead you if you do not know them:
- `quantity` 0 is a SOLD position, not a mistake and not an empty row. It stays
  in the table on purpose, because what it realised still belongs to the
  totals.
- `terminal` tells you which kind of pricelessness a null price is. `terminal`
  false means the app has simply not fetched a price yet and one is expected;
  `terminal` true means no price will ever come for this symbol over the period
  it was held. Never report a position with a null price as being worth zero —
  in both cases the honest answer is that it is not priced, and `terminal` is
  what lets you say which of the two it is.

A SYMBOL ABSENT FROM THIS TABLE WAS NEVER IN IT. The ledger holds listed
instruments only, so a holding with no ticker — private equity, an SPV,
property — could not be entered and does not appear here. A sold position stays
as a row with `quantity` 0, which is the only shape a disposal takes: nothing
leaves this table. So a position you expected and cannot find was never
declared, and reading it as a sale is the mistake this paragraph exists to
prevent.

{_ABSENCE}
"""

GET_PORTFOLIO_TOTALS_DESCRIPTION = f"""\
The portfolio as a whole, on the most recent day the app has computed.

`totals` carries `day`, `total_value`, `holdings_value`, `cash_balance`,
`net_contributed`, the money-weighted return (`xirr`, annualised), the
time-weighted return (`twr_index`, based at 100, with its `twr_since`),
`gain_absolu`, `transfer_fees`, and `ytd`.

Also served: `cash` (the same figure as `cash_balance`), `gain_total` (the
gain counted in four terms, latent + realised + dividends - fees, as
`gain_total.amount` and over `net_contributed` as `gain_total.pct`, a ratio;
both null while a held line has no value) and `net_if_sold_today` (the total
value less the tax a sale of everything would owe today, an ESTIMATE). Tax is
projected only for the accounts named in `estimated_accounts`; every other
account counts gross, so say which accounts the net figure covers.
`first_deposit` is the ledger's first deposit and `granted` is how much of
`net_contributed` is free grants at their declared value, not money paid in.
`variation` holds, for each of the ranges 1M, YTD, 1Y and MAX, the change in
the gain over that range, that change over the value at the start of the range
(a ratio) and the day it counts from; a range the series is too short for is
null.

`ytd` IS A PAIR AND ITS `ytd.twr` IS NOT AN INDEX. `ytd.gain` is an amount;
`ytd.twr` is a RETURN FRACTION — 0.019 means 1.9% — and not a figure based at
100 like `twr_index` three paragraphs down. Do not read the two as the same
unit. `ytd` is null when the series does not reach back to the end of the
previous year.

THE GAIN ARRIVES WHOLE, NOT BROKEN DOWN. `gain_absolu` is the total, and the only
term served beside it is `transfer_fees`. The unrealised gain, the realised gain
and the dividends are NOT members here: they sum into `gain_absolu` and this
tool does not take them apart. If you need the breakdown,
`list_positions.realised` and `list_positions.dividends` carry them per holding
— say that you summed them yourself, and never present a difference between
your sum and `gain_absolu` as a discrepancy in the app.

`twr_index` is based at 100 on `twr_since`, the day this series starts. It is
NOT the same day as an account's own anchor, `list_accounts.twr_since`, and
THERE IS NO RULE ABOUT WHICH COMES FIRST — it depends on which accounts the app
last recomputed together, so do not derive one from the other. Read both. Where
they differ, the two figures measure different periods and cannot be ranked: a
global index below every account's is arithmetically ordinary, not a sign that
the accounts outperformed the portfolio holding them. Say which period each
figure covers. Where the two anchors are the same day, they are comparable and
you may say so.

HOW TO SAY IT. Lead with `xirr`: it is the money-weighted return, per year, and the one rate the app shows. Give `twr_index` only when asked how the holdings themselves did, and then only as a percent change, `twr_index` / 100 − 1, followed by "since" and `twr_since`. Never say "index" or "base 100" to the user. When the two rates have opposite signs, say why in one sentence: the time-weighted figure ignores when money was paid in, the money-weighted one does not.

{_CURRENCY}

`totals` is null when the app has computed nothing yet, which has two causes and
one shape: the ledger is empty, or the reporting currency has never been
answered — the app computes no performance at all until it is. Neither is an
error and neither means the portfolio is worth zero.

{_ABSENCE}
"""

GET_PORTFOLIO_HISTORY_DESCRIPTION = f"""\
The portfolio's value and return, one point per calendar day, over a window.

`points` holds them. Each carries `day` (an ISO calendar day), `cash_balance`,
`holdings_value`, `total_value`, `net_contributed` and `twr_index`. Defaults to
the last 365 days when no window is given; pass `from_day` and `to_day` as ISO
calendar days (YYYY-MM-DD) to narrow it. `from` and `to` state the window this
answer covers, as instants.

`twr_index` is an index, not a percentage: it is based at 100 at the start of
the series the app stored, so a difference between two of its points is a return
and a single point is not. If you want the return over the window the caller
asked about, rebase it yourself on the first point of what you received.

{_CURRENCY}

An empty `points` list means the app has computed nothing over that window — a
young install, or a window before the ledger starts. It does not mean the
portfolio was worth zero then.

{_ABSENCE}
"""

LIST_ACCOUNTS_DESCRIPTION = f"""\
The declared accounts, each with its newest figures — the allocation primitive.

Use this to answer how the portfolio is split, and to compare accounts.
`accounts` holds one row per account: `id` names it and `label` (null when none) calls it, `as_of` is the
day its figures are from, and it carries its own `total_value`,
`holdings_value`, `cash_balance`, `net_contributed`, returns (`xirr`,
`twr_index`), `gain_absolu` and `transfer_fees`. As on the portfolio totals,
`gain_absolu` is the WHOLE gain and is not broken down here: there is no
unrealised, realised or dividend member on these rows.

`declared` false means the owner has never declared an account, so what you are
looking at is the single account every install is given. It is a designed state
and not an empty one: the list always holds at least one row.

Comparing accounts by value tells you about size, not about performance. But
`twr_index` IS NOT COMPARABLE ACROSS ROWS AS IT STANDS: it is an index based at
100 on the first day of its own series, and these series do not start on the
same day. An account opened in 2019 has been indexing for six years; one opened
last month has been indexing for one, and the portfolio-wide index served by
`get_portfolio_totals` starts on a day of its own that follows neither rule — so
a global index sitting below every account's is arithmetically ordinary and not
a bug. Each row carries `twr_since`, the calendar day its index is based at, and
`get_portfolio_totals.twr_since` is the same member for the portfolio-wide
index. READ `twr_since` BEFORE YOU PUT TWO OF THESE FIGURES IN ONE SENTENCE.
Where two of them differ, the figures measure different periods and you cannot
rank them: say which period each one covers, and do not call the lower one the
worse performer. `twr_since` is absent on an account the app has computed no
series for.

A row carries three families of member, and they are absent independently of
one another. Do not read one family's absence as another's.

- `opened_on` and `first_payment` ride on their own facts and NOT on any
  taxation model: `opened_on` where the owner declared an opening day,
  `first_payment` where the ledger holds a payment into the account. An account
  with no model can carry both; an account with a model can carry neither.
- `taxation_model_id` is the owner's declaration of which model the account
  carries, served as written wherever there is one. It is an internal
  identifier, not a name: no tool here resolves it, so do not read it aloud —
  say *which account* needs its model looked at, in the app.
- `taxation_kind` and the four projected members — `projected_tax`,
  `projected_base`, `projected_rates` and `projected_rate_changes_on` — are the
  projection, and they are served only where that declared model still passes
  this version's own check on it. A model an older version accepted and this
  one refuses publishes NOTHING beyond its name. So `taxation_model_id` present
  with `taxation_kind` absent means the declaration needs repairing in the app
  — not that the tax is zero, and not that the read failed.

AND `taxation_kind` CAN RIDE WITHOUT A FIGURE. A model can be perfectly valid
and still project nothing — a kind that taxes no realised gain, an aged wrapper
with no date to age it from, an account one unvalued position makes
unmeasurable, and others: the list is not closed, and you are told only that
there is no figure. That is an honest absence, not a broken declaration and not
a zero.

`projected_tax` IS A PROJECTION AND NOT A TAX. It is what the account would owe
if it were emptied today under a model THE OWNER DECLARED THEMSELVES — they
entered the kind and the rates, and this app applied their arithmetic rather
than reading any tax code. It expresses no allowance, no loss carry-forward, no
household situation and no year of any actual return. Say it is a projection
under a model the owner declared, every time you quote it, and never use it to
advise what is owed, what is due, or when to sell.

`projected_income_tax` and `projected_social_levy` are `projected_tax` in its two
parts, income tax (IR) and social levies (PS), and add up to it. Quote the parts
when the owner asks which is which; never compute a part yourself.

`projected_base` is what the rate is applied to: the LATENT gain of the lines
for a flat or bracketed model, and the WHOLE gain of the envelope (`gain_absolu`,
value minus net contributions) for an aged wrapper such as a PEA, whose realised
gains and dividends stay inside it. Quote it as published and do not recompute it.

DO NOT RECOMPUTE `projected_tax` FROM THE OTHER TWO. The arithmetic behind it is
not rate times base, and multiplying them yourself gives a wrong answer in two
ordinary cases. A LOSING ACCOUNT carries a negative `projected_base` and a
`projected_tax` of 0: nothing is owed on a loss, and the rate was applied to
zero rather than to the negative figure you can see. A BRACKETED model carries
one fraction per rung and NOT the gain bounds that place a gain among them, so
its figure cannot be reconstructed from what is served at all. Quote
`projected_tax` as the app computed it; use `projected_rates` to say which rate
or rates are in force, never to derive the figure.

`projected_rate_changes_on` is the day the rate would next change for this
wrapper, absent when nothing is coming. It is a UTC calendar day, and so is the
day the whole projection was decided against: the change lands at UTC midnight,
not at midnight where the reader is. Say the day with that boundary attached
rather than as *today* or *tomorrow*, which are the reader's words and are off
by their offset on the one day this member matters.

{_CURRENCY}

{_ABSENCE}
"""

LIST_EVENTS_DESCRIPTION = f"""\
The event ledger — everything the owner declared they did, newest first.

The ledger is the only thing this app stores as a fact; positions, prices and
performance are all derived from it. Use this to answer what the owner actually
did, and when.

`events` holds the rows. Each carries its `id`, its `date`, its `event_type`
(BUY, SELL, GRANT, DIVIDEND, DEPOSIT or WITHDRAWAL), the `symbol` and `name` it
concerns, `quantity`, `unit_price`, `fee` and `amount`, the owner's `notes`, and
the `account` it belongs to. A member an event does not have is null.

THIS ANSWER IS A SLICE. It returns at most `limit` events (default
{DEFAULT_EVENT_LIMIT}) out of `total`, which counts every event matching the
filters. Read `total` before you characterise the owner's history: if
`returned` is less than `total`, you are looking at the most recent part of it
and you must say so rather than describing it as the whole. Narrow with
`from_day` / `to_day` (ISO calendar days), with `symbol`, or raise `limit`
deliberately.

Filtering by `symbol` excludes cash events (DEPOSIT and WITHDRAWAL), which carry
no symbol. An `account` of "default" is the account every install is given.

{_CURRENCY}

{_ABSENCE}
"""

GET_INVESTMENT_RHYTHM_DESCRIPTION = f"""\
How much the owner buys in a month, and how often — over the last 12 months.

Use this to describe the owner's investing habit, and as the input to any
projection of what they will put in next. It is measured on the BUY events over
the twelve calendar months ending today, for the portfolio as a whole and broken
down by account. There is no per-symbol figure. `months` is the observed months
themselves, oldest first, each a `months.month` (YYYY-MM) with its
`months.amount` — null on a month with no purchase — and the figures below are
reductions of that series.

`accounts` is the same measure per account: each row names its
`accounts.account` and carries `accounts.monthly_amount`,
`accounts.months_covered`, `accounts.months_observed`, `accounts.dispersion`
and `accounts.months`, each `accounts.months.month` with its
`accounts.months.amount`. Read them exactly as the portfolio's below.

NEVER QUOTE `monthly_amount` WITHOUT `months_covered` AND `months_observed`. The
amount is the median of the months that carried at least one purchase — months
with no purchase are not averaged in as zeros. So 500 with `months_covered` 6
and `months_observed` 12 means "500 in each of six months out of twelve", which
is about 3000 over the year and NOT 6000. Multiplying the amount by twelve is
the wrong answer this app publishes the coverage to prevent. Give both figures
in the same sentence, every time.

`months_observed` is 12 unless the ledger is younger than that, in which case it
is the ledger's age in months, counted from its first event of any kind — so a
portfolio opened four months ago reports 4. Months with no purchase are counted
as observed and uncovered, which is how a stop in investing is visible: 12
observed and 3 covered means nine months without a purchase, not nine months
nobody looked at.

SELLS ARE NOT SUBTRACTED, and that inflates the figure. Selling one holding to
buy another counts as rhythm here, because nothing on a purchase says where its
money came from — so a month of rebalancing reports more than the owner actually
put in, and this measure is not proof that money entered the portfolio. Say so
when the figure is doing work in your answer; never call it a contribution, a
deposit, or dollar-cost averaging.

`dispersion` is the coefficient of variation of those same monthly amounts: 0
means every covered month was the same size, and around 1 or above means one
month dominates the rest. It is not a percentage of anything.

A null `monthly_amount` with `months_covered` 0 means NO PURCHASE IN THE WINDOW
— the owner may still have deposited, been granted shares or received
dividends, none of which is a purchase. A null with `months_observed` 0 as well
means the ledger is empty, or has nothing dated in the past. Neither is a rhythm
of zero and neither is an error.

There is deliberately no label here — no "regular", no "monthly", no
"irregular". The app publishes the numbers and does not judge them; the
judgement is yours to state and to attribute to yourself.

{_CURRENCY}

{_ABSENCE}
"""

_SIMULATION = (
    "THIS IS A SIMULATION, NOT ADVICE. Nothing is sold and nothing is recorded: "
    "present the figures and the trade-offs, and never recommend doing it."
)


_SALE_READING = """\
`tax_now` IS A PROJECTION, ON THIS LOT ONLY. It applies the model THE
OWNER DECLARED for the account — the one `list_accounts.taxation_kind` names,
read the way that tool's description says — to the gain of the units sold here,
and to nothing else: not the account's other lines, not an annual allowance,
not any tax code. Quote it as the app computed it; never recompute it from a
rate.

`reason` says why a figure is missing, and is null when there is none to
give: "no_model" means the account carries no taxation model, so there is no
tax figure; "no_tax_model" means the owner declared the account untaxed, so 0
is their declaration; "not_projectable" means the model taxes income and not a
sale; "unreadable_model" means the model could not project this lot. A null
`tax_now` or `net_proceeds` is NO FIGURE, never a tax or a net of
zero.

`if_withdrawn` is only ever a figure on an aged wrapper (a PEA, an
assurance-vie): the sale itself owes nothing there (`tax_now` 0), and this
is what taking the proceeds out of the wrapper would owe. It is prorated on the
WHOLE gain of the envelope, the projected base `list_accounts` serves (value,
cash included, minus net contributions): the other lines' losses lower it, cash
and gains kept inside raise it, and it can differ from the tax on this lot's
own gain. It is null off an aged wrapper, and
null ON one when the plan cannot be measured — a line with no price, no value
on record for the account yet, or no day to age the plan from. On an aged
wrapper a null is NO FIGURE for the exit, not an exit that owes nothing, even
with `reason` null. While the plan is under its
age threshold, `not_modelled` carries "early_withdrawal_closure": some wrappers
close the plan on a withdrawal before it and tax the whole plan's gain, so
`if_withdrawn` is then a floor, not the cost of the exit.

`fees` is 0 because fees are NOT MODELLED, not because there are none.
`not_modelled` lists what every figure of the sale leaves out — say so in
the answer, every time you quote one."""


SIMULATE_SALE_DESCRIPTION = f"""\
What selling part or all of one holding would raise, net of the tax the owner's
declared model projects on it.

Pass `account`, a `list_accounts.id`; `symbol`, a `list_positions.symbol` held in
that account; and `quantity`, the NUMBER OF UNITS to sell — not an amount of
money. A refusal names its cause: an account nobody declared, an account whose
taxation model this version refuses (repaired in the app), a symbol the account
does not hold, a quantity above the holding or not above zero, a line with no
price.

{_SIMULATION}

The answer names the `account` and the `symbol` sold, the `quantity` actually
sold, at `price` — the price served as `list_positions.converted`, in
`base_currency` — and what it comes to: `proceeds`, the `gain` over the weighted
average cost of the units sold, `tax_now`, `if_withdrawn` and `net_proceeds`
(`proceeds` minus `tax_now`). `position_after` is the holding left behind: its
`position_after.quantity`, its `position_after.cost_basis` (a total, as on
`list_positions`) and its `position_after.unit_cost`, null once nothing is
left.

{_SALE_READING}

{_CURRENCY}

{_ABSENCE}
"""


GET_BENCHMARK_COMPARISON_DESCRIPTION = f"""\
Does the owner do better than a market index? The same money, on the same days,
put in a reference fund, set against what the owner actually did with it.

The reference is `reference`, a ticker; `index` names the market it follows and
`inception` is the fund's first day, both null for a ticker the app does not
list. Every purchase goes into the fund on the day it was made; every sale and
every dividend comes out of it. `state` says whether there is an answer:

A FIGURE EXISTS ONLY WHEN `state` IS "ready". On every other state say why in
words, and give NO GAP FOR THE PORTFOLIO. The one exception is a row of
`per_account` under "nothing_to_compare" (below):
- "no_reference": the owner has chosen no fund to compare against yet. They
  choose one in the app; name no screen.
- "rebuilding" and "splits_unknown": the fund's history is still being fetched
  ("splits_unknown": its split history waits for the next fetch). `rebuild`
  says how far: `rebuild.symbol` is the fund, `rebuild.reached` the
  oldest day fetched, `rebuild.target` the day it is heading for and
  `rebuild.ratio` the share done, from 0 to 1. Quote the ratio when it is not
  null; promise no duration. `rebuild.requested` is false while the fund is
  still waiting for its turn: nothing has been asked for yet.
  `rebuild.failing` is true when its last request failed: its turn came, so
  never say it is waiting; the System page says more.
- "nothing_to_compare": `reason` says why. "no_events" is an empty ledger;
  "not_computed" means the daily figures are not computed yet; "nothing_held"
  means no securities were held while the fund was quoted; "no_rate_on_seed"
  means an exchange rate is missing on the first day; "never_priced" means the
  market returned no price at all for the fund over the ledger's period:
  nothing is being fetched, so never say it is in progress or will come, and
  promise no duration; the System page says more. `per_account` may still
  carry rows. Each is a real comparison of its own account: quote its
  `per_account.gap_gross` only with that row's `per_account.covered_from` to
  `per_account.covered_to`, never as the portfolio's.

EVERY FIGURE IS QUOTED WITH ITS PERIOD, `covered_from` to `covered_to`, in the
same sentence. `portfolio_from` is the first day the owner's daily figures
exist, not the day of a purchase. `truncated_by_fund` true means the fund was
first quoted after that day, so the period may start later than
`portfolio_from`: never call `portfolio_from` the first purchase. `ended`
"exhausted" means the fund could not have funded a withdrawal, so the period
stops there; "awaiting_rate" means its next close has no exchange rate yet. Say
that the period stopped early, and why.

`gap_gross` is `portfolio_value` minus `reference_value` on `covered_to`:
positive means the owner is ahead of the fund. `accounts` is the perimeter those
figures are summed over. THE GAP IS GROSS: no tax on either side.

`contributed` is the money put in over the period (net of what came back out of
the securities), the denominator of the two returns below.
`portfolio_return` and `reference_return` are the GAIN ON THE MONEY INVESTED
over the period, the value minus what was put in, over what was put in. They are
NOT PER YEAR, and they are not `get_portfolio_totals.xirr`: never annualise
them, and never set them against `get_portfolio_totals.xirr` or
`get_portfolio_totals.twr_index`, which cover other periods and count cash.
Either is null on a perimeter that put nothing in or took out more than it put
in. `portfolio_value`, `gap_gross` and `portfolio_return` can also be null on a
"ready" answer, when a day's value is missing: then give no gap, and say the
app has no figure.

`per_account` is the same measure account by account, each over its own period:
`per_account.covered_from` to `per_account.covered_to`, and `per_account.ended`
when it stopped early. Each `per_account.account` is a `list_accounts.id`: name
it by its `list_accounts.label`, or its `list_accounts.id` when it has no label. Its figures are `per_account.portfolio_value`,
`per_account.contributed`, `per_account.reference_value`,
`per_account.gap_gross`,
`per_account.portfolio_return` and `per_account.reference_return`. The rows add
up to the head only when every one of them runs to `covered_to`.

HOW TO SAY IT. Lead with the gap and the period, then the two gains on the money
invested. Never say "counterfactual", "replay" or "gross gap", and never name a
field.

{_CURRENCY}

{_ABSENCE}
"""


# --------------------------------------------------------------------- #
# What each tool serves — the schema a client is given (#958)
# --------------------------------------------------------------------- #
#
# **The annotation is the published `outputSchema`**, and the SDK holds every
# answer to it: a key declared nowhere here is dropped from the structured
# content without a word, and a value of the wrong kind is refused. So a member
# that can be missing is `Optional` (a NaN is served as `null` rather than
# breaking the client; a member that cannot, a NaN is refused in words by
# `reading()`), and a member the builder *omits* rather than nulls is
# `NotRequired` — the absence rule of #845, stated in the schema. The builders
# live in `portfolio_view`, `account_facts` and `rhythm`; the types live here,
# with the one reader they have, and the suite holds the two together. The
# front's copy of `Positions` and `AccountsPayload` is generated off these by
# `api_schema` (#1204), so a member changed here is changed there.

# A price as observed, in the currency it was quoted in.
class Price(TypedDict):
    value: float
    # The unit the number is in — **and it can be absent** (#774).
    # `_build_position` reads it off `symbol_quote.currency`, which only a
    # *successful `.info` fetch* ever writes, so a symbol Yahoo answers closes
    # for without naming a currency serves a `price` with no `currency`. The
    # number is kept rather than the whole object suppressed — dropping it would
    # turn *quoted* into *never quoted* — and `lib/absence.ts` reads the pair,
    # because **a number with no unit is not a price**: the line is carried at
    # its cost and never left *waiting*.
    currency: Optional[str]
    at: Optional[str]


# The same price in the base currency, with the rate that got it there.
class Converted(TypedDict):
    value: float
    currency: Optional[str]
    rate: Optional[float]
    rate_at: Optional[str]


# What the instrument **is**, beside what the holding is worth (#720). It rides
# on the position's row the way `price` does: P1 hands it back per
# `(account, symbol)`, and the shares page folds a symbol's rows into one line.
# Nothing here is ever summed. A `null` member is the ordinary absence (no
# `pe_ratio` for an ETF, `quote_type` beside it making that legible); the
# **object** being `null` means nothing has ever been observed about the symbol.
class Fundamentals(TypedDict):
    # The security's own quote currency, not the reporting one.
    currency: Optional[str]
    exchange: Optional[str]
    quote_type: Optional[str]
    # In **percent points**, not a ratio — the writer multiplies by 100.
    dividend_yield: Optional[float]
    pe_ratio: Optional[float]
    market_cap: Optional[float]
    sector: Optional[str]
    industry: Optional[str]
    country: Optional[str]


class Position(TypedDict):
    account: str
    symbol: str
    name: Optional[str]
    # Owned. Zero is a closed position, which stays in the table.
    quantity: float
    # What the position cost — the carrying price.
    cost_basis: float
    realised: float
    dividends: float
    # Market value less `cost_basis`, **on the securities' cost only** (never on
    # what was paid in). `null` while the line has no value; zero when closed.
    latent_gain: Optional[float]
    latent_gain_pct: Optional[float]
    # The converted price over the previous close, as a ratio.
    day_change_pct: Optional[float]
    # `null` — never observed. The position is carried at its cost.
    price: Optional[Price]
    # `null` with a non-null `price` — quoted, and the rate is missing.
    converted: Optional[Converted]
    # The day this position reached zero, `null` while it is held (#719). The
    # folded section of the shares page **sorts on it** — market value is zero
    # across the section — and the client cannot derive it: a position carries
    # a quantity, never the event that emptied it.
    closed_at: Optional[str]
    # Has the backward pass reached this symbol's first acquisition? (#845) The
    # second term of the carrying convention: a **fact and not a verdict**, the
    # verdict having two terms and `lib/absence.ts` being the judge. It rides on
    # the row because it is the *symbol's*, and P1 is keyed by
    # `(account, symbol)`.
    terminal: bool
    # `null` — nothing has ever been observed about this symbol.
    fundamentals: Optional[Fundamentals]


class Positions(TypedDict):
    # The single currency everything is reported in.
    base_currency: Optional[str]
    positions: List[Position]


class Ytd(TypedDict):
    gain: Optional[float]
    twr: Optional[float]


class Variation(TypedDict):
    # The change in gain over the range, and over the value at its start.
    amount: Optional[float]
    pct: Optional[float]
    # What `pct` is over, and whether money went in or out inside the range.
    base: Optional[float]
    deposits: bool
    start_date: Optional[str]


class GainTotal(TypedDict):
    # Latent + realised + dividends - fees, and over the net contribution.
    amount: Optional[float]
    pct: Optional[float]


class Totals(TypedDict):
    day: Optional[str]
    total_value: Optional[float]
    holdings_value: Optional[float]
    cash_balance: Optional[float]
    net_contributed: Optional[float]
    xirr: Optional[float]
    twr_index: Optional[float]
    twr_since: Optional[str]
    gain_absolu: Optional[float]
    transfer_fees: Optional[float]
    ytd: Optional[Ytd]
    variation: Dict[str, Optional[Variation]]
    cash: Optional[float]
    gain_total: GainTotal
    net_if_sold_today: Optional[float]
    estimated_accounts: List[str]
    # The ledger's first deposit, and what grants add to `net_contributed`.
    first_deposit: Optional[str]
    granted: float


class PortfolioTotals(TypedDict):
    base_currency: Optional[str]
    totals: Optional[Totals]


class Point(TypedDict):
    day: Optional[str]
    cash_balance: Optional[float]
    holdings_value: Optional[float]
    total_value: Optional[float]
    net_contributed: Optional[float]
    twr_index: Optional[float]


# The functional form, because `from` is a keyword.
History = TypedDict('History', {
    'base_currency': Optional[str],
    'from': str,
    'to': str,
    'points': List[Point],
})


class Accounts(AccountsPayload):
    base_currency: Optional[str]


class LedgerEvent(TypedDict):
    id: Optional[str]
    date: Optional[str]
    event_type: Optional[str]
    symbol: Optional[str]
    name: Optional[str]
    quantity: Optional[float]
    unit_price: Optional[float]
    fee: Optional[float]
    amount: Optional[float]
    notes: Optional[str]
    account: Optional[str]


class Ledger(TypedDict):
    base_currency: Optional[str]
    total: int
    returned: int
    events: List[LedgerEvent]


class Month(TypedDict):
    month: str
    amount: Optional[float]


class Figures(TypedDict):
    """``rhythm.Figures.to_dict()`` — the portfolio's, and each account's."""
    monthly_amount: Optional[float]
    months_covered: int
    months_observed: int
    dispersion: Optional[float]
    months: List[Month]


class AccountRhythm(Figures):
    account: str


class Rhythm(Figures):
    base_currency: Optional[str]
    accounts: List[AccountRhythm]


class BenchmarkRebuild(TypedDict):
    """``benchmark_view._rebuild`` — the bar of a reference still being fetched."""
    symbol: str
    reached: Optional[str]
    target: Optional[str]
    ratio: Optional[float]
    requested: bool
    failing: bool


class BenchmarkAccount(TypedDict):
    """One row of ``benchmark_view._rows``, over the account's own period."""
    account: str
    covered_from: Optional[str]
    covered_to: Optional[str]
    ended: Optional[str]
    contributed: Optional[float]
    portfolio_value: Optional[float]
    reference_value: Optional[float]
    gap_gross: Optional[float]
    portfolio_return: Optional[float]
    reference_return: Optional[float]


class BenchmarkComparison(TypedDict):
    """``/api/benchmark``' payload without ``_COMPARISON_OMITS``, state by state."""
    base_currency: Optional[str]
    state: str
    reference: Optional[str]
    index: NotRequired[Optional[str]]
    inception: NotRequired[Optional[str]]
    # Only on `nothing_to_compare`.
    reason: NotRequired[str]
    # Only on `rebuilding` and `splits_unknown`.
    rebuild: NotRequired[BenchmarkRebuild]
    # The figures and the period: only once the replay has run.
    per_account: NotRequired[List[BenchmarkAccount]]
    covered_from: NotRequired[Optional[str]]
    covered_to: NotRequired[Optional[str]]
    portfolio_from: NotRequired[Optional[str]]
    truncated_by_fund: NotRequired[bool]
    ended: NotRequired[Optional[str]]
    accounts: NotRequired[List[str]]
    contributed: NotRequired[Optional[float]]
    portfolio_value: NotRequired[Optional[float]]
    reference_value: NotRequired[Optional[float]]
    gap_gross: NotRequired[Optional[float]]
    portfolio_return: NotRequired[Optional[float]]
    reference_return: NotRequired[Optional[float]]


#: The selector's lists and the daily curve: screen furniture, and a year of
#: curve is ~365 points — tokens with no answer in them (#1270).
_COMPARISON_OMITS = ('series', 'offered', 'followed', 'ready')


class PositionAfter(TypedDict):
    quantity: float
    cost_basis: float
    unit_cost: Optional[float]


class Sale(TypedDict):
    """``simulation.simulate_sale``'s answer."""
    account: str
    symbol: str
    quantity: float
    price: float
    proceeds: float
    gain: float
    tax_now: Optional[float]
    if_withdrawn: Optional[float]
    net_proceeds: Optional[float]
    position_after: PositionAfter
    reason: Optional[str]
    fees: float
    not_modelled: List[str]


class SimulatedSale(Sale):
    base_currency: Optional[str]


GET_PROFILE_DESCRIPTION = f"""\
What the owner has declared about themself and confirmed in the app: their
facts and their named projects. Read it before you frame an answer around their
situation; never ask again for what it already holds.

`facts` holds at most three entries, each present only once confirmed:
`facts.marginal_rate` (`facts.marginal_rate.value` is a fraction, 0.3 for
30 %), `facts.risk_tolerance` (`facts.risk_tolerance.value` is prudent,
balanced or dynamic) and `facts.income`. Each carries the instant it was
confirmed: `facts.marginal_rate.confirmed_at`,
`facts.risk_tolerance.confirmed_at`, `facts.income.confirmed_at`.

THE INCOME AMOUNT IS NEVER SENT. `facts.income.declared` says the owner has
declared one, and that is all this tool gives: do not ask for the figure, and
do not estimate it.

`projects` lists what the owner saves for, sorted by year: `projects.id`,
`projects.label`, `projects.target_year`, `projects.amount` (in the reporting
currency, null when none was given) and `projects.confirmed_at`.

AN ABSENT FACT WAS NEVER DECLARED. It is not a zero, not a default and not a
refusal; a proposal the owner has not confirmed is not in this answer either.

{_ABSENCE}
"""

PROPOSE_PROFILE_FACT_DESCRIPTION = f"""\
Propose a fact the owner stated about themself. THIS WRITES NO FACT: it records
a proposal the owner confirms or ignores in SuiviBourse, and only what they
confirm reaches `get_profile`. A proposal left unconfirmed expires after 7 days.
Never tell the owner a proposed fact is noted; say it awaits their
confirmation.

`key` and `value`, one fact per call:
- "income": {{"amount": <annual amount>}}, in the reporting currency.
- "marginal_rate": the marginal tax rate as a number, a fraction from 0 to
  0.6 (0.3 for 30 %), never text.
- "risk_tolerance": "prudent", "balanced" or "dynamic".
- "project": a new project, {{"label": <one line>, "target_year": <year>,
  "amount": <optional>}}; "project:<id>" changes the project of that id, as
  `get_profile.projects.id` names it.

The answer is the proposal: `proposal_id`, its `key`, its `status` (always
ready here), `created_at`, `expires_at`, and a `note` to relay. A value outside
these rules is refused in words naming the rule, and nothing is recorded.

{_ABSENCE}
"""

#: What ``propose_profile_fact`` takes as ``value``: a number (a marginal
#: rate), a word (a risk tolerance) or an object (an income, a project). With
#: ``Any`` the schema was ``{}`` and a model that follows it sent the rate as
#: text (#1722). Order matters for the schema only; pydantic keeps the JSON
#: type it is given, so a rate sent as text still reaches the tool as text.
FactValue = Union[float, str, Dict[str, Any]]


def _fact_value(key: str, value: FactValue) -> Any:
    """``value``, a marginal rate given as text (``"0.3"``, ``"0,3"``) read
    as the number it spells; anything else as it came, for
    :func:`profile.validate` to judge."""
    if key == 'marginal_rate' and isinstance(value, str):
        try:
            return float(value.strip().replace(',', '.'))
        except ValueError:
            return value
    return value


PROPOSE_EVENTS_DESCRIPTION = f"""\
Propose ledger events the owner stated ("j'ai acheté 10 CW8 le 3 mars à 512 €").
THIS WRITES NO EVENT: it records a proposal the owner reviews in SuiviBourse's
import preview and merges or ignores, and only what they merge reaches the
ledger. A proposal left unmerged expires after 7 days. Never tell the owner a
proposed event is recorded; say it awaits their review, and give them the
`preview_url`.

`title` is one line of 1 to 80 characters naming the batch. `events_json` is a
JSON STRING holding a list of 1 to 200 event objects, one per ledger line:
- date: an ISO calendar day, YYYY-MM-DD.
- event_type: BUY, SELL, GRANT, DIVIDEND, DEPOSIT or WITHDRAWAL.
- account: the id of an account that EXISTS (see `list_accounts`). You never
  create an account: an unknown one refuses the whole batch.
- symbol and name for a BUY, SELL, GRANT or DIVIDEND; quantity and unit_price
  for a BUY, SELL or GRANT; amount for a DIVIDEND, DEPOSIT or WITHDRAWAL; fee
  and notes are optional. Amounts are in the reporting currency unless the
  owner says otherwise in the preview.
- Never set mark: the app sets it, and it refuses a batch that carries one.

THE WHOLE BATCH IS ACCEPTED OR REFUSED. A line that is not an event, an unknown
account, a SELL past the quantity held, or a batch the ledger could not replay
refuses it in words naming the line ("line 3 (event_type): ...") and records
nothing: fix that line and propose again. A line the ledger already holds is not
an error; the owner sees it in the preview, unchecked.

The answer is the proposal: `proposal_id`, its `title`, `count` of events,
`status` (always ready here), `created_at`, `expires_at`, `preview_url` where
the owner reviews it, and a `note` to relay.

{_ABSENCE}
"""


class DeclaredIncome(TypedDict):
    declared: bool
    confirmed_at: str


class ConfirmedRate(TypedDict):
    value: float
    confirmed_at: str


class ConfirmedTolerance(TypedDict):
    value: str
    confirmed_at: str


class ProfileFacts(TypedDict, total=False):
    income: DeclaredIncome
    marginal_rate: ConfirmedRate
    risk_tolerance: ConfirmedTolerance


class OwnerProfile(TypedDict):
    """``profile.read``, the income amount withheld."""
    facts: ProfileFacts
    projects: List[profile.Project]


class ProposedFact(TypedDict):
    proposal_id: str
    key: str
    status: str
    created_at: str
    expires_at: str
    note: str


class ProposedEvents(TypedDict):
    proposal_id: str
    title: str
    count: int
    status: str
    created_at: str
    expires_at: str
    preview_url: str
    note: str


#: One validator per shape, built on first use and kept.
_adapter = cache(TypeAdapter)


def build_server(runtime, name: str = "suivibourse") -> MCPServer:
    """The MCP server for a runtime — the tools closed over it, and nothing else."""
    mcp = MCPServer(
        name=name,
        instructions=(
            "SuiviBourse tracks one person's stock portfolio. A portfolio here "
            "is a dated ledger of what its owner did; everything else — the "
            "positions, the prices, the returns — is derived from it. Every "
            "tool reads, except `propose_profile_fact` and `propose_events`, "
            "which record a proposal the owner confirms or ignores in the "
            "app; no tool confirms one. One tool simulates a sale; a simulation changes "
            "nothing and is not advice.\n\n"
            "THIS IS NOT THE OWNER'S WHOLE WEALTH. The ledger holds listed "
            "instruments, valued from market data: anything held outside that "
            "— private equity, an SPV, property, a holding with no ticker — "
            "cannot be entered here and is therefore not in any answer these "
            "tools give. A holding you expected and cannot find was very "
            "probably never in scope, and its absence is not a sale. Say what "
            "this app covers before you characterise what the owner owns, and "
            "never present these figures as their net worth.\n\n"
            "Advise on strategy and allocation. Do not recommend individual "
            "securities to buy or sell.\n\n"
            "Read each tool's description before using its figures: this app "
            "distinguishes several kinds of absence that a null would otherwise "
            "flatten, and reporting one of them as a zero is the mistake that "
            "matters here."
        ),
    )

    def _store():
        """The runtime's read view on the store, raising when there is none.

        Every tool below reads, the simulator too, except the two proposals,
        which write under the writers' mutex — so
        the reads go through the same connection of its own the ``/api``
        blueprint uses (#967), rather than waiting behind a background pass.
        """
        if runtime.store is None:
            raise ToolError(
                "the portfolio store is not available in this process; this is "
                "a failure to read, not an empty portfolio")
        return runtime.store.reader()

    def reading(work, shape):
        """Run a tool body, and let a storage fault arrive **in words**.

        **The answer is held to its published shape here, before the SDK does
        it** (#958). The SDK validates after the body has returned, out of this
        function's reach, and reports a refusal as a bare *"Error executing
        tool <name>"* — the one fault that would reach the agent with no words.
        Checked here, the refusal names the member; the answer itself goes out
        untouched. The branch sits above the ``ValueError`` one on purpose:
        pydantic's error is a ``ValueError``, and would otherwise read as a
        store that could not answer.
        """
        try:
            answer = work()
            adapter = _adapter(shape)
            adapter.validate_python(answer)
            # The SDK dumps a NaN as `null`, which a member typed `float`
            # refuses at the client (#1204): the round trip refuses it here.
            adapter.validate_json(adapter.dump_json(answer))
            return answer
        except ToolError:
            raise
        except simulation.SimulationRefused as exc:
            raise ToolError(f"this simulation is refused: {exc}") from exc
        except profile.InvalidProfileFact as exc:
            raise ToolError(f"this fact is refused: {exc}") from exc
        except event_proposals.InvalidProposal as exc:
            raise ToolError(f"this proposal is refused: {exc}") from exc
        except profile.UnknownFact as exc:
            raise ToolError(
                f"there is no project {exc} in the profile; read "
                f"get_profile for the ids") from exc
        except ValidationError as exc:
            raise ToolError(
                f"this answer does not match the schema the tool publishes, so "
                f"it is withheld rather than served wrong: {exc}") from exc
        except (store_module.StoreUnavailable, duckdb.Error,
                ValueError) as exc:
            raise ToolError(
                f"the portfolio store could not answer this read, so there is "
                f"no figure to give: {exc}") from exc

    def _snapshot():
        """The published configuration snapshot — the lock-free read (#658)."""
        return runtime.config_manager.current()

    def _reader():
        """A reader over the open store — built per call, holding no state."""
        from application.store_reads import PortfolioReader
        return PortfolioReader(_store())

    def _base_currency() -> Optional[str]:
        """The reporting currency, or ``None`` while the question is unanswered."""
        return _store().setting('base_currency')

    @mcp.tool(description=LIST_POSITIONS_DESCRIPTION)
    def list_positions() -> Positions:
        """``/api/positions``' payload, field for field."""
        def _body():
            """The read itself, so :func:`reading` can wrap a fault around it."""
            return portfolio_facts.positions_payload(
                _store(), _snapshot(), datetime.now(timezone.utc))
        return reading(_body, Positions)

    @mcp.tool(description=GET_PORTFOLIO_TOTALS_DESCRIPTION)
    def get_portfolio_totals() -> PortfolioTotals:
        """The newest day of the global perf series, plus its three derivations."""
        def _body():
            """The read itself, so :func:`reading` can wrap a fault around it."""
            return portfolio_facts.totals_payload(
                _store(), _snapshot(), datetime.now(timezone.utc))
        return reading(_body, PortfolioTotals)

    @mcp.tool(description=GET_PORTFOLIO_HISTORY_DESCRIPTION)
    def get_portfolio_history(from_day: Optional[str] = None,
                              to_day: Optional[str] = None) -> History:
        """The global perf series over a window — five members, as #721 defines them."""
        start, stop = _window(from_day, to_day, DEFAULT_HISTORY_WINDOW)

        def _body():
            """The read itself; the window was parsed before it, so a bad day is refused as a bad day and not as a storage fault."""
            return {
                'base_currency': _base_currency(),
                'from': start.isoformat(),
                'to': stop.isoformat(),
                'points': [
                    {
                        'day': instants.iso(row.get('day')),
                        'cash_balance': row.get('cash_balance'),
                        'holdings_value': row.get('holdings_value'),
                        'total_value': row.get('total_value'),
                        'net_contributed': row.get('net_contributed'),
                        'twr_index': row.get('twr_index'),
                    }
                    for row in _reader().totals_series(start, stop)
                ],
            }
        return reading(_body, History)

    @mcp.tool(description=LIST_ACCOUNTS_DESCRIPTION)
    def list_accounts() -> Accounts:
        """The declared accounts with their newest figures — ``/api/accounts``."""
        def _body():
            """The read itself, so :func:`reading` can wrap a fault around it."""
            return {
                'base_currency': _base_currency(),
                **account_facts.accounts_payload(
                    _store(), _snapshot(), datetime.now(timezone.utc)),
            }
        return reading(_body, Accounts)

    @mcp.tool(description=LIST_EVENTS_DESCRIPTION)
    def list_events(symbol: Optional[str] = None,
                    from_day: Optional[str] = None,
                    to_day: Optional[str] = None,
                    limit: int = DEFAULT_EVENT_LIMIT) -> Ledger:
        """The ledger, **bounded**, from the published snapshot."""
        events = _snapshot().events

        if symbol:
            events = [event for event in events if event.symbol == symbol]
        start = _day(from_day, 'from_day')
        if start is not None:
            events = [event for event in events
                      if event.date is not None and event.date >= start]
        stop = _day(to_day, 'to_day')
        if stop is not None:
            events = [event for event in events
                      if event.date is not None and event.date <= stop]

        total = len(events)
        if limit < 0:
            raise ToolError("limit must not be negative")
        newest = sorted(events,
                        key=lambda event: event.date or date.min,
                        reverse=True)[:limit]

        names = ledger.yahoo_names(_store())
        return reading(lambda: {
            'base_currency': _base_currency(),
            'total': total,
            'returned': len(newest),
            'events': [_event_to_dict(event, names) for event in newest],
        }, Ledger)

    @mcp.tool(description=GET_INVESTMENT_RHYTHM_DESCRIPTION)
    def get_investment_rhythm() -> Rhythm:
        """``/api/investment-rhythm``' payload, field for field (#751)."""
        return reading(lambda: {
            'base_currency': _base_currency(),
            **rhythm.measure(_snapshot().events,
                             datetime.now(timezone.utc)).to_dict(),
        }, Rhythm)

    @mcp.tool(description=GET_BENCHMARK_COMPARISON_DESCRIPTION)
    def get_benchmark_comparison() -> BenchmarkComparison:
        """``/api/benchmark``' payload, minus the curve and the selector (#1270)."""
        def _body():
            """The read itself, so :func:`reading` can wrap a fault around it."""
            payload = benchmark_view.comparison(
                _store(), _snapshot(), datetime.now(timezone.utc))
            return {'base_currency': _base_currency(),
                    **{key: value for key, value in payload.items()
                       if key not in _COMPARISON_OMITS}}
        return reading(_body, BenchmarkComparison)

    @mcp.tool(description=SIMULATE_SALE_DESCRIPTION)
    def simulate_sale(account: str, symbol: str,
                      quantity: StrictFloat) -> SimulatedSale:
        """``simulation.simulate_sale`` over the store's accounts (#1109)."""
        def _body():
            """The read and the arithmetic, so a refusal arrives in words."""
            now = datetime.now(timezone.utc)
            built = account_facts.simulation_account(
                _store(), _snapshot(), now, account, symbol)
            return {'base_currency': _base_currency(),
                    **simulation.simulate_sale(built, symbol, quantity,
                                               now=now.date())}
        return reading(_body, SimulatedSale)

    @mcp.tool(description=GET_PROFILE_DESCRIPTION)
    def get_profile() -> OwnerProfile:
        """``profile.read``, with the income reduced to its being declared."""
        def _body():
            """The read, then the income amount taken out."""
            read = profile.read(_store())
            facts = dict(read['facts'])
            if 'income' in facts:
                facts['income'] = {
                    'declared': True,
                    'confirmed_at': facts['income']['confirmed_at']}
            return {'facts': facts, 'projects': read['projects']}
        return reading(_body, OwnerProfile)

    @mcp.tool(description=PROPOSE_PROFILE_FACT_DESCRIPTION)
    def propose_profile_fact(key: str, value: FactValue) -> ProposedFact:
        """**The only write on this server**: a ``proposal`` row, ``ready``.

        ``value`` is typed so the published schema names the shapes a fact
        takes (#1722), as ``propose_setting``'s is (#1718).

        No tool confirms or ignores it; only the app's
        ``/api/profile/proposals/<id>/confirm`` writes the fact.
        """
        def _body():
            """The write, under the writers' mutex like every other."""
            now = datetime.now(timezone.utc)
            with runtime.config_manager.writing() as opened:
                proposal_id = profile.propose(
                    opened, key, _fact_value(key, value), now)
            return {'proposal_id': proposal_id, 'key': key, 'status': 'ready',
                    'created_at': instants.iso(now),
                    'expires_at': instants.iso(now + profile.EXPIRY),
                    'note': "Le propriétaire doit confirmer dans SuiviBourse ; "
                            "rien n'est noté avant."}
        return reading(_body, ProposedFact)

    @mcp.tool(description=PROPOSE_EVENTS_DESCRIPTION)
    def propose_events(title: str, events_json: str) -> ProposedEvents:
        """**The other write on this server**: a ``proposal`` row, ``ready``.

        No tool merges, ignores or reproposes it; only the app's
        ``/api/agent/proposals/<id>/merge`` writes the events.
        """
        def _body():
            """The write, under the writers' mutex like every other."""
            now = datetime.now(timezone.utc)
            with runtime.config_manager.writing() as opened:
                proposal_id = event_proposals.propose(
                    opened, title, events_json, now)
            return {'proposal_id': proposal_id, 'title': title.strip(),
                    'count': len(json.loads(events_json)), 'status': 'ready',
                    'created_at': instants.iso(now),
                    'expires_at': instants.iso(now + proposals.EXPIRY),
                    'preview_url': f'/ledger?proposal={proposal_id}',
                    'note': "Le propriétaire doit revoir et fusionner dans "
                            "SuiviBourse ; rien n'est inscrit avant."}
        return reading(_body, ProposedEvents)

    return mcp


def _event_to_dict(event, names=None) -> Dict[str, Any]:
    """One event, as ``/api/events`` puts it on the wire (names: see there)."""
    return {key: store_module.finite(value) for key, value in {
        'id': str(event.id) if event.id is not None else None,
        'date': event.date.isoformat() if event.date else None,
        'event_type': event.event_type.value,
        'symbol': event.symbol,
        'name': event.name or (names or {}).get(event.symbol),
        'quantity': event.quantity,
        'unit_price': event.unit_price,
        'fee': event.fee,
        'amount': event.amount,
        'notes': event.notes,
        'account': event.account,
    }.items()}


def _day(value: Optional[str], field: str) -> Optional[date]:
    """One ISO calendar day on the way in, and only that spelling (#764)."""
    if value is None:
        return None
    text = value.strip()
    try:
        parsed = date.fromisoformat(text)
    except ValueError:
        raise ToolError(
            f"{field} must be an ISO calendar day (YYYY-MM-DD), got {value!r}")
    if parsed.isoformat() != text:
        raise ToolError(
            f"{field} must be an ISO calendar day (YYYY-MM-DD), got {value!r}")
    return parsed


def _window(from_day: Optional[str], to_day: Optional[str],
            default: timedelta) -> tuple:
    """Resolve two optional calendar days into a UTC instant window."""
    stop_day = _day(to_day, 'to_day')
    stop = (datetime.combine(stop_day, datetime.min.time(), timezone.utc)
            if stop_day is not None else datetime.now(timezone.utc))
    start_day = _day(from_day, 'from_day')
    start = (datetime.combine(start_day, datetime.min.time(), timezone.utc)
             if start_day is not None else stop - default)
    if start > stop:
        raise ToolError("from_day must not be later than to_day")
    return start, stop


__all__ = ['build_server', 'DEFAULT_EVENT_LIMIT', 'DEFAULT_HISTORY_WINDOW']
