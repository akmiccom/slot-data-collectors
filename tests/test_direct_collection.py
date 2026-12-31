from dataclasses import replace
from datetime import date
from io import BytesIO
import json
from pathlib import Path
from unittest.mock import MagicMock

from PIL import Image
import pytest
import requests

from collectors.pscube.client import PscubeClient
from collectors.pscube.collector import PscubeCollector
from collectors.pscube.direct import collect_direct, dry_run, load_detail, validation_directory
from collectors.pscube.graph import GraphEstimate, GraphProfile
from collectors.pscube.metrics import MeteredSession, RequestMetrics
from collectors.pscube.unit_master import UnitEntry, UnitMaster, master_payload, write_json
from collectors.pscube import validation as v
from common.exceptions import FetchError
from jobs import validate_pscube_hall as cli
from tests.test_unit import HTML
from tests.test_unit_master import HALL, NOW

DAY = date(2026,9,21)
ENTRY = UnitEntry("0272", "テスト機種", NOW, True, "sample", 21.74)


def response(body, url):
    r = requests.Response()
    r.status_code = 200
    r.url = url
    r._content = body
    r._content_consumed = True
    r.encoding = "utf-8"
    r.headers["Content-Type"] = "application/json"
    return r


@pytest.fixture
def setup_http(monkeypatch):
    raw = json.loads((Path(__file__).parent / "fixtures/pscube_unit.json").read_text(encoding="utf-8"))
    raw["Graph"] = [{"YMD_biz":20260921,"title":"1日前","src":"a.png","legend":[]},
                    {"YMD_biz":20260920,"title":"2日前","src":"b.png","legend":[]}]
    session = MagicMock(spec=requests.Session)
    stream = BytesIO()
    Image.new("RGB", (800,730), "black").save(stream,format="PNG")
    session.get.side_effect = [response(HTML.encode(),HALL.unit_url(ENTRY.unit_no)),
        response(json.dumps(raw).encode(),HALL.base_url+'cgi-bin/nc-m06-001.php'),
        response(stream.getvalue(),HALL.base_url+'graph/a.png'),
        response(stream.getvalue(),HALL.base_url+'graph/b.png')]
    def estimate(path, day, unit):
        return GraphEstimate(day, unit, str(path), 800,730,selected_profile=GraphProfile(),estimated_medal=123,confidence="high")
    monkeypatch.setattr(v, "estimate_graph", estimate)
    client = PscubeClient(session=session,request_interval=0)
    return PscubeCollector(client), session


def run(tmp_path, collector, entries=None, days=None, **kwargs):
    return collect_direct(collector,HALL,entries or [ENTRY],days or [DAY],
                          tmp_path/'validation',tmp_path/'direct',annotate=False,**kwargs)


def test_two_days_share_unit_html_json_and_second_run_skips(tmp_path, setup_http):
    collector, session = setup_http
    report = run(tmp_path,collector,days=[DAY,date(2026,9,20)])
    metrics = report['metrics']
    assert metrics['machine_list_requests'] == 0
    assert metrics['unit_html_requests'] == metrics['unit_json_requests'] == 1
    assert metrics['graph_image_requests'] == 2 and metrics['http_requests_total'] == 4
    assert metrics['success_units'] == 1 and metrics['failed_units'] == 0
    assert session.get.call_count == 4
    text = (tmp_path/'direct/units/0272.json').read_text(encoding='utf-8')
    assert all(secret not in text for secret in ('fixture-key','fixture-i','graph_src','legend','a.png'))
    assert len(json.loads(text)['days']) == 4
    before = session.get.call_count
    report = run(tmp_path,collector,days=[DAY,date(2026,9,20)])
    assert report['metrics']['skipped_units'] == 1 and session.get.call_count == before
    assert report['metrics']['http_requests_total'] == 0
    assert report['returned_business_dates'] == {}


def test_cached_image_and_parsed_data_retry_without_http(tmp_path,setup_http):
    collector, session = setup_http
    run(tmp_path,collector)
    directory = validation_directory(HALL,ENTRY.machine_name,tmp_path/'validation')
    output = directory/'20260921_validation.csv'
    rows = v.read_rows(output)
    rows[0].update(status='graph_low_confidence',estimated_medal='',minrepo_medal='120')
    v.write_rows(output,rows)
    before = session.get.call_count
    report = run(tmp_path,collector)
    assert session.get.call_count == before
    assert report['reused_images'] == 1 and report['metrics']['success_units'] == 1
    assert v.read_rows(output)[0]['minrepo_medal'] == '120'


@pytest.mark.parametrize('status_code', [403, 429])
def test_failed_request_records_pending_and_stops_on_refusal(tmp_path,setup_http,status_code):
    collector, session = setup_http
    entries = [ENTRY, replace(ENTRY,unit_no='0273')]
    error_response = requests.Response()
    error_response.status_code=status_code
    session.get.side_effect = requests.HTTPError('fixture-secret',response=error_response)
    report = run(tmp_path,collector,entries=entries)
    assert report['stopped'] is True and session.get.call_count == 1
    assert report['not_processed_units'] == ['0273']
    pending=json.loads((tmp_path/'direct/pending.json').read_text())['pending']
    assert pending[0]['status']=='unit_fetch_failed' and pending[1]['status']=='not_acquired'
    assert 'fixture-secret' not in json.dumps(report)
    assert report['metrics']['http_requests_total'] == 1


@pytest.mark.parametrize('status_code', [403, 429])
def test_graph_refusal_stops_remaining_units_and_days(tmp_path,setup_http,status_code):
    collector, session = setup_http
    replies = list(session.get.side_effect)
    refused = requests.Response()
    refused.status_code = status_code
    session.get.side_effect = [*replies[:2], requests.HTTPError('fixture-secret', response=refused)]
    report = run(tmp_path,collector,entries=[ENTRY,replace(ENTRY,unit_no='0273')],days=[DAY,date(2026,9,20)])
    assert report['stopped'] and session.get.call_count == 3
    assert report['not_processed_units'] == ['0273']
    assert report['outcomes'][0]['records'][0]['status'] == 'graph_fetch_failed'
    assert report['metrics']['graph_image_requests'] == 1


def test_partial_image_cache_only_fetches_missing_image(tmp_path,setup_http):
    collector,session = setup_http
    replies = list(session.get.side_effect)
    session.get.side_effect = replies
    run(tmp_path,collector)
    # The second requested day has parsed data, but no image yet. A normal
    # HTML+JSON request refreshes its graph reference; the first image is reused.
    output = validation_directory(HALL,ENTRY.machine_name,tmp_path/'validation')/'20260921_validation.csv'
    rows = v.read_rows(output)
    rows[0]['status'] = 'graph_low_confidence'
    v.write_rows(output,rows)
    session.get.side_effect = [*replies[:2], replies[3]]
    report = run(tmp_path,collector,days=[DAY,date(2026,9,20)])
    assert report['metrics']['http_requests_total'] == 3
    assert report['metrics']['graph_image_requests'] == 1
    assert report['reused_images'] == 1


def test_machine_mismatch_is_recorded_without_graph_or_master_mutation(tmp_path,setup_http):
    collector, session = setup_http
    report=run(tmp_path,collector,entries=[replace(ENTRY,machine_name='old-name')])
    assert session.get.call_count==2
    assert report['master_mismatches'][0]['observed_machine_name']==ENTRY.machine_name
    assert report['outcomes'][0]['records'][0]['status']=='master_mismatch'


def test_returned_business_date_and_missing_day(tmp_path,setup_http):
    collector,session=setup_http
    report=run(tmp_path,collector,days=[date(2026,9,10)])
    assert session.get.call_count==2
    assert report['returned_business_dates']['0272']=='2026-09-22'
    assert report['outcomes'][0]['records'][0]['status']=='no_daily_data'


def test_dry_run_has_no_client_or_writes(tmp_path,monkeypatch,capsys):
    master=tmp_path/'master.json'
    write_json(master,master_payload(UnitMaster(HALL.key,NOW,[ENTRY])))
    monkeypatch.setattr(cli,'ROOT',tmp_path)
    monkeypatch.setattr(cli,'get_hall',lambda key:HALL)
    monkeypatch.setattr(cli,'configure_logging',lambda:None)
    monkeypatch.setattr(cli,'load_dotenv',lambda *args:None)
    def forbidden(*args,**kwargs):
        raise AssertionError('dry-run must not create a client')
    monkeypatch.setattr(cli,'PscubeClient',forbidden)
    assert cli.main(['--hall',HALL.key,'--mode','direct','--master',str(master),'--dates','20260921','--dry-run'])==0
    data=json.loads(capsys.readouterr().out)
    assert data['targets'][0]['url']==HALL.unit_url('0272')
    assert not (tmp_path/'debug').exists()


def test_invalid_cache_is_not_silently_used(tmp_path,setup_http):
    collector,_=setup_http
    run(tmp_path,collector)
    path=tmp_path/'direct/units/0272.json'
    data=json.loads(path.read_text(encoding='utf-8'))
    data['days'][0]['bb']=True
    write_json(path,data)
    with pytest.raises(ValueError):
        load_detail(path,HALL,'0272')


def test_owned_session_counts_redirect_sends_without_network(monkeypatch):
    def fake_send(adapter, request, **kwargs):
        r=response(b'',request.url)
        r.request=request
        if request.url.endswith('nc-v06-001.php'):
            r.status_code=302
            r.headers['Location']='nc-m06-001.php'
        return r
    monkeypatch.setattr(requests.adapters.HTTPAdapter,'send',fake_send)
    metrics=RequestMetrics()
    with MeteredSession(metrics) as session:
        prepared=requests.Request('GET',HALL.base_url+'cgi-bin/nc-v06-001.php').prepare()
        session.send(prepared)
    assert metrics.http_requests_total==2
    assert metrics.unit_html_requests==metrics.unit_json_requests==1
