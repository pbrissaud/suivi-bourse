"""A preview of several statements before any account exists, and its commit (#1641)."""
import io

import pytest

from test_web_api import build_client_and_store

HEADER = "date,event_type,account,symbol,name,quantity,unit_price,fee,amount,notes\n"
NO_ACCOUNT = "date,event_type,symbol,name,quantity,unit_price,fee,amount,notes\n"

PEA = (HEADER
       + "2024-01-03,DEPOSIT,PEA,,,,,,5000,\n"
       + "2024-01-04,BUY,PEA,CW8.PA,Amundi MSCI World,2,400,1,,\n"
       + "2024-02-01,DEPOSIT,PEA,,,,,,300,\n"
       + "2024-03-01,BUY,PEA,MC.PA,LVMH,1,700,1,,\n")
CTO = (HEADER
       + "2024-05-02,DEPOSIT,CTO,,,,,,1000,\n"
       + "2024-05-03,BUY,CTO,AI.PA,Air Liquide,1,150,0,,\n")


def preview(client, *files, account=None):
    data = {'file': [(io.BytesIO(body.encode()), name) for name, body in files]}
    if account is not None:
        data['account_id'] = account
    return client.post('/api/events/import/preview', data=data,
                       content_type='multipart/form-data')


def commit(client, token, **body):
    return client.post('/api/events/import/commit', json={'token': token, **body})


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    """An instance with a base currency, and no account but ``default``."""
    from application import import_currency
    monkeypatch.setattr(import_currency, '_look_up', lambda symbol: 'EUR')
    client, opened = build_client_and_store(tmp_path)
    opened.execute("INSERT INTO setting (key, value) VALUES ('base_currency', 'EUR') "
                   "ON CONFLICT (key) DO UPDATE SET value = excluded.value")
    yield client, opened
    opened.close()


def accounts(client):
    return {account['id']: account
            for account in client.get('/api/accounts').get_json()['accounts']}


def model(client):
    made = client.post('/api/taxation-models', json={
        'name': 'Flat', 'kind': 'flat_realised', 'parameters': {'rate': 0.1}})
    assert made.status_code == 201, made.get_json()
    return made.get_json()['id']


def events(opened):
    return opened.query('SELECT account, event_type, symbol, date FROM event ORDER BY id')


def test_two_files_preview_without_an_account(fresh):
    client, _ = fresh
    answer = preview(client, ('pea.csv', PEA), ('cto.csv', CTO))

    assert answer.status_code == 200
    body = answer.get_json()
    assert body['account_id'] is None
    assert body['filename'] == 'pea.csv'
    assert [(a['name'], a['declared'], a['rows'], a['files'], a['period'])
            for a in body['accounts']] == [
        ('PEA', False, 4, [0], {'from': '2024-01-03', 'to': '2024-03-01'}),
        ('CTO', False, 2, [1], {'from': '2024-05-02', 'to': '2024-05-03'})]
    assert [(f['file'], f['filename'], f['rows'], f['accounts'], f['counts']['new'])
            for f in body['files']] == [
        (0, 'pea.csv', 4, ['PEA'], 4), (1, 'cto.csv', 2, ['CTO'], 2)]
    assert body['files'][0]['period'] == {'from': '2024-01-03', 'to': '2024-03-01'}
    assert [row['file'] for row in body['rows']] == [0, 0, 0, 0, 1, 1]
    assert all(row['reason_code'] != 'account_undeclared' for row in body['rows'])
    assert body['blocking'] == []


def test_a_line_an_earlier_file_holds_is_a_duplicate_of_it(fresh):
    client, _ = fresh
    again = HEADER + ''.join(PEA.splitlines(keepends=True)[2:5])
    body = preview(client, ('pea.csv', PEA), ('again.csv', again)).get_json()

    second = [row for row in body['rows'] if row['file'] == 1]
    assert [row['status'] for row in second] == ['duplicate'] * 3
    assert [row['duplicate_of'] for row in second] == [
        {'file': 0, 'row': 2}, {'file': 0, 'row': 3}, {'file': 0, 'row': 4}]
    assert all(row['matched_event_id'] is None for row in second)


def test_two_equal_lines_of_one_file_are_two_orders(fresh):
    client, _ = fresh
    twice = (HEADER + "2024-01-03,DEPOSIT,PEA,,,,,,100,\n"
             + "2024-01-03,DEPOSIT,PEA,,,,,,100,\n")
    body = preview(client, ('pea.csv', twice)).get_json()
    assert [row['status'] for row in body['rows']] == ['new', 'new']


SELL_ABOVE_BUY = (HEADER
                  + "2024-01-03,DEPOSIT,PEA,,,,,,5000,\n"
                  + "2024-01-04,SELL,PEA,CW8.PA,,1,410,0,,\n"
                  + "2024-01-04,BUY,PEA,CW8.PA,,1,400,0,,\n")


def test_a_same_day_sell_above_its_buy_commits(fresh):
    client, opened = fresh
    body = preview(client, ('pea.csv', SELL_ABOVE_BUY)).get_json()
    assert body['blocking'] == []

    done = commit(client, body['token'], create=[{'id': 'pea'}],
                  route=[{'name': 'PEA', 'to': 'pea'}])
    assert done.status_code == 201, done.get_json()
    assert [kind for _, kind, _, _ in events(opened)] == ['DEPOSIT', 'BUY', 'SELL']


@pytest.mark.parametrize('order', [0, 1])
def test_a_buy_and_its_sell_in_two_files_commit_in_either_order(fresh, order):
    client, opened = fresh
    sell = HEADER + "2024-01-04,SELL,PEA,CW8.PA,,1,410,0,,\n"
    buy = (HEADER + "2024-01-03,DEPOSIT,PEA,,,,,,5000,\n"
           + "2024-01-04,BUY,PEA,CW8.PA,,1,400,0,,\n")
    parts = [('sell.csv', sell), ('buy.csv', buy)]
    if order:
        parts.reverse()
    body = preview(client, *parts).get_json()
    assert body['blocking'] == []

    done = commit(client, body['token'], create=[{'id': 'pea'}],
                  route=[{'name': 'PEA', 'to': 'pea'}])
    assert done.status_code == 201, done.get_json()
    assert len(events(opened)) == 3


OVERSOLD_CTO = (HEADER
                + "2024-05-02,DEPOSIT,CTO,,,,,,1000,\n"
                + "2024-05-03,BUY,CTO,AI.PA,,1,150,0,,\n"
                + "2024-06-03,SELL,CTO,AI.PA,,3,160,0,,\n")


def test_an_oversell_in_one_group_is_blocking(fresh):
    client, _ = fresh
    body = preview(client, ('pea.csv', PEA), ('cto.csv', OVERSOLD_CTO)).get_json()

    assert len(body['blocking']) == 1
    found = body['blocking'][0]
    assert (found['account'], found['symbol'], found['day'],
            found['wanted'], found['owned']) == ('CTO', 'AI.PA', '2024-06-03', 3.0, 1.0)


def test_an_oversell_into_an_account_to_create_refuses_the_commit(tmp_path, monkeypatch):
    from application import import_currency
    monkeypatch.setattr(import_currency, '_look_up', lambda symbol: 'EUR')
    client, opened = build_client_and_store(tmp_path, accounts="id,type,label\npea,PEA,PEA\n")
    try:
        body = preview(client, ('cto.csv', OVERSOLD_CTO)).get_json()
        assert [(b['account'], b['symbol'], b['day'], b['wanted'], b['owned'])
                for b in body['blocking']] == [('CTO', 'AI.PA', '2024-06-03', 3.0, 1.0)]

        done = commit(client, body['token'], create=[{'id': 'CTO'}])
        assert done.status_code == 409
        assert done.get_json()['type'].endswith('/problems/unreplayable-ledger')
        assert 'CTO' not in accounts(client)
        assert events(opened) == []
    finally:
        opened.close()


def test_a_validation_refusal_is_blocking_with_its_field(fresh):
    client, _ = fresh
    # A lookalike Cyrillic letter: the line reads, the validator refuses it.
    bad = HEADER + "2024-01-04,BUY,PEA,CW8.PА,,1,400,0,,\n"
    body = preview(client, ('pea.csv', bad)).get_json()
    assert body['blocking'], body
    assert body['blocking'][0]['field'] == 'symbol'
    assert body['blocking'][0]['detail'].startswith('Line 1 of pea.csv')


def test_the_commit_creates_the_accounts_and_writes_their_events(fresh):
    client, opened = fresh
    flat = model(client)
    body = preview(client, ('pea.csv', PEA), ('cto.csv', CTO)).get_json()

    done = commit(client, body['token'], create=[
        {'id': 'pea', 'label': 'PEA', 'taxation_model_id': flat, 'opened_on': '2024-01-03'},
        {'id': 'cto', 'label': 'CTO', 'taxation_model_id': flat, 'opened_on': '2024-05-02'}],
        route=[{'name': 'PEA', 'to': 'pea'}, {'name': 'CTO', 'to': 'cto'}])

    assert done.status_code == 201, done.get_json()
    assert done.get_json()['imported'] == 6
    assert done.get_json()['accounts_created'] == ['pea', 'cto']
    declared = accounts(client)
    assert (declared['pea']['taxation_model_id'], declared['pea']['opened_on'][:10]) == (
        flat, '2024-01-03')
    assert (declared['cto']['taxation_model_id'], declared['cto']['opened_on'][:10]) == (
        flat, '2024-05-02')
    assert sorted({account for account, *_ in events(opened)}) == ['cto', 'pea']
    assert len(client.get('/api/events').get_json()) == 6


@pytest.mark.parametrize('create, field', [
    ([{'id': 'a/b'}, {'id': 'cto'}], 'id'),
    ([{'id': 'pea', 'taxation_model_id': 'nope'}, {'id': 'cto'}], 'taxation_model_id'),
    ([{'id': 'pea', 'opened_on': '2024-02-30'}, {'id': 'cto'}], 'opened_on'),
])
def test_a_bad_account_to_create_refuses_everything(fresh, create, field):
    client, opened = fresh
    body = preview(client, ('pea.csv', PEA), ('cto.csv', CTO)).get_json()
    route = [{'name': 'PEA', 'to': create[0]['id']}, {'name': 'CTO', 'to': 'cto'}]

    done = commit(client, body['token'], create=create, route=route)

    assert done.status_code == 422
    assert done.get_json()['key'] == 'create'
    # The account and its field, so the form says it beside what was typed (#1775).
    assert (done.get_json()['account'], done.get_json()['field']) == (create[0]['id'], field)
    assert set(accounts(client)) <= {'default'}
    assert events(opened) == []


def test_an_account_name_that_is_no_id_needs_a_route(fresh):
    client, opened = fresh
    named = HEADER + "2024-01-03,DEPOSIT,PEA Bourso,,,,,,100,\n"
    body = preview(client, ('pea.csv', named)).get_json()

    without = commit(client, body['token'],
                     create=[{'id': 'pea-bourso', 'label': 'PEA Bourso'}])
    assert without.status_code == 422
    assert events(opened) == []

    done = commit(client, body['token'],
                  create=[{'id': 'pea-bourso', 'label': 'PEA Bourso'}],
                  route=[{'name': 'PEA Bourso', 'to': 'pea-bourso'}])
    assert done.status_code == 201, done.get_json()
    assert [account for account, *_ in events(opened)] == ['pea-bourso']


def test_two_unnamed_files_routed_to_one_account_write_a_shared_line_once(fresh):
    client, opened = fresh
    one = NO_ACCOUNT + "2024-01-03,DEPOSIT,,,,,,1000,\n2024-01-05,DEPOSIT,,,,,,20,\n"
    two = NO_ACCOUNT + "2024-01-05,DEPOSIT,,,,,,20,\n2024-02-01,DEPOSIT,,,,,,30,\n"
    body = preview(client, ('a.csv', one), ('b.csv', two)).get_json()
    assert [(a['name'], a['files']) for a in body['accounts']] == [(None, [0]), (None, [1])]
    # Two unnamed groups are two groups: nothing is a duplicate yet.
    assert body['counts']['duplicate'] == 0

    done = commit(client, body['token'], create=[{'id': 'pea'}],
                  route=[{'file': 0, 'to': 'pea'}, {'file': 1, 'to': 'pea'}])
    assert done.status_code == 201, done.get_json()
    assert done.get_json()['imported'] == 3
    assert done.get_json()['duplicate'] == 1
    assert len(events(opened)) == 3


def test_the_commit_refuses_what_it_cannot_route(tmp_path, monkeypatch):
    from application import import_currency
    monkeypatch.setattr(import_currency, '_look_up', lambda symbol: 'EUR')
    client, opened = build_client_and_store(tmp_path, accounts="id,type,label\npea,PEA,PEA\n")
    try:
        body = preview(client, ('cto.csv', CTO)).get_json()
        token = body['token']

        already = commit(client, token, create=[{'id': 'pea'}],
                         route=[{'name': 'CTO', 'to': 'pea'}])
        stray = commit(client, token, create=[{'id': 'CTO'}],
                       route=[{'name': 'ghost', 'to': 'CTO'}])
        idle = commit(client, token, create=[{'id': 'CTO'}, {'id': 'spare'}])
        nowhere = commit(client, token)

        assert (already.status_code, already.get_json()['key']) == (422, 'create')
        assert (already.get_json()['account'], already.get_json()['field']) == ('pea', 'id')
        assert (stray.status_code, stray.get_json()['key']) == (422, 'route')
        assert (idle.status_code, idle.get_json()['key']) == (422, 'create')
        assert (nowhere.status_code, nowhere.get_json()['key']) == (422, 'route')
        assert set(accounts(client)) <= {'default', 'pea'}
        assert events(opened) == []

        done = commit(client, token, create=[{'id': 'CTO'}])
        assert done.status_code == 201
        assert done.get_json()['accounts_created'] == ['CTO']
    finally:
        opened.close()


def test_the_currency_question_is_asked_per_file(fresh, monkeypatch):
    from application import import_currency
    client, opened = fresh
    monkeypatch.setattr(import_currency, '_look_up',
                        lambda symbol: 'USD' if symbol in ('AAPL', 'MSFT') else 'EUR')
    stated = ("date,event_type,account,symbol,quantity,unit_price,base_currency\n"
              "2024-01-04,BUY,PEA,AAPL,1,100,EUR\n")
    bare = ("date,event_type,account,symbol,isin,quantity,unit_price\n"
            "2024-01-04,BUY,PEA,MSFT,,1,200\n"
            "2024-01-05,BUY,PEA,,LU1681043599,1,10\n")
    body = preview(client, ('stated.csv', stated), ('bare.csv', bare)).get_json()

    assert body['foreign_lines'] == [{'symbol': 'MSFT', 'currency': 'USD', 'rows': 1}]
    unknown = [row for row in body['rows'] if row['status'] == 'unknown_security']
    assert [(row['file'], row['row']) for row in unknown] == [(1, 2)]

    done = commit(client, body['token'], create=[{'id': 'PEA'}],
                  associate=[{'file': 1, 'row': 2, 'security': 'CW8.PA'}],
                  foreign=[{'symbol': 'MSFT', 'currency': 'USD', 'amounts_in': 'base'}])
    assert done.status_code == 201, done.get_json()
    assert done.get_json()['imported'] == 3
    assert opened.query(
        "SELECT symbol, amounts_currency FROM event ORDER BY symbol") == [
        ('AAPL', None), ('CW8.PA', None), ('MSFT', 'EUR')]


def test_an_unreadable_line_must_be_skipped_to_commit(fresh):
    client, opened = fresh
    file = PEA + "not-a-day,DEPOSIT,PEA,,,,,,10,\n"
    body = preview(client, ('pea.csv', file)).get_json()

    refused = commit(client, body['token'], create=[{'id': 'PEA'}])
    assert (refused.status_code, refused.get_json()['key']) == (422, 'skip')
    assert events(opened) == []

    done = commit(client, body['token'], create=[{'id': 'PEA'}], skip=['unreadable'])
    assert done.status_code == 201
    assert done.get_json()['imported'] == 4
    assert done.get_json()['unreadable'] == 1


def test_a_lookup_that_fails_at_commit_refuses_unless_skipped(fresh, monkeypatch):
    from application import import_currency
    client, opened = fresh
    file = HEADER + "2024-01-04,BUY,PEA,ZZZ.PA,,1,10,0,,\n"
    body = preview(client, ('pea.csv', file)).get_json()
    assert body['rows'][0]['status'] == 'new'

    import_currency._LOOKED_UP.clear()
    monkeypatch.setattr(import_currency, '_look_up', lambda symbol: None)
    refused = commit(client, body['token'], create=[{'id': 'PEA'}])
    assert (refused.status_code, refused.get_json()['key']) == (422, 'skip')
    assert 'unknown_security' in refused.get_json()['detail']
    assert set(accounts(client)) <= {'default'}

    done = commit(client, body['token'], create=[{'id': 'PEA'}],
                  skip=['unknown_security'])
    # Nothing to write but the account: the line is left out, as agreed.
    assert done.status_code == 201
    assert done.get_json()['imported'] == 0
    assert done.get_json()['unknown_security'] == 1


def test_with_an_account_an_undeclared_name_stays_unreadable(tmp_path, monkeypatch):
    from application import import_currency
    monkeypatch.setattr(import_currency, '_look_up', lambda symbol: 'EUR')
    client, opened = build_client_and_store(tmp_path, accounts="id,type,label\npea,PEA,PEA\n")
    try:
        file = (HEADER + "2024-01-03,DEPOSIT,,,,,,,100,\n"
                + "2024-01-03,DEPOSIT,ghost,,,,,,100,\n")
        body = preview(client, ('pea.csv', file), account='pea').get_json()
        assert body['account_id'] == 'pea'
        assert [(row['status'], row['reason_code']) for row in body['rows']] == [
            ('new', None), ('unreadable', 'account_undeclared')]

        done = commit(client, body['token'], skip=['unreadable'])
        assert done.status_code == 201
        assert [account for account, *_ in events(opened)] == ['pea']
    finally:
        opened.close()


def test_nothing_new_imports_the_one_shot_route():
    import inspect

    from api import events as route
    from application import import_preview
    for function in (route.preview_import, route.commit_import, route._targets,
                     route._declare):
        assert 'import_events' not in inspect.getsource(function)
    assert 'import_events' not in inspect.getsource(import_preview)


def check(client, token, **body):
    return client.post('/api/events/import/check', json={'token': token, **body})


CTO_HOLDING = "id,type,label\ncto,CTO,CTO Degiro\n"
SALE = HEADER + "2025-07-10,SELL,CTO Degiro,AAPL,Apple,2,200.00,0.99,,\n"


@pytest.fixture
def holding(tmp_path, monkeypatch):
    """``cto`` holds 10 AAPL; a statement names it « CTO Degiro » (#1793)."""
    from application import import_currency
    monkeypatch.setattr(import_currency, '_look_up', lambda symbol: 'EUR')
    client, opened = build_client_and_store(tmp_path, accounts=CTO_HOLDING)
    for body in ({'date': '2025-01-02', 'event_type': 'DEPOSIT', 'account': 'cto',
                  'amount': 5000},
                 {'date': '2025-01-03', 'event_type': 'BUY', 'account': 'cto',
                  'symbol': 'AAPL', 'quantity': 10, 'unit_price': 150, 'fee': 0}):
        made = client.post('/api/events', json=body)
        assert made.status_code == 201, made.get_json()
    yield client, opened
    opened.close()


def test_a_sale_routed_to_the_account_holding_it_is_not_blocking(holding):
    client, opened = holding
    body = preview(client, ('cto.csv', SALE)).get_json()
    # Replayed as its own account, « CTO Degiro » holds nothing.
    assert [(b['account'], b['owned']) for b in body['blocking']] == [('CTO Degiro', 0.0)]

    routed = check(client, body['token'], route=[{'name': 'CTO Degiro', 'to': 'cto'}])
    assert routed.status_code == 200, routed.get_json()
    assert routed.get_json()['blocking'] == []
    # Sent to an account to create, it replays from empty: still refused.
    fresh_account = check(client, body['token'],
                          route=[{'name': 'CTO Degiro', 'to': 'cto-degiro'}])
    assert [b['account'] for b in fresh_account.get_json()['blocking']] == ['cto-degiro']

    done = commit(client, body['token'], route=[{'name': 'CTO Degiro', 'to': 'cto'}])
    assert done.status_code == 201, done.get_json()
    assert done.get_json()['imported'] == 1
    assert ('cto', 'SELL', 'AAPL') in [tuple(e[:3]) for e in events(opened)]


def test_two_groups_routed_to_one_account_that_oversell_it_are_blocking(holding):
    client, opened = holding
    other = HEADER + "2025-07-11,SELL,CTO,AAPL,Apple,10,210.00,0.99,,\n"
    body = preview(client, ('a.csv', SALE), ('b.csv', other)).get_json()
    route = [{'name': 'CTO Degiro', 'to': 'cto'}, {'name': 'CTO', 'to': 'cto'}]

    found = check(client, body['token'], route=route).get_json()['blocking']
    assert [(b['account'], b['symbol'], b['wanted'], b['owned']) for b in found] == [
        ('cto', 'AAPL', 10.0, 8.0)]

    before = len(events(opened))
    done = commit(client, body['token'], route=route)
    assert done.status_code == 409
    assert len(events(opened)) == before


def test_a_check_refuses_an_unknown_group_or_an_expired_token(holding):
    client, _ = holding
    body = preview(client, ('cto.csv', SALE)).get_json()
    wrong = check(client, body['token'], route=[{'name': 'PEA', 'to': 'cto'}])
    assert (wrong.status_code, wrong.get_json()['key']) == (422, 'route')
    assert check(client, 'gone').status_code == 404
