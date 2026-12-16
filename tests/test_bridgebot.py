"""Bridgebot's lookups and wording. A fake model stands in for Ollama, so these
tests check the code around the models, not how well the models answer."""
import json
import sys
import threading
import types
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest
from conftest import strain

from agent import data, planner
from agent.facts import dates_in, sensors_in
from agent.tools import risk_score


@pytest.fixture(autouse=True)
def sample_files(sample, monkeypatch):
    monkeypatch.setattr(data, 'GRANT_CSV', sample / 'data/endpier1/dataaaa1.csv')
    monkeypatch.setattr(data, 'B27_CSV', sample / 'data/endpier4/B27.csv')
    monkeypatch.setattr(data, 'WINDOWS_CSV', sample / 'results/model_comparison_windows.csv')
    monkeypatch.setattr(data, 'CONSTRUCTION_CSV', sample / 'results/construction_log.csv')
    cached = (data.grant_series, data.b27_series, data.window_rows)
    for read in cached:
        read.cache_clear()
    yield
    for read in cached:
        read.cache_clear()


@pytest.fixture
def model(monkeypatch):
    """Replaces the language model: it plans the given lookups, then writes `text`."""
    def use(*tools, in_scope=True, text='', **plan):
        plan = {'in_scope': in_scope, 'tools': list(tools), 'sensor_id': '', 'start': '', 'end': '',
                'variant': 'lstm_new_threshold', 'thesis_query': '', **plan}
        monkeypatch.setattr(planner, '_chat', lambda messages, schema=None, model=None: {
            'message': {'content': json.dumps(plan) if schema else text}})
    return use


@pytest.mark.parametrize('text, expected', [
    ('in April 2016', ('2016-04-01', '2016-04-30')),
    ('on 12 April 2007', ('2007-04-12', '2007-04-12')),
    ('April 3, 2016', ('2016-04-03', '2016-04-03')),
    ('3 to 9 April 2016', ('2016-04-03', '2016-04-09')),
    ('2016-04-01 to 2016-04-05', ('2016-04-01', '2016-04-05')),
    ('early April 2016', None),
    ('what is an LSTM?', None),
])
def test_dates_in(text, expected):
    assert dates_in(text) == expected


def test_sensors_in():
    assert sensors_in('B27 strain 4 and TT(2)') == (['B27 Strain(4)', 'B27 TT(2)'], True)
    assert sensors_in('U.S. Grant Strain(5)') == (['Grant Strain(5)'], True)
    assert sensors_in('Strain(4)') == (['Strain(4)'], False)


def test_flagged_dates_come_from_the_saved_results(model):
    model('get_anomalies')
    result = planner.run_planner('Was B27 Strain(1) flagged in April 2016?')
    assert result['answer'] == (
        'B27 Strain(1) was flagged on 2 days from 2016-04-01 to 2016-04-30 by the LSTM detector: '
        '2016-04-09, 2016-04-10. At its peak, the error was 2.50 times the threshold.')


def test_average_is_calculated_from_the_file(model):
    model('get_readings')
    answer = planner.run_planner('Average B27 Strain(1) on 2 April 2016?')['answer']
    day = [strain(i) for i in range(24, 48)]
    assert f'average {round(sum(day) / 24, 4)}, lowest {min(day)}' in answer
    assert f'highest {max(day)}' in answer and 'from 24 readings' in answer


def test_construction_is_marked_approximate(model):
    model('get_construction_events')
    answer = planner.run_planner('What work was under way in April 2016?')['answer']
    assert 'Falsework Removal (2016-04-08 to 2016-04-20)' in answer and 'approximate' in answer


def test_risk_score():
    risk = risk_score('B27 Strain(1)', '2016-04-01', '2016-04-30')
    # 0.40 x 2.5/3 (error) + 0.25 x 1/4 (windows) + 0.20 x 1/3 (neighbours) + 0.15 (construction)
    assert risk['score'] == 0.613 and risk['level'] == 'medium'
    assert risk['components']['neighbors'] == ['Strain(2)']
    assert risk_score('Grant Strain(1)', '2016-04-01', '2016-04-30')['level'] == 'insufficient data'


def test_asks_which_bridge(model):
    model('get_readings')
    assert planner.run_planner('Average Strain(1) on 2 April 2016?')['answer'].startswith('Which bridge do you mean')


def test_declines_other_topics(model):
    model(in_scope=False)
    assert planner.run_planner('Who won the tennis final?')['answer'] == planner.DECLINE


def test_thesis_answer_names_its_source(model, monkeypatch):
    passages = [{'heading': 'Chapter 4', 'text': 'Training uses 80% of the data.'}]
    monkeypatch.setitem(sys.modules, 'search', types.SimpleNamespace(search=lambda query, k: passages))
    model('search_thesis', text='It uses 80% of the data.')
    result = planner.run_planner('How is the model trained?')
    assert result['answer'] == 'It uses 80% of the data.' and result['sources'] == ['Chapter 4']


def test_model_failure_is_reported(monkeypatch):
    def broken(*args, **kwargs):
        raise OSError('Ollama is not running')
    monkeypatch.setattr(planner, '_chat', broken)
    result = planner.run_planner('Was B27 Strain(1) flagged in April 2016?')
    assert result['answer'] == '' and 'planning failed' in result['error']


@pytest.fixture
def service(model, monkeypatch, tmp_path):
    """The real Bridgebot web service on a free port, without the search index."""
    monkeypatch.setitem(sys.modules, 'search', types.SimpleNamespace(search=lambda query, k: []))
    monkeypatch.delitem(sys.modules, 'bridgebot_server', raising=False)
    import bridgebot_server
    monkeypatch.setattr(bridgebot_server, 'LOG', tmp_path / 'log.jsonl')
    server = ThreadingHTTPServer(('127.0.0.1', 0), bridgebot_server.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def ask(body):
        request = urllib.request.Request(f'http://127.0.0.1:{server.server_port}/ask', data=json.dumps(body).encode())
        try:
            with urllib.request.urlopen(request, timeout=10) as reply:
                return reply.status, json.loads(reply.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())
    yield ask
    server.shutdown()
    server.server_close()
    sys.modules.pop('bridgebot_server', None)


def test_service(service, model, monkeypatch):
    model('get_construction_events')
    status, reply = service({'question': 'What work was under way in April 2016?'})
    assert status == 200 and 'Falsework Removal' in reply['answer']
    assert service({'question': ''})[0] == 400
    assert service({'question': 'x' * 501})[0] == 400
    assert service({})[0] == 400
    monkeypatch.setattr(planner, '_chat', lambda *a, **k: 1 / 0)
    assert service({'question': 'Hi?'})[0] == 502
