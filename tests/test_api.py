"""Every route of the website's API, in the public and the internal view."""
import io
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pandas as pd
import pytest
from conftest import MISSING_ROW, ROWS, SPIKE, strain

import app as backend


@pytest.fixture
def client(sample, monkeypatch):
    monkeypatch.setenv('DATA_DIR', str(sample / 'data'))
    monkeypatch.setattr(backend, '_BACKEND_DIR', str(sample / 'backend'))
    monkeypatch.setattr(backend, 'INTERNAL_PAGES', False)
    return backend.app.test_client()


@pytest.fixture
def internal(client, monkeypatch):
    monkeypatch.setattr(backend, 'INTERNAL_PAGES', True)
    return client


# Public and internal views

def test_health(client):
    reply = client.get('/health')
    assert reply.status_code == 200
    assert reply.json == {'status': 'ok', 'service': 'brent-backend', 'datasets_available': 2}


@pytest.mark.parametrize('method, url', [('get', '/analysis-files'), ('get', '/dataaaa-analysis?source=b27'), ('post', '/chatbot/ask')])
def test_public_site_hides_internal_routes(client, method, url):
    assert client.get('/site-config').json == {'internalPages': False}
    assert getattr(client, method)(url).status_code == 404


def test_internal_view_is_announced(internal):
    assert internal.get('/site-config').json == {'internalPages': True}


# Monitor

@pytest.mark.parametrize('pier, bridge', [(1, 'U.S. Grant Bridge'), (4, 'Ironton-Russell Bridge (B27)')])
def test_plot_data_matches_the_file(client, pier, bridge):
    data = client.get(f'/plot-data?pier={pier}').json
    assert data['source_bridge'] == bridge
    assert len(data['timestamps']) == len(data['status']) == ROWS
    expected = [None if i == MISSING_ROW else strain(i) for i in range(ROWS)]
    assert data['strains']['Strain(1)'] == expected
    assert data['temperatures']['TT(1)'][0] == 20


def test_plot_data_is_thinned_evenly(client):
    data = client.get('/plot-data?pier=4&max_points=60').json
    assert data['downsample_step'] == 4 and data['original_points'] == ROWS
    assert data['strains']['Strain(1)'] == [strain(i) for i in range(0, ROWS, 4)]


@pytest.mark.parametrize('route', ['/plot-data', '/export-filtered-data'])
def test_unknown_or_missing_location(client, route):
    assert client.get(f'{route}?pier=../../etc').status_code == 400
    assert client.get(f'{route}?pier=5').status_code == 404  # known location, no file


def test_export_keeps_only_the_chosen_dates(client):
    reply = client.get('/export-filtered-data?pier=4&plotType=strain&selectedSensors=Strain(1)'
                       '&startDate=2016-04-02T00:00&endDate=2016-04-02T23:00')
    table = pd.read_csv(io.StringIO(reply.json['csv']))
    assert table['TIMESTAMP'].iloc[0] == '2016-04-02 00:00:00'
    assert table['Strain(1)'].tolist() == [strain(i) for i in range(24, 48)]
    assert reply.json['filename'] == 'strain_location4_20160402_to_20160402.csv'


@pytest.mark.parametrize('query', [
    'plotType=strain', 'plotType=strain&selectedSensors=Strain(99)', 'plotType=other', 'startDate=notadate',
])
def test_export_rejects_bad_choices(client, query):
    assert client.get(f'/export-filtered-data?pier=4&{query}').status_code == 400


# Data Analysis

def test_analysis_files_lists_what_is_there(internal):
    reply = internal.get('/analysis-files').json
    assert [f['id'] for f in reply['files']] == ['b27', 'grant']
    assert reply['default'] == 'b27'


@pytest.mark.parametrize('model', ['autoencoder', 'lstm'])
def test_model_flags_the_jump(internal, model):
    """Train for real on the made-up data. Only the jump in the last 20% is flagged."""
    reply = internal.get(f'/dataaaa-analysis?source=b27&model_type={model}&sequence_length=6')
    assert reply.status_code == 200
    result = reply.json['sensors'][0]['autoencoder_80_20']
    assert result['status'] == 'ok', result['reason']
    assert result['train_points'] + result['test_points'] == ROWS - 1  # the error code is dropped from training
    flagged = {int(p['record_no']) for p in result['anomaly_points']}
    assert flagged & set(SPIKE)
    # A 6-reading window still holds part of the jump up to 5 readings later.
    assert flagged <= set(range(SPIKE.start, SPIKE.stop + 5))


@pytest.mark.parametrize('query, status', [
    ('source=nope', 404), ('model_type=other', 400), ('sequence_length=2', 400), ('sequence_length=1000', 400),
    ('sequence_length=x', 400), ('bottleneck_dim=12&sequence_length=12', 400), ('cutoff_date=notadate', 400), ('num_layers=99', 400),
])
def test_analysis_rejects_bad_settings(internal, query, status):
    assert internal.get(f'/dataaaa-analysis?{query}').status_code == status


# Bridgebot's route

def test_chatbot_forwards_the_question(internal, monkeypatch):
    received = []

    class FakeBridgebot(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append((self.path, json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"answer": "hello"}')

        def log_message(self, *args):
            pass

    server = HTTPServer(('127.0.0.1', 0), FakeBridgebot)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(backend, 'BRIDGEBOT_URL', f'http://127.0.0.1:{server.server_port}')
    try:
        reply = internal.post('/chatbot/ask', json={'question': 'Hi?'})
    finally:
        server.shutdown()
        server.server_close()
    assert reply.status_code == 200 and reply.json == {'answer': 'hello'}
    assert received == [('/ask', {'question': 'Hi?', 'history': None})]


def test_chatbot_offline_and_empty(internal, monkeypatch):
    monkeypatch.setattr(backend, 'BRIDGEBOT_URL', 'http://127.0.0.1:1')
    assert internal.post('/chatbot/ask', json={'question': 'Hi?'}).status_code == 503
    assert internal.post('/chatbot/ask', json={'question': ' '}).status_code == 400
