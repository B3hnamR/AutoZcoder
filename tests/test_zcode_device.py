import json
import uuid

import pytest

from zcode_gateway import paths, zcode_device
from zcode_gateway.config import load_config
from zcode_gateway.zcode_accounts import read_credentials
from zcode_gateway.zcode_detect import detect_zcode


@pytest.mark.parametrize('contents', ['invalid JSON', '[]', '{"deviceMid":""}', '{"deviceMid":"bad\\nheader"}'])
def test_invalid_device_state_ignored(tmp_path, contents):
    path=tmp_path/'telemetry-state.json'
    path.write_text(contents)
    assert zcode_device.read_device_mid(path) is None


def test_saved_device_imported_with_credentials(tmp_path):
    import base64
    claims=base64.urlsafe_b64encode(json.dumps({'user_id':'test-account'}).encode()).decode().rstrip('=')
    path=tmp_path/'credentials.json'
    path.write_text(json.dumps({'zcodejwttoken':f'header.{claims}.signature'}))
    (tmp_path/'telemetry-state.json').write_text(json.dumps({'deviceMid':'saved-device'}))
    assert read_credentials(path)[0]['device_mid']=='saved-device'


def test_default_device_uses_saved_identity_or_uuid(monkeypatch):
    monkeypatch.setattr(zcode_device,'read_device_mid',lambda:'saved-device')
    assert zcode_device.default_device_mid()=='saved-device'
    monkeypatch.setattr(zcode_device,'read_device_mid',lambda:None)
    assert str(uuid.UUID(zcode_device.default_device_mid()))


def test_relocated_desktop_store_discovery(tmp_path, monkeypatch):
    default = tmp_path / 'home' / '.zcode'
    parent = tmp_path / 'relocated'
    explicit = tmp_path / 'isolated profile'
    monkeypatch.setattr(paths.Path, 'home', classmethod(lambda cls: default.parent))
    monkeypatch.delenv('ZCODE_HOME', raising=False)
    monkeypatch.delenv('ZCODE_DATA_BASE_DIR', raising=False)
    assert paths.zcode_data_dir() == default
    monkeypatch.setenv('ZCODE_DATA_BASE_DIR', f' {parent} ')
    assert paths.zcode_data_dir() == parent / '.zcode'
    monkeypatch.setenv('ZCODE_HOME', str(explicit))
    providers = explicit / 'v2' / 'credentials.json'
    assert paths._zcode_providers() == providers
    assert paths._zcode_global() == explicit / 'data' / 'globalState.json'

    import base64

    claims = base64.urlsafe_b64encode(b'{"user_id":"relocated-account"}').decode().rstrip('=')
    providers.parent.mkdir(parents=True)
    providers.write_text(json.dumps({'zcodeJWT': f'header.{claims}.signature'}), encoding='utf-8')
    status = detect_zcode(exe_candidates=[], use_registry=False, check_processes=False)
    assert status.installed and status.logged_in and status.account_id == 'relocated-account'
    monkeypatch.setenv('ZCODE_HOME', str(tmp_path / 'missing'))
    assert not detect_zcode(exe_candidates=[], use_registry=False, check_processes=False).logged_in
    assert detect_zcode(exe_candidates=[], zcode_dir=explicit,
                        use_registry=False, check_processes=False).logged_in


@pytest.mark.parametrize('setting', ['', '  providers_json: "~/.zcode/v2/credentials.json"\n',
                                     '  providers_json: ./custom/credentials.json\n'])
def test_provider_config_resolves_default_but_preserves_custom_path(tmp_path, monkeypatch, setting):
    monkeypatch.delenv('ZCODE_GATEWAY_ACCOUNTS__PROVIDERS_JSON', raising=False)
    monkeypatch.setenv('ZCODE_HOME', str(tmp_path / 'relocated'))
    config_file = tmp_path / 'config.yaml'
    config_file.write_text('accounts:\n  source: providers_json\n' + setting, encoding='utf-8')
    expected = (tmp_path / 'custom' / 'credentials.json' if './custom' in setting
                else paths._zcode_providers())
    assert load_config(config_file).accounts.providers_json == str(expected)
    monkeypatch.setenv('ZCODE_GATEWAY_ACCOUNTS__PROVIDERS_JSON', './env/credentials.json')
    assert load_config(config_file).accounts.providers_json == str(tmp_path / 'env' / 'credentials.json')
