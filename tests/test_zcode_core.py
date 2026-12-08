import asyncio
import copy
import json
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from zcode_gateway.app import create_app
from zcode_gateway.config import Config, ClientKey, Fingerprint, GLM54ReasoningConfig
from zcode_gateway.credential_cipher import decrypt_aes_gcm
from zcode_gateway.pool import Account, AccountState, PoolManager, Router
from zcode_gateway.quota import parse_balance
from zcode_gateway.registry import Registry
from zcode_gateway.service import ChatService, UpstreamFailure, NoAccountsAvailable
from zcode_gateway.store import Store, JsonlCapture
from zcode_gateway.tokens import TokenManager
from zcode_gateway.upstream import build_headers, iter_sse_events
from zcode_gateway.zcode_bootstrap import ZCODE_OUTPUT_STYLE, DISCUSS_BEFORE_DIVERGING, EXECUTION_PACING
from zcode_gateway.zcode_protocol import build_body, OpenAITranslator, MessageAccumulator, usage_openai
from zcode_gateway.device_auth import DeviceLogin
from tests_fixtures import sample_sse, sample_events, FakeClient, FakeResponse, frame

@pytest.fixture
def cfg(tmp_path):
    config=Config()
    config.accounts.dir=str(tmp_path/'accounts')
    config.accounts.pool_file=str(tmp_path/'pool.json')
    config.store.sqlite_path=str(tmp_path/'gateway.db')
    config.logging.capture_dir=str(tmp_path/'logs')
    config.logging.capture=False
    config.pool.balance_poll_seconds=0
    config.pool.acquire_wait_seconds=0
    config.server.admin_key='test-admin'
    config.server.client_keys=[ClientKey(key='test-client')]
    return config

@pytest.fixture
def service(cfg):
    pool=PoolManager(cfg.pool,[Account(id='one',access_token='test-token')])
    store=Store(cfg.store.sqlite_path)
    class FakeTokens:
        async def refresh(self, account, force=False, *, expected_credentials=None): return False
    svc=ChatService(cfg,pool,FakeTokens(),FakeClient(),Registry(),store,JsonlCapture(cfg.logging.capture_dir,False))
    yield svc
    store.close()

@pytest.mark.parametrize('effort,expected', [('minimal','low'),('low','low'),('medium','high'),('high','high'),('xhigh','max'),('max','max')])
def test_effort_mapping(effort,expected):
    body=build_body({'model':'GLM-5.4','messages':[{'role':'user','content':'hi'}],'reasoning_effort':effort})
    assert body['output_config']['effort']==expected
    assert body['thinking']=={'type':'enabled'}
    assert body['max_tokens']==128000
    assert 'stream_options' not in body


@pytest.mark.parametrize('native', [False, True])
@pytest.mark.parametrize('effort,expected', [('low', 'low'), ('high', 'high'), ('max', 'high'),
                                           ('light', 'low'), ('ultra', 'high'), (None, 'high')])
def test_glm54_effort_ceiling_across_dialects(native, effort, expected):
    request = {'messages': [{'role': 'user', 'content': 'hi'}], 'thinking': {'type': 'adaptive'}}
    if effort is not None:
        request['output_config'] = {'effort': effort, 'extra': 'preserve'}
    payload = {'model': 'GLM-5.4', '_anthropic': request} if native else {'model': 'GLM-5.4', **request}
    original = copy.deepcopy(payload)
    body = build_body(payload, glm54_reasoning={'enabled': True, 'max_effort': 'high'})
    assert body['output_config']['effort'] == expected
    assert body['thinking']['type'] == 'enabled'
    if native and effort is not None:
        assert body['output_config']['extra'] == 'preserve'
    assert payload == original


@pytest.mark.parametrize('native', [False, True])
@pytest.mark.parametrize('disabled', [
    {'thinking': {'type': 'disabled'}}, {'thinking': {'type': False}},
    {'thinking': {'type': 'off'}}, {'enable_thinking': False},
    {'reasoning': {'enabled': False}}, {'reasoning_effort': 'none'},
])
def test_glm54_disabled_maps_to_low_only_with_policy(native, disabled):
    request = {'messages': [{'role': 'user', 'content': 'hi'}], **disabled}
    payload = {'model': 'GLM-5.4', '_anthropic': request} if native else {'model': 'GLM-5.4', **request}
    body = build_body(payload, glm54_reasoning={'enabled': True})
    assert body['thinking']['type'] == 'enabled'
    assert body['output_config']['effort'] == 'low'
    assert not any(key in body for key in ('enable_thinking', 'reasoning', 'reasoning_effort'))


@pytest.mark.parametrize('native', [False, True])
@pytest.mark.parametrize('history', ['follow_client', 'clear', 'preserve'])
@pytest.mark.parametrize('client_value', [None, False, True])
def test_glm54_thinking_history_override(native, history, client_value):
    thinking = {'type': 'enabled'}
    if client_value is not None:
        thinking['clear_thinking'] = client_value
    request = {'messages': [{'role': 'user', 'content': 'hi'}], 'thinking': thinking}
    payload = {'model': 'GLM-5.4', '_anthropic': request} if native else {'model': 'GLM-5.4', **request}
    body = build_body(payload, glm54_reasoning={'enabled': True, 'thinking_history': history})
    expected = client_value if history == 'follow_client' else history == 'clear'
    assert body['thinking'].get('clear_thinking') is expected
    assert ('clear_thinking' in body['thinking']) is (expected is not None)


@pytest.mark.parametrize('native', [False, True])
def test_glm54_policy_off_preserves_native_effort_and_client_history(native):
    request = {'messages': [{'role': 'user', 'content': 'hi'}],
               'thinking': {'type': 'enabled', 'clear_thinking': False},
               'output_config': {'effort': 'max'}}
    payload = {'model': 'GLM-5.4', '_anthropic': request} if native else {'model': 'GLM-5.4', **request}
    body = build_body(payload, glm54_reasoning={'enabled': False, 'max_effort': 'low', 'thinking_history': 'clear'})
    assert body['output_config']['effort'] == 'max'
    assert body['thinking']['clear_thinking'] is False


@pytest.mark.parametrize('native', [False, True])
def test_discuss_guidance_independent_and_not_duplicated(native):
    request = {'messages': [{'role': 'user', 'content': 'hi'}]}
    if native:
        request['system'] = 'Caller system instructions'
    payload = {'model': 'GLM-5.4', '_anthropic': request} if native else {'model': 'GLM-5.4', **request}
    original = copy.deepcopy(payload)
    policy = {'enabled': False, 'discuss_before_diverging': True}
    body = build_body(payload, glm54_reasoning=policy)
    assert len(body['system']) == 3
    assert body['system'][-1]['text'].count(DISCUSS_BEFORE_DIVERGING) == 1
    if native:
        assert 'Caller system instructions' in body['system'][-1]['text']
    again = build_body({'model': 'GLM-5.4', '_anthropic': body}, glm54_reasoning=policy)
    assert again['system'] == body['system']
    assert payload == original


def test_glm54_policy_leaves_flash_unchanged():
    payload = {'model': 'GLM-5.3-Flash', 'messages': [{'role': 'user', 'content': 'hi'}],
               'reasoning_effort': 'max'}
    policy = {'enabled': True, 'max_effort': 'low', 'thinking_history': 'clear',
              'discuss_before_diverging': True, 'execution_pacing': True}
    body = build_body(payload, glm54_reasoning=policy)
    assert body['output_config']['effort'] == 'max'
    assert 'clear_thinking' not in body['thinking']
    assert DISCUSS_BEFORE_DIVERGING not in body['system'][-1]['text']
    assert EXECUTION_PACING not in body['system'][-1]['text']
    with pytest.raises(ValueError, match='disabling reasoning'):
        build_body({**payload, 'reasoning_effort': 'none'}, glm54_reasoning=policy)


def test_discuss_guidance_with_identity_only_bootstrap():
    from zcode_gateway.zcode_bootstrap import ZCODE_IDENTITY

    policy = {'discuss_before_diverging': True}
    body = build_body({'model': 'GLM-5.4', 'messages': [{'role': 'user', 'content': 'hi'}]},
                      harness=False, glm54_reasoning=policy)
    assert body['system'][0]['text'] == ZCODE_IDENTITY
    assert body['system'][1]['text'] == DISCUSS_BEFORE_DIVERGING
    again = build_body({'model': 'GLM-5.4', '_anthropic': body}, harness=False, glm54_reasoning=policy)
    assert again['system'] == body['system']


@pytest.mark.parametrize('ceiling', ['low', 'high', 'max'])
def test_glm54_native_missing_effort_uses_capped_default(ceiling):
    payload = {'model': 'GLM-5.4', '_anthropic': {'messages': [{'role': 'user', 'content': 'hi'}],
               'thinking': {'type': 'enabled'}}}
    body = build_body(payload, default_effort='max', glm54_reasoning={'enabled': True, 'max_effort': ceiling})
    assert body['output_config']['effort'] == ceiling


def test_glm54_policy_preserves_native_tool_history_and_thinking():
    native = {'thinking': {'type': 'enabled', 'budget_tokens': 4096}, 'messages': [
        {'role': 'assistant', 'content': [{'type': 'thinking', 'thinking': 'previous', 'signature': 'opaque'},
          {'type': 'tool_use', 'id': 'call', 'name': 'read', 'input': {'path': 'a'}}]},
        {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'call', 'content': 'result'}]}]}
    body = build_body({'model': 'GLM-5.4', '_anthropic': native}, cache_control=False,
                      glm54_reasoning={'enabled': True, 'thinking_history': 'clear'})
    assert body['messages'] == native['messages']
    assert body['thinking'] == {'type': 'enabled', 'budget_tokens': 4096, 'clear_thinking': True}


def test_reasoning_policy_uses_resolved_model_and_live_config(service):
    service.registry.aliases['custom-model'] = 'GLM-5.4'
    service.cfg.models.glm54_reasoning = GLM54ReasoningConfig(enabled=True, max_effort='low')
    payload = {'model': 'custom-model', 'messages': [{'role': 'user', 'content': 'hi'}],
               'reasoning_effort': 'max'}
    assert service._build(payload)['output_config']['effort'] == 'low'
    service.cfg.models.glm54_reasoning.max_effort = 'high'
    assert service._build(payload)['output_config']['effort'] == 'high'
    assert service._build({**payload, 'model': 'GLM-5.3-Flash'})['output_config']['effort'] == 'max'


def test_reasoning_policy_does_not_resolve_routing_candidate_twice(service):
    service.registry.aliases.update({'custom': 'GLM-5.4', 'GLM-5.4': 'GLM-5.3-Flash'})
    service.cfg.models.glm54_reasoning = GLM54ReasoningConfig(
        enabled=True, max_effort='low', thinking_history='clear', discuss_before_diverging=True)
    candidate = service.registry.resolve('custom')
    payload = {'model': candidate, 'messages': [{'role': 'user', 'content': 'hi'}],
               'reasoning_effort': 'max'}
    body = service._build(payload, model=candidate)
    assert body['model'] == 'GLM-5.4'
    assert body['output_config']['effort'] == 'low'
    assert body['thinking']['clear_thinking'] is True
    assert DISCUSS_BEFORE_DIVERGING in body['system'][-1]['text']


@pytest.mark.parametrize('thinking', [None, {'type': 'enabled'}])
def test_glm54_null_native_options_use_capped_default(thinking):
    body = build_body({'model': 'GLM-5.4', '_anthropic': {
        'messages': [{'role': 'user', 'content': 'hi'}], 'thinking': thinking,
        'output_config': None}}, default_effort='max',
        glm54_reasoning={'enabled': True, 'max_effort': 'high'})
    assert body['output_config']['effort'] == 'high'
    assert body['thinking']['type'] == 'enabled'


@pytest.mark.parametrize('role', ['system', 'developer'])
def test_discuss_guidance_already_in_openai_instructions_is_not_duplicated(role):
    body = build_body({'model': 'GLM-5.4', 'messages': [
        {'role': role, 'content': DISCUSS_BEFORE_DIVERGING}, {'role': 'user', 'content': 'hi'}]},
        glm54_reasoning={'discuss_before_diverging': True})
    assert json.dumps(body).count('Discuss Before Diverging') == 1


def test_discuss_guidance_already_in_native_system_turn_is_not_duplicated():
    body = build_body({'model': 'GLM-5.4', '_anthropic': {'messages': [
        {'role': 'system', 'content': DISCUSS_BEFORE_DIVERGING}, {'role': 'user', 'content': 'hi'}]}},
        glm54_reasoning={'discuss_before_diverging': True})
    assert json.dumps(body).count('Discuss Before Diverging') == 1


@pytest.mark.parametrize('native', [False, True])
@pytest.mark.parametrize('harness', [False, True])
@pytest.mark.parametrize('discuss', [False, True])
def test_execution_pacing_independent_and_idempotent(native, harness, discuss):
    request = {'messages': [{'role': 'user', 'content': 'hi'}]}
    if native:
        request['system'] = 'Preserve caller instructions'
    payload = {'model': 'GLM-5.4', '_anthropic': request} if native else {'model': 'GLM-5.4', **request}
    original = copy.deepcopy(payload)
    policy = {'enabled': False, 'execution_pacing': True, 'discuss_before_diverging': discuss}
    baseline = build_body(payload, harness=harness)
    body = build_body(payload, harness=harness, glm54_reasoning=policy)
    assert body['messages'] == baseline['messages']
    assert body['thinking'] == baseline['thinking']
    assert body.get('output_config') == baseline.get('output_config')
    system = '\n'.join(block['text'] for block in body['system'])
    assert system.count(EXECUTION_PACING) == 1
    assert (DISCUSS_BEFORE_DIVERGING in system) is discuss
    if harness:
        assert len(body['system']) == 3
    if native:
        assert 'Preserve caller instructions' in system
    again = build_body({'model': 'GLM-5.4', '_anthropic': body}, harness=harness, glm54_reasoning=policy)
    assert again['system'] == body['system']
    assert payload == original


@pytest.mark.parametrize('role', ['system', 'developer'])
def test_execution_pacing_in_client_instructions_not_duplicated(role):
    body = build_body({'model': 'GLM-5.4', 'messages': [
        {'role': role, 'content': EXECUTION_PACING}, {'role': 'user', 'content': 'hi'}]},
        glm54_reasoning={'execution_pacing': True, 'discuss_before_diverging': True})
    assert json.dumps(body).count('# Execution Pace') == 1
    assert DISCUSS_BEFORE_DIVERGING in body['system'][-1]['text']


def test_execution_pacing_off_by_default_and_updates_live(service):
    payload = {'model': 'GLM-5.4', 'messages': [{'role': 'user', 'content': 'hi'}]}
    assert EXECUTION_PACING not in json.dumps(service._build(payload))
    service.cfg.models.glm54_reasoning.execution_pacing = True
    assert EXECUTION_PACING in service._build(payload)['system'][-1]['text']
    assert EXECUTION_PACING not in json.dumps(service._build({**payload, 'model': 'GLM-5.3-Flash'}))
    service.cfg.models.glm54_reasoning.execution_pacing = False
    assert EXECUTION_PACING not in json.dumps(service._build(payload))

def test_native_blocks_preserved():
    native={'model':'glm-5.4','messages':[{'role':'assistant','content':[
        {'type':'thinking','thinking':'previous','signature':'opaque'},
        {'type':'tool_use','id':'call','name':'read','input':{'path':'a'}}]},
        {'role':'user','content':[{'type':'tool_result','tool_use_id':'call','content':'result'}]}],
        'system':[{'type':'text','text':'system','cache_control':{'type':'ephemeral'}}],
        'thinking':{'type':'enabled'},'output_config':{'effort':'high'},'metadata':{'user_id':'opaque'}}
    body=build_body({'model':'GLM-5.4','_anthropic':native})
    # 4.0.0 marks the newest user block ephemeral, so only that block gains a
    # key; thinking, signature, tool_use and tool_result stay byte-identical.
    assert body['messages'][0]==native['messages'][0]
    assert {k: v for k, v in body['messages'][1]['content'][0].items() if k != 'cache_control'} == native['messages'][1]['content'][0]
    assert body['messages'][1]['content'][0]['cache_control']=={'type':'ephemeral'}
    assert body['system'][2]['text'].endswith(native['system'][0]['text'])
    assert body['metadata']==native['metadata']
    assert native['model']=='glm-5.4'

def test_tools_images_and_stop():
    body=build_body({'model':'GLM-5.4','messages':[
        {'role':'system','content':'system'},
        {'role':'user','content':[{'type':'image_url','image_url':{'url':'data:image/png;base64,AAAA'}}]},
        {'role':'assistant','content':None,'tool_calls':[{'id':'call','type':'function','function':{'name':'read','arguments':'{"path":"a"}'}}]},
        {'role':'tool','tool_call_id':'call','content':'one'},
        {'role':'tool','tool_call_id':'other','content':'two'}],
        'tools':[{'type':'function','function':{'name':'read','parameters':{'type':'object'}}}],
        'tool_choice':'required','parallel_tool_calls':False,'stop':'END'})
    assert body['system'][2]['text']==ZCODE_OUTPUT_STYLE
    assert body['messages'][0]=={'role':'system','content':[{'type':'text','text':'system'}]}
    assert body['messages'][1]['content'][0]['source']['type']=='base64'
    assert body['messages'][1]['content'][1]['text']=='[Image: source: image.png]'
    assert 'cache_control' not in body['messages'][1]['content'][1]
    assert body['messages'][2]['content'][0]['input']=={'path':'a'}
    assert len(body['messages'][3]['content'])==2
    assert body['messages'][3]['content'][-1]['cache_control']=={'type':'ephemeral'}
    assert body['messages'][3]['content'][-1]['tool_use_id']=='other'
    assert body['tool_choice']=={'type':'any','disable_parallel_tool_use':True}
    assert body['stop_sequences']==['END']

def test_zcode_headers():
    headers=build_headers('Bearer fake-token',Fingerprint(device_mid='test-device'))
    assert headers['authorization']=='Bearer fake-token'
    assert headers['x-api-key']=='fake-token'
    assert headers['anthropic-beta']=='mid-conversation-system-2026-04-07'
    assert headers['x-device-mid']=='test-device'
    assert headers['http-referer']=='https://zcode.z.ai'
    assert headers['accept-language']=='*'
    assert headers['sec-fetch-mode']=='cors'
    assert 'x-device-mid' not in build_headers('fake-token',Fingerprint(device_mid='test-device'),include_device_mid=False)
    assert headers['x-zcode-app-version']=='4.0.0'
    assert headers['x-zcode-query-source']=='main_turn'
    assert 'x-core-version' not in headers

def test_multiline_sse():
    assert iter_sse_events('event: ping\r\ndata: {\r\ndata: "type":"ping"\r\ndata: }\r\n\r\n')==[{'type':'ping'}]


@pytest.mark.parametrize('model,with_thinking', [('GLM-5.4', False), ('GLM-5.3-Flash', True)])
def test_desktop_420_stream_shape(model, with_thinking):
    events = sample_events()
    events[0]['message']['model'] = model
    if not with_thinking:
        events = [events[0], *events[5:]]
        for event in events:
            if 'index' in event:
                event['index'] = 0
    events.insert(1, {'type': 'ping'})
    events[-2]['usage'] = {
        'input_tokens': 4, 'output_tokens': 2, 'cache_read_input_tokens': 8,
        'server_tool_use': {'web_search_requests': 0}, 'service_tier': 'standard',
    }
    native = MessageAccumulator()
    translator = OpenAITranslator(model, include_usage=True)
    chunks = []
    for event in iter_sse_events(b''.join(map(frame, events)).decode()):
        native.feed(event)
        chunks.extend(translator.feed(event))
    result = native.finish()
    assert native.stopped and result['stop_reason'] == 'end_turn'
    assert result['content'][-1]['text'] == 'hello'
    assert result['usage']['server_tool_use'] == {'web_search_requests': 0}
    deltas = [choice['delta'] for chunk in chunks for choice in chunk['choices']]
    assert ''.join(delta.get('content', '') for delta in deltas) == 'hello'
    assert any('reasoning_content' in delta for delta in deltas) is with_thinking
    if with_thinking:
        assert result['content'][0]['signature'] == 'opaque_signature'
    assert chunks[-2]['choices'][0]['finish_reason'] == 'stop'
    assert chunks[-1]['usage']['total_tokens'] == 14
    assert chunks[-1]['usage']['prompt_tokens_details'] == {'cached_tokens': 8}

@pytest.mark.parametrize('limit', [0, -1, False, '32'])
def test_invalid_token_limits_rejected(limit):
    with pytest.raises(ValueError):
        build_body({'model':'GLM-5.4','messages':[{'role':'user','content':'hi'}],'max_tokens':limit})

@pytest.mark.parametrize('fixture', sorted((Path(__file__).parent/'fixtures').glob('*.json')))
def test_six_capture_variants(fixture):
    captured=json.loads(fixture.read_text(encoding='utf-8'))
    native=MessageAccumulator()
    # The usage chunk is opt-in (stream_options.include_usage), as in OpenAI's API.
    translator=OpenAITranslator(captured['model'], include_usage=True)
    plain=OpenAITranslator(captured['model'])
    chunks=[]
    plain_chunks=[]
    for event in captured['events']:
        native.feed(event)
        chunks.extend(translator.feed(event))
        plain_chunks.extend(plain.feed(event))
    result=native.finish()
    assert native.stopped
    assert result['stop_reason']=='end_turn'
    assert any(block['type']=='text' for block in result['content'])
    assert chunks[-1]['usage']==usage_openai(result['usage'])
    assert all('usage' not in chunk for chunk in plain_chunks)
    assert build_body({'model':captured['model'],'messages':[{'role':'user','content':'hi'}],
                       'reasoning_effort':captured['effort']})['output_config']['effort']==captured['effort']

@pytest.mark.asyncio
async def test_native_complete_and_usage(service):
    service.client=FakeClient(sample_sse(tools=True))
    result=await service.complete({'model':'GLM-5.4','messages':[{'role':'user','content':'hi'}]},model='GLM-5.4',dialect='anthropic')
    message=json.loads(result.raw)
    assert message['content'][0]['signature']=='opaque_signature'
    assert message['content'][2]['input']=={'path':'test.txt'}
    assert message['content'][3]['name']=='write'
    assert message['stop_reason']=='tool_use'
    assert service.client.responses[0].closed
    assert (await service.pool.all())[0].in_flight==0
    assert service.store.summary()['total_tokens']==4

@pytest.mark.asyncio
async def test_openai_stream_tools_and_reasoning(service):
    service.client=FakeClient(sample_sse(tools=True))
    handle=await service.open_stream({'model':'GLM-5.4','messages':[{'role':'user','content':'hi'}]},model='GLM-5.4')
    raw=b''.join([x async for x in service.stream_from(handle,model='GLM-5.4')])
    events=iter_sse_events(raw.decode())
    calls=[call for e in events if isinstance(e,dict) for ch in e.get('choices',[]) for call in ch['delta'].get('tool_calls',[])]
    assert {c['index'] for c in calls}=={0,1}
    assert 'reasoning_content' in raw.decode()
    assert events[-1]=='[DONE]'
    assert (await service.pool.all())[0].in_flight==0

@pytest.mark.asyncio
@pytest.mark.parametrize('status,code', [(401,'auth'),(402,'11113'),(429,'rate_limit_error'),(500,'2007')])
async def test_failover(service,status,code):
    second=Account(id='two',access_token='second-token')
    await service.pool.upsert(second)
    service.client=FakeClient(responses=[FakeResponse(json.dumps({'code':code,'msg':'rejected'}).encode(),status),FakeResponse(sample_sse())])
    result=await service.complete({'model':'GLM-5.4','messages':[{'role':'user','content':'hi'}]},model='GLM-5.4')
    assert result.account.id=='two'
    assert all(a.in_flight==0 for a in await service.pool.all())
    assert all(r.closed for r in service.client.responses)
    assert second.state==AccountState.READY

@pytest.mark.asyncio
async def test_client_error_does_not_rotate(service):
    await service.pool.upsert(Account(id='two',access_token='token2'))
    service.client=FakeClient(responses=[FakeResponse(b'{"error":{"type":"invalid_request_error","message":"bad body"}}',400)])
    with pytest.raises(UpstreamFailure) as err:
        await service.open_stream({'model':'GLM-5.4','messages':[{'role':'user','content':'hi'}]},model='GLM-5.4')
    assert err.value.status==400
    assert len(service.client.calls)==1
    assert all(a.in_flight==0 for a in await service.pool.all())

@pytest.mark.asyncio
async def test_initial_sse_error_rotates_before_response(service):
    await service.pool.upsert(Account(id='two',access_token='token2'))
    service.client=FakeClient(responses=[FakeResponse(frame({'type':'error','error':{'code':11113,'message':'Insufficient balance'}})),FakeResponse(sample_sse())])
    result=await service.complete({'model':'GLM-5.4','messages':[{'role':'user','content':'hi'}]},model='GLM-5.4')
    assert result.account.id=='two'
    first=await service.pool.find('one')
    assert first.is_model_capped('GLM-5.4')
    assert not first.is_model_capped('GLM-5.3-Flash')

@pytest.mark.asyncio
async def test_optional_model_fallback_only_on_model_caps(service):
    service.cfg.models.auto_free_fallback.enabled=True
    service.cfg.models.auto_free_fallback.chain=['GLM-5.4','GLM-5.3-Flash']
    account=await service.pool.find('one')
    await service.pool.cap_model(account,'GLM-5.4',30,reason='MODEL_CAPPED',message='quota exhausted')
    result=await service.complete({'model':'GLM-5.4','messages':[{'role':'user','content':'hi'}]},model='GLM-5.4')
    assert service.client.calls[0][1]['model']=='GLM-5.3-Flash'
    assert result.status==200
    assert b'GLM-5.3-Flash' in result.raw

@pytest.mark.asyncio
async def test_http200_business_quota_error_rotates(service):
    await service.pool.upsert(Account(id='two',access_token='second-token'))
    failed=FakeResponse(b'{"code":11113,"msg":"Insufficient balance"}',200)
    failed.headers['content-type']='application/json'
    service.client=FakeClient(responses=[failed,FakeResponse(sample_sse())])
    result=await service.complete({'model':'GLM-5.4','messages':[{'role':'user','content':'hi'}]},model='GLM-5.4')
    assert result.account.id=='two'
    assert (await service.pool.find('one')).is_model_capped('GLM-5.4')


def unusual_activity_response():
    response=FakeResponse(b'{"error":{"message":"request has been blocked due to unusual activity.","type":"api_error","code":"3012"}}',405)
    response.headers['content-type']='application/json'
    return response


@pytest.mark.asyncio
async def test_unusual_activity_parks_model_and_rotates_accounts(service):
    await service.pool.upsert(Account(id='two',access_token='second-token'))
    service.client=FakeClient(responses=[unusual_activity_response(),FakeResponse(sample_sse())])
    result=await service.complete({'model':'GLM-5.4','messages':[{'role':'user','content':'hi'}]},model='GLM-5.4')
    assert result.account.id=='two'
    first=await service.pool.find('one')
    # parked for the blocked model only; the account stays healthy and READY
    assert first.is_model_capped('GLM-5.4')
    assert not first.is_model_capped('GLM-5.3-Flash')
    assert first.state is AccountState.READY
    assert all(a.in_flight==0 for a in await service.pool.all())


@pytest.mark.asyncio
async def test_unusual_activity_all_accounts_park_and_report_real_error(service):
    await service.pool.upsert(Account(id='two',access_token='second-token'))
    service.client=FakeClient(responses=[unusual_activity_response(),unusual_activity_response()])
    with pytest.raises(UpstreamFailure) as err:
        await service.complete({'model':'GLM-5.4','messages':[{'role':'user','content':'hi'}]},model='GLM-5.4')
    assert err.value.status==405 and err.value.code=='3012'
    assert len(service.client.calls)==2
    accounts=await service.pool.all()
    assert all(a.is_model_capped('GLM-5.4') for a in accounts)
    assert all(not a.is_model_capped('GLM-5.3-Flash') for a in accounts)
    assert all(a.state is AccountState.READY and a.in_flight==0 for a in accounts)


@pytest.mark.asyncio
async def test_unusual_activity_drives_model_fallback(service):
    service.cfg.models.auto_free_fallback.enabled=True
    service.cfg.models.auto_free_fallback.chain=['GLM-5.4','GLM-5.3-Flash']
    service.client=FakeClient(responses=[unusual_activity_response(),FakeResponse(sample_sse())])
    result=await service.complete({'model':'GLM-5.4','messages':[{'role':'user','content':'hi'}]},model='GLM-5.4')
    assert result.status==200
    assert service.client.calls[0][1]['model']=='GLM-5.4'
    assert service.client.calls[1][1]['model']=='GLM-5.3-Flash'

def test_import_all_coding_plan_jwts_excludes_api_keys(tmp_path):
    import base64
    from zcode_gateway.zcode_accounts import read_credentials, import_credentials
    def jwt(ident):
        claims=base64.urlsafe_b64encode(json.dumps({'user_id':ident,'sub':ident,'iat':1}).encode()).decode().rstrip('=')
        return 'eyJhbGciOiJIUzI1NiJ9.'+claims+'.fake_signature'
    path=tmp_path/'credentials.json'
    path.write_text(json.dumps({'zcodejwttoken':jwt('individual'),
        'oauth:zai:user_info':json.dumps({'email':'test@example.com','name':'Test'}),
        'oauth:zai:access_token':'oauth-secret-not-for-import',
        'account-provider:coding-plan:account:team:api-key':jwt('team'),
        'account-provider:coding-plan:account:individual:api-key':jwt('individual'),
        'account-provider:coding-plan:account:custom:api-key':'api-key-value'}),encoding='utf-8')
    accounts=read_credentials(path)
    assert {a['account_id'] for a in accounts}=={'individual','team'}
    assert next(a for a in accounts if a['account_id']=='individual')['email']=='test@example.com'
    assert next(a for a in accounts if a['account_id']=='team')['email']==''
    result=import_credentials(path,tmp_path/'out')
    assert result['written']==2
    for file in (tmp_path/'out').glob('*.txt'):
        assert 'oauth-secret-not-for-import' not in file.read_text()

@pytest.mark.asyncio
async def test_metadata_uses_account_device_identity(service):
    account=await service.pool.find('one')
    account.notes['device_mid']='account-device'
    await service.complete({'model':'GLM-5.4','messages':[{'role':'user','content':'hi'}]},model='GLM-5.4')
    headers,body=service.client.calls[0]
    metadata=json.loads(body['metadata']['user_id'])
    assert metadata['device_id']=='account-device'
    assert metadata['session_id']==headers['x-session-id']
    assert headers['http-referer']=='https://zcode.z.ai'
    assert 'x-device-mid' not in headers

@pytest.mark.asyncio
async def test_mid_stream_error_not_replayed(service):
    raw=frame(sample_events()[0])+frame(sample_events()[5])+frame(sample_events()[6])+frame({'type':'error','error':{'type':'api_error','message':'oops'}})
    service.client=FakeClient(raw)
    h=await service.open_stream({'model':'GLM-5.4','messages':[{'role':'user','content':'hi'}]},model='GLM-5.4')
    out=b''.join([x async for x in service.stream_from(h,model='GLM-5.4')])
    assert b'hello' in out and b'oops' in out
    assert len(service.client.calls)==1
    assert h.closed and h.account.in_flight==0
    assert service.store.summary()['ok']==0

@pytest.mark.asyncio
async def test_truncated_nonstream_fails(service):
    service.client=FakeClient(frame(sample_events()[0]))
    with pytest.raises(UpstreamFailure) as err:
        await service.complete({'model':'GLM-5.4','messages':[{'role':'user','content':'hi'}]},model='GLM-5.4')
    assert err.value.code=='truncated_stream'
    assert service.client.responses[0].closed
    assert (await service.pool.all())[0].in_flight==0

@pytest.mark.asyncio
async def test_early_client_disconnect_releases(service):
    h=await service.open_stream({'model':'GLM-5.4','messages':[{'role':'user','content':'hi'}]},model='GLM-5.4')
    generator=service.stream_from(h,model='GLM-5.4')
    await anext(generator)
    await generator.aclose()
    assert h.account.in_flight==0 and h.closed


def test_quota_buckets_plan_expiry_and_model_routing(cfg):
    now=time.time()
    data={'plans':[{'user_plan_id':'p','status':'active','starts_at':now-1,'ends_at':now+100}],
          'balances':[{'user_plan_id':'p','show_name':'GLM-5.4','remaining_units':0,'total_units':10,'used_units':10,'period_end':now+30},
                      {'user_plan_id':'p','show_name':'GLM-5.3-Flash','remaining_units':8,'total_units':10,'used_units':2,'period_end':now+30}]}
    plans,quotas=parse_balance(data,now)
    account=Account(id='one',access_token='test',notes={'plans':plans,'quotas':quotas})
    router=Router(cfg.pool)
    assert not router.candidates([account],set(),model='GLM-5.4')
    assert router.candidates([account],set(),model='GLM-5.3-Flash')==[account]
    assert account.model_eligible('GLM-5.4',now+31)
    assert not account.model_eligible('GLM-5.3-Flash',now+101)


def test_quota_aware_uses_requested_model(cfg):
    cfg.pool.strategy='quota_aware'
    one=Account(id='one',access_token='a',notes={'quotas':{'GLM-5.4':{'remaining':1}}})
    two=Account(id='two',access_token='b',notes={'quotas':{'GLM-5.4':{'remaining':9}}})
    router=Router(cfg.pool)
    assert router.acquire([one,two],set(),model='GLM-5.4') is two


def test_drain_first_reuses_one_account_until_it_is_capped(cfg):
    cfg.pool.strategy='drain_first'
    one=Account(id='one',access_token='a',notes={'quotas':{'GLM-5.4':{'remaining':5}}})
    two=Account(id='two',access_token='b',notes={'quotas':{'GLM-5.4':{'remaining':100}}})
    router=Router(cfg.pool)
    # the account nearest exhaustion is drained first and stays selected
    assert router.acquire([one,two],set(),model='GLM-5.4') is one
    assert router.acquire([one,two],set(),model='GLM-5.4') is one
    # once it is excluded (capped/exhausted), the next account takes over
    assert router.acquire([one,two],{'one'},model='GLM-5.4') is two


def test_drain_first_unknown_quota_keeps_pool_order(cfg):
    cfg.pool.strategy='drain_first'
    one=Account(id='one',access_token='a')
    two=Account(id='two',access_token='b')
    router=Router(cfg.pool)
    assert router.acquire([one,two],set(),model='GLM-5.4') is one


def test_aes256_gcm_vector_and_tamper():
    key,iv=bytes(32),bytes(12)
    cipher=bytes.fromhex('cea7403d4d606b6e074ec5d3baf39d18')
    tag=bytes.fromhex('d0d1c8a799996bf0265b98b5d48ab919')
    assert decrypt_aes_gcm(key,iv,cipher,tag)==bytes(16)
    with pytest.raises(ValueError):decrypt_aes_gcm(key,iv,cipher,bytes(16))

@pytest.mark.asyncio
async def test_oauth_headers_poll_and_snapshot(tmp_path):
    calls=[]
    def route(req):
        calls.append(req)
        if req.url.path.endswith('/init'):
            token=req.headers['authorization'].removeprefix('Bearer ')
            assert len(token)==64
            assert json.loads(req.content)=={'provider':'zai'}
            return httpx.Response(200,json={'code':0,'data':{'flow_id':'flow','poll_token':token,'authorize_url':'https://chat.z.ai/api/oauth/authorize?state=test','expires_at':time.time()+10,'poll_interval_sec':1}})
        assert req.headers['authorization']==calls[0].headers['authorization']
        assert 'x-device-mid' in req.headers
        return httpx.Response(200,json={'code':0,'data':{'status':'ready','token':'fake-jwt','user':{'user_id':'one','email':'test@example.com','name':'Test'}}})
    async with httpx.AsyncClient(transport=httpx.MockTransport(route)) as client:
        accounts=[]
        async def added(a):accounts.append(a)
        login=DeviceLogin(tmp_path,client=client,on_account=added)
        await login.run()
    assert login.state=='done'
    assert accounts[0].expires_at==0
    assert login.snapshot_path.is_file()
    assert 'fake-jwt' not in json.dumps(login.status())
    assert login._poll_token is None

@pytest.mark.asyncio
async def test_login_cancel_pending(tmp_path):
    login=DeviceLogin(tmp_path)
    login._expires_at=time.time()+10
    login.cancel()
    assert await login._poll() is None
    assert login.state=='cancelled'
    await login.client.aclose()


def test_api_native_and_openai_end_to_end(cfg):
    cfg.models.aliases={'glm-5.4':'GLM-5.4','glm-5.3-flash':'GLM-5.3-Flash'}
    with TestClient(create_app(cfg)) as client:
        state=client.app.state.app_state
        state.pool._accounts['one']=Account(id='one',access_token='fake')
        state.service.client=FakeClient(responses=[FakeResponse(sample_sse()),FakeResponse(sample_sse()),FakeResponse(sample_sse())])
        headers={'Authorization':'Bearer test-client'}
        body={'model':'glm-5.4','messages':[{'role':'user','content':'hi'}]}
        native=client.post('/v1/messages',json=body,headers=headers)
        assert native.status_code==200 and native.json()['content'][0]['signature']=='opaque_signature'
        openai=client.post('/v1/chat/completions',json=body,headers=headers)
        assert openai.status_code==200
        assert openai.json()['choices'][0]['message']['content']=='hello'
        assert openai.json()['choices'][0]['message']['reasoning']=='think 😀'
        streamed=client.post('/v1/messages',json={**body,'stream':True},headers=headers)
        assert 'event: message_stop' in streamed.text
        assert state.pool._accounts['one'].in_flight==0
        assert client.post('/v1/chat/completions',json=body).status_code==401
        models=client.get('/v1/models',headers=headers).json()['data']
        assert {m['id'] for m in models} == {'GLM-5.4', 'GLM-5.3-Flash'}
        assert len(models) == 2
        retired = {**body, 'model': 'glm-5.3'}
        for path in ('/v1/chat/completions', '/v1/messages', '/v1/messages/count_tokens'):
            rejected = client.post(path, json=retired, headers=headers)
            assert rejected.status_code == 400 and 'unknown ZCode model' in rejected.text


def test_distinct_custom_alias_still_listed():
    registry=Registry(aliases={'my-model':'GLM-5.4','glm-5.4':'GLM-5.4'})
    assert {m['id'] for m in registry.catalogue()}=={'GLM-5.4','GLM-5.3-Flash','my-model'}
    assert registry.resolve('my-model')=='GLM-5.4'
    assert registry.resolve('glm-5.4')=='GLM-5.4'
    assert registry.resolve('glm-5.3-flash')=='GLM-5.3-Flash'


def busy_response(status=529):
    return FakeResponse(b'{"error":{"code":"1305","message":"model traffic too high"}}', status)


@pytest.mark.asyncio
async def test_overload_waits_and_reuses_single_account_without_blocking_flash(service, monkeypatch):
    delays = []
    async def wait(delay, disconnected=None):
        delays.append(delay)
        account = (await service.pool.all())[0]
        assert account.state is AccountState.READY
        assert account.in_flight == 0
        assert service.client.responses[-1].closed
        # A different model remains routable during the main model's backoff.
        flash = await service.pool.acquire(model='GLM-5.3-Flash')
        assert flash is account
        await service.pool.release(flash)
    monkeypatch.setattr('zcode_gateway.service.wait_for_retry', wait)
    monkeypatch.setattr('zcode_gateway.model_retry.random.uniform', lambda a, b: 1)
    service.client = FakeClient(responses=[busy_response() for _ in range(8)] + [FakeResponse(sample_sse())])
    result = await service.complete({'messages':[{'role':'user','content':'hi'}]}, model='GLM-5.4')
    assert result.status == 200
    assert delays == [2, 4, 8, 16, 32, 60, 60, 60]
    assert len(service.client.calls) == 9
    assert all(r.closed for r in service.client.responses)
    assert (await service.pool.all())[0].in_flight == 0


@pytest.mark.asyncio
async def test_overload_rotates_accounts_after_wait_without_cooling(service, monkeypatch):
    service.cfg.pool.strategy = 'least_in_flight'
    await service.pool.upsert(Account(id='two', access_token='token-two'))
    waits = []
    async def wait(delay, disconnected=None): waits.append(delay)
    monkeypatch.setattr('zcode_gateway.service.wait_for_retry', wait)
    service.client = FakeClient(responses=[busy_response(), busy_response(), busy_response(), FakeResponse(sample_sse())])
    await service.complete({'messages':[{'role':'user','content':'hi'}]}, model='GLM-5.4')
    assert len(waits) == 3
    assert [h['x-api-key'] for h, b in service.client.calls] == ['test-token', 'token-two', 'test-token', 'token-two']
    assert all(a.state is AccountState.READY and a.in_flight == 0 and not a.model_caps for a in await service.pool.all())


@pytest.mark.asyncio
async def test_persistent_overload_has_bounded_attempts_and_preserves_real_error(service, monkeypatch):
    waits = []
    async def wait(delay, disconnected=None): waits.append(delay)
    monkeypatch.setattr('zcode_gateway.service.wait_for_retry', wait)
    service.client = FakeClient(responses=[busy_response() for _ in range(11)])
    with pytest.raises(UpstreamFailure) as err:
        await service.open_stream({'messages':[{'role':'user','content':'hi'}]}, model='GLM-5.4')
    assert err.value.status == 529 and err.value.code == '1305'
    assert err.value.message == 'model traffic too high'
    assert len(waits) == 10 and len(service.client.calls) == 11
    assert all(r.closed for r in service.client.responses)
    assert all(a.in_flight == 0 and a.state is AccountState.READY for a in await service.pool.all())


@pytest.mark.asyncio
async def test_initial_sse_overload_retries_before_headers(service, monkeypatch):
    async def wait(delay, disconnected=None): pass
    monkeypatch.setattr('zcode_gateway.service.wait_for_retry', wait)
    service.client = FakeClient(responses=[FakeResponse(frame({'type':'error','error':{'type':'overloaded_error','message':'busy'}})), FakeResponse(sample_sse())])
    result = await service.complete({'messages':[{'role':'user','content':'hi'}]}, model='GLM-5.4')
    assert result.status == 200 and len(service.client.calls) == 2
    assert all(r.closed for r in service.client.responses)


@pytest.mark.asyncio
async def test_overload_after_output_is_not_replayed(service):
    raw = b''.join(frame(e) for e in sample_events()[:7]) + frame({'type':'error','error':{'code':'1305','message':'busy'}})
    service.client = FakeClient(raw)
    handle = await service.open_stream({'messages':[{'role':'user','content':'hi'}]}, model='GLM-5.4')
    result = b''.join([part async for part in service.stream_from(handle, model='GLM-5.4')])
    assert b'hello' in result and b'1305' in result
    assert len(service.client.calls) == 1
    assert service.client.responses[0].closed
    assert handle.account.state is AccountState.READY and handle.account.in_flight == 0


@pytest.mark.asyncio
async def test_overload_respects_retry_after(service, monkeypatch):
    waits = []
    async def wait(delay, disconnected=None): waits.append(delay)
    monkeypatch.setattr('zcode_gateway.service.wait_for_retry', wait)
    response = busy_response()
    response.headers['retry-after'] = '7'
    service.client = FakeClient(responses=[response, FakeResponse(sample_sse())])
    await service.complete({'messages':[{'role':'user','content':'hi'}]}, model='GLM-5.4')
    assert waits == [7]


@pytest.mark.asyncio
async def test_cancel_during_overload_backoff_releases_reservation(service, monkeypatch):
    from zcode_gateway.model_retry import wait_for_retry
    async def disconnected(): return True
    async def wait(delay, ignored=None): await wait_for_retry(delay, disconnected)
    monkeypatch.setattr('zcode_gateway.service.wait_for_retry', wait)
    service.client = FakeClient(responses=[busy_response()])
    with pytest.raises(asyncio.CancelledError):
        await service.open_stream({'messages':[{'role':'user','content':'hi'}]}, model='GLM-5.4')
    assert len(service.client.calls) == 1
    assert service.client.responses[0].closed
    assert all(a.in_flight == 0 and a.state is AccountState.READY for a in await service.pool.all())


@pytest.mark.parametrize('path', ['/v1/chat/completions', '/v1/messages'])
@pytest.mark.parametrize('stream', [False, True])
def test_api_retries_busy_model_in_both_dialects(cfg, path, stream):
    cfg.upstream.overload_base_delay_seconds = 0
    with TestClient(create_app(cfg)) as client:
        state = client.app.state.app_state
        state.pool._accounts['one'] = Account(id='one', access_token='fake')
        state.service.client = FakeClient(responses=[busy_response(), FakeResponse(sample_sse())])
        response = client.post(path, headers={'Authorization':'Bearer test-client'},
            json={'model':'GLM-5.4','messages':[{'role':'user','content':'hi'}],'stream':stream})
        assert response.status_code == 200
        assert len(state.service.client.calls) == 2
        assert state.pool._accounts['one'].in_flight == 0
