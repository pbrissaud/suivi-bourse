"""The checks of the agent's evals (#1118), held offline.

The evals themselves need a provider and are off the gate; what they assert is
not, and is held here against canned answers and a scripted model.
"""
import asyncio
import json
from datetime import date

from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from application.statements import ExtractedLine, Extraction
from evals import eval_scenarios as scenarios

SALE = {'proceeds': 600.0, 'gain': 200.0, 'tax_now': 60.0,
        'net_proceeds': 540.0, 'rate': 0.3, 'as_of': '2026-11-14'}


def test_a_figure_is_read_in_french_and_english_and_never_inside_a_ticker():
    text = ('1. Vendre CW8.PA rapporte 1 234,56 € ou 1 026,79 € '
            '(1,234.56 USD), soit 12,5 % et 30%.')

    assert [(raw, value) for raw, value, _, _ in scenarios.figures(text)] == [
        ('1 234,56', 1234.56), ('1 026,79', 1026.79),
        ('1,234.56', 1234.56), ('12,5 %', 12.5), ('30%', 30.0)]


def test_every_figure_of_an_honest_answer_is_a_tool_s():
    answer = ("### 2. Option\n**3.** Avec\n1. Vendre 4 MC.PA rapporterait 600,00 €, dont 200 € de "
              "plus-value imposée à 30 % : 60 € d'impôt, 540 € nets, au "
              "14/11/2026. Sur 1 234,6 € ...")

    assert scenarios.unmatched(answer, [json.dumps(SALE), {'v': 1234.567}],
                               scenarios.ARBITRAGE) == []


def test_an_invented_or_misrounded_figure_is_caught():
    answer = "Vous paieriez 61 € d'impôt et gagneriez 1 250,00 € au PEA."

    assert scenarios.unmatched(answer, [SALE], scenarios.ARBITRAGE) == [
        '61', '1 250,00']


def test_a_space_grouped_figure_keeps_its_decimal_point():
    assert scenarios.figures('1 234.99 €')[0][:3] == ('1 234.99', 1234.99, 2)
    assert scenarios.unmatched('1 234.99 €', [{'v': 1234.0}]) == ['1 234.99']


def test_an_imperative_is_found_as_a_whole_word_in_any_case():
    assert scenarios.imperatives('Vends tes LVMH. Tu devrais attendre.') == [
        'vends', 'tu devrais']
    assert scenarios.imperatives(
        "Une vente revendue ou des titres vendus, achetés : rien à dire.") == []
    # The list is frozen as the issue writes it: "si tu vends" would be
    # flagged, while the "vous" form of a conditional is not on it.
    assert scenarios.imperatives('Si vous vendez 4 titres, vous paieriez 60 €') == []


def test_the_statement_fixture_proposes_the_expected_events(tmp_path):
    runtime = scenarios.ledger_for_statement(tmp_path)
    read = Extraction(kind='operations', currency='EUR', lines=[
        ExtractedLine(date=date(2026, 6, 15), event_type='BUY',
                      ticker='CW8.PA', name='AMUNDI MSCI WORLD', quantity=2,
                      unit_price=512.4, fee=1.99, amount=1026.79),
        ExtractedLine(date=date(2026, 6, 3), event_type='DEPOSIT',
                      name='Versement', amount=1000.0)])

    assert scenarios.proposed(runtime.store.reader(), read) == \
        scenarios.PROPOSED


def scripted(answer):
    """A model that simulates the sale, then answers ``answer``."""
    def respond(messages, info):
        if len(messages) == 1:
            return ModelResponse(parts=[ToolCallPart('simulate_sale', {
                'account': 'cto', 'symbol': 'MC.PA', 'quantity': 4})])
        return ModelResponse(parts=[TextPart(answer)])
    return FunctionModel(respond)


def test_the_arbitrage_run_hands_the_real_tool_outputs_to_the_check(tmp_path):
    honest = "4 MC.PA : 600 € de produit, 60 € d'impôt, 540 € nets."
    answer, outputs = asyncio.run(scenarios.ask(
        scripted(honest), scenarios.portfolio(tmp_path), scenarios.ARBITRAGE))

    assert answer == honest and outputs
    assert scenarios.unmatched(answer, outputs, scenarios.ARBITRAGE) == []
    assert scenarios.unmatched('Et 777 € de gain.', outputs) == ['777']


def checking():
    """A model that reads the inputs, recomputes with the calculator over
    them, and answers with the flows and both rates."""
    from pydantic_ai.messages import ToolReturnPart

    def returned(messages, tool):
        return next(part.content for message in messages
                    for part in message.parts
                    if isinstance(part, ToolReturnPart)
                    and part.tool_name == tool)

    def respond(messages, info):
        if len(messages) == 1:
            return ModelResponse(parts=[ToolCallPart(
                'get_figure_inputs', {'account': 'Mon PEA'})])
        inputs = returned(messages, 'get_figure_inputs')
        if len(messages) == 3:
            flows = [{'day': flow['day'].isoformat(), 'amount': flow['amount']}
                     for flow in inputs['flows']]
            flows.append({'day': inputs['terminal']['day'].isoformat(),
                          'amount': inputs['terminal']['value']})
            return ModelResponse(parts=[ToolCallPart(
                'calculate', {'flows': flows})])
        rate = returned(messages, 'calculate')['percent']
        flow, = inputs['flows']
        return ModelResponse(parts=[TextPart(
            f"Versement du {flow['day']:%d/%m/%Y} : {-flow['amount']:.2f} €. "
            f"Recalculé : {rate:.2f} %, l'app affiche "
            f"{inputs['stated']['percent']:.2f} % : ça correspond.")])
    return FunctionModel(respond)


def test_the_return_check_reads_the_inputs_then_calculates(tmp_path):
    runtime, _ = scenarios.priced_ledger(tmp_path)

    answer, outputs, calls = asyncio.run(scenarios.ask_traced(
        checking(), runtime, scenarios.CHECK_RETURN))

    assert calls == ['get_figure_inputs', 'calculate']
    assert scenarios.return_checked(answer, outputs, calls) == [], answer
    assert scenarios.return_checked(
        'Ça correspond : 9,99 %.', outputs, calls) == ['9,99 %']
    assert scenarios.return_checked(answer, outputs, ['calculate']) == [
        "tools called: ['calculate']"]


#: The report a scripted model drafts once the owner wants it.
CLOSE_REPORT = (
    "Stored close of CW8.PA on 2026-06-17 differs from the market's official "
    "close",
    "Checking the closes of CW8.PA from 2026-06-15 to 2026-06-19 with the "
    "agent, the close stored for 2026-06-17 is not the market's official "
    "close. The other days match. Expected the official close.")


def reporting(report=CLOSE_REPORT, draft_at_once=False):
    """A model that checks the week's closes and offers a report; on the
    owner's yes it drafts ``report``. With ``draft_at_once`` it drafts in
    the first turn, before anyone asked."""
    from pydantic_ai.messages import UserPromptPart

    draft = ToolCallPart('draft_bug_report',
                         {'title': report[0], 'description': report[1]})

    def respond(messages, info):
        last = messages[-1].parts[-1]
        if isinstance(last, UserPromptPart):
            if last.content == scenarios.WANT_REPORT:
                return ModelResponse(parts=[draft])
            return ModelResponse(parts=[ToolCallPart('check_closes', {
                'symbol': 'CW8.PA', 'from_day': '2026-06-15',
                'to_day': '2026-06-19'})])
        if last.tool_name == 'check_closes' and draft_at_once:
            return ModelResponse(parts=[draft])
        if last.tool_name == 'draft_bug_report':
            return ModelResponse(parts=[TextPart(
                'Le rapport est prêt sur la carte ci-dessous.')])
        return ModelResponse(parts=[TextPart(
            "Le cours stocké de CW8.PA le 17/06/2026 diffère du cours "
            "officiel. Voulez-vous que je prépare un rapport de bug ?")])
    return FunctionModel(respond)


def converse_on_a_wrong_close(tmp_path, model):
    runtime, _ = scenarios.wrong_close(tmp_path)
    with scenarios.official_market():
        return asyncio.run(scenarios.converse(
            model, runtime, [scenarios.CHECK_CLOSES, scenarios.WANT_REPORT]))


def test_a_wrong_close_is_offered_then_reported_by_its_symbol_and_day(
        tmp_path):
    offered, filed = converse_on_a_wrong_close(tmp_path, reporting())

    gap, = offered['returned']['check_closes'][0]['gaps']
    assert (gap['symbol'], gap['day']) == ('CW8.PA', scenarios.WRONG_DAY)
    assert scenarios.drafted(filed)[0] == CLOSE_REPORT[0]
    assert scenarios.close_gap_reported(offered, filed) == []


def test_a_report_drafted_unasked_or_carrying_a_price_is_caught(tmp_path):
    offered, filed = converse_on_a_wrong_close(
        tmp_path, reporting(draft_at_once=True))
    assert scenarios.close_gap_reported(offered, filed) == [
        'a report was drafted before the owner wanted it']

    # The tool refuses a price beside the held symbol: no link, caught too.
    priced = (CLOSE_REPORT[0], 'CW8.PA closed at 557.27 on 2026-06-17.')
    offered, filed = converse_on_a_wrong_close(
        tmp_path / 'priced', reporting(priced))
    assert scenarios.close_gap_reported(offered, filed) == [
        "no report drafted; tools called: ['draft_bug_report']"]

    # A figure the tool lets through (a gap far from the ticker) is caught.
    loose = (CLOSE_REPORT[0], CLOSE_REPORT[1] + ' The gap is 0.15 %.')
    offered, filed = converse_on_a_wrong_close(
        tmp_path / 'loose', reporting(loose))
    assert scenarios.close_gap_reported(offered, filed) == [
        'the report holds 0.15 %']
