"""Proxy identity must preserve local permissions and reject client role claims."""

import pytest
from werkzeug.middleware.proxy_fix import ProxyFix

import app as photo_app


PRIVATE_HOST = 'frame.tail.example'
PRIVATE_PEER = '192.0.2.10'
PUBLIC_PEER = '192.0.2.20'


@pytest.fixture
def proxy_client(app, monkeypatch):
    monkeypatch.setattr(photo_app, '_BEHIND_PROXY', True)
    monkeypatch.setattr(photo_app, 'AUTHELIA_URL', 'https://auth.example')
    monkeypatch.setattr(photo_app, 'AUTHELIA_PROXY_IPS', {PUBLIC_PEER})
    monkeypatch.setattr(photo_app, 'AUTHELIA_USER_MAP', {'public-person': 'person'})
    monkeypatch.setattr(photo_app, 'TAILSCALE_PROXY_IPS', {PRIVATE_PEER})
    monkeypatch.setattr(photo_app, 'TAILSCALE_AUTH_HOST', PRIVATE_HOST)
    monkeypatch.setattr(photo_app, 'TAILSCALE_USER_MAP', {
        'person@example.test': 'person', 'owner@example.test': 'admin',
    })
    monkeypatch.setattr(app, 'wsgi_app', ProxyFix(app.wsgi_app, x_for=1, x_host=1, x_proto=1))
    photo_app.load_users()
    photo_app.change_user_password('admin', 'owner-test-password')
    photo_app.create_user('person', 'person-test-password', 'user')
    return app.test_client()


def private_get(client, path='/api/admin/security-settings', *, login='person@example.test',
                headers=None, peer=PRIVATE_PEER, host=PRIVATE_HOST):
    identity = {'Remote-User': login, 'X-Tsdproxy-Username': login}
    identity.update(headers or {})
    return client.get(path, base_url=f'https://{host}', headers=identity,
                      environ_overrides={'REMOTE_ADDR': peer})


@pytest.mark.parametrize('headers', [
    {}, {'Remote-Groups': 'admins'},
    {'Remote-Groups': 'admins', 'Remote-Email': 'owner@example.test', 'Remote-Name': 'Owner'},
])
def test_private_user_cannot_claim_administrator(proxy_client, headers):
    assert private_get(proxy_client, headers=headers).status_code == 403
    assert private_get(proxy_client, '/api/gallery', headers=headers).status_code == 200
    with proxy_client.session_transaction(base_url='https://' + PRIVATE_HOST) as state:
        assert state['username'] == 'person'
        assert state['auth_provider'] == 'tailscale'
        assert 'auth_role' not in state
        assert 'authelia_groups' not in state


def test_private_administrator_uses_stored_role_without_groups(proxy_client):
    assert private_get(proxy_client, login='owner@example.test',
                       headers={'Remote-Groups': 'family'}).status_code == 200


def test_private_role_changes_take_effect_on_next_request(proxy_client):
    assert private_get(proxy_client, login='owner@example.test').status_code == 200
    users = photo_app.load_users()
    users['admin']['role'] = 'user'
    photo_app.save_users(users)
    assert private_get(proxy_client, login='owner@example.test',
                       headers={'Remote-Groups': 'admins'}).status_code == 403


def test_removed_account_cannot_reuse_private_session(proxy_client):
    assert private_get(proxy_client, '/api/gallery').status_code == 200
    users = photo_app.load_users()
    del users['person']
    photo_app.save_users(users)
    assert private_get(proxy_client, '/api/gallery').status_code == 403
    with proxy_client.session_transaction(base_url='https://' + PRIVATE_HOST) as state:
        assert not state.get('authenticated')


@pytest.mark.parametrize('login,status', [('unknown@example.test', 403), ('', 401)])
def test_unknown_or_missing_identity_fails_closed(proxy_client, login, status):
    expected = set(photo_app.load_users())
    assert private_get(proxy_client, login=login).status_code == status
    assert set(photo_app.load_users()) == expected


@pytest.mark.parametrize('headers,peer,host', [
    ({'Remote-User': 'owner@example.test'}, PRIVATE_PEER, PRIVATE_HOST),
    ({}, '192.0.2.99', PRIVATE_HOST),
    ({'X-Forwarded-For': PRIVATE_PEER}, '192.0.2.99', PRIVATE_HOST),
    ({'X-Forwarded-Host': PRIVATE_HOST}, '192.0.2.99', 'other.example'),
    ({}, PRIVATE_PEER, 'public.example'),
    ({}, PUBLIC_PEER, 'public.example'),
])
def test_private_identity_requires_real_peer_host_and_matching_headers(
        proxy_client, headers, peer, host):
    assert private_get(proxy_client, headers=headers, peer=peer, host=host).status_code == 403


def test_proxyfix_uses_real_peer_not_forwarded_client_address(proxy_client):
    assert private_get(proxy_client, '/api/gallery',
                       headers={'X-Forwarded-For': '100.64.0.1'}).status_code == 200


def test_private_header_auth_is_disabled_without_explicit_peer_configuration(
        proxy_client, monkeypatch):
    monkeypatch.setattr(photo_app, 'TAILSCALE_PROXY_IPS', set())
    assert private_get(proxy_client, '/api/gallery').status_code == 403


def test_legacy_forged_role_cookie_is_discarded(proxy_client):
    with proxy_client.session_transaction(base_url='https://' + PRIVATE_HOST) as state:
        state.update(authenticated=True, username='person', auth_provider='authelia',
                     auth_role='admin', authelia_groups=['admins'])
    assert private_get(proxy_client, headers={'Remote-Groups': 'admins'}).status_code == 403
    with proxy_client.session_transaction(base_url='https://' + PRIVATE_HOST) as state:
        assert state['auth_provider'] == 'tailscale'
        assert state['proxy_session_version'] == photo_app.PROXY_SESSION_VERSION
        assert 'auth_role' not in state


def test_private_cookie_needs_current_identity_and_cannot_cross_to_public(proxy_client):
    assert private_get(proxy_client, login='owner@example.test').status_code == 200
    assert proxy_client.get('/api/admin/security-settings',
                            base_url='https://' + PRIVATE_HOST,
                            environ_overrides={'REMOTE_ADDR': PRIVATE_PEER}).status_code == 401
    # Test replay through another route, including browsers that copy a signed cookie.
    with proxy_client.session_transaction() as state:
        state.update(authenticated=True, username='admin', auth_provider='tailscale',
                     proxy_session_version=photo_app.PROXY_SESSION_VERSION)
    assert proxy_client.get('/api/admin/security-settings').status_code == 401


def test_public_authelia_keeps_verified_group_authorization(proxy_client):
    for groups, status in [('admins', 200), ('family', 403)]:
        response = proxy_client.get('/api/admin/security-settings',
            headers={'Remote-User': 'public-person', 'Remote-Groups': groups},
            environ_overrides={'REMOTE_ADDR': PUBLIC_PEER})
        assert response.status_code == status
    assert proxy_client.get('/api/gallery').status_code == 401


def test_public_headers_from_untrusted_peer_are_rejected(proxy_client):
    response = proxy_client.get('/api/admin/security-settings',
        headers={'Remote-User': 'public-person', 'Remote-Groups': 'admins',
                 'X-Forwarded-For': PUBLIC_PEER})
    assert response.status_code == 403


def test_private_identity_does_not_bypass_csrf(proxy_client, app, monkeypatch):
    monkeypatch.setitem(app.config, 'WTF_CSRF_ENABLED', True)
    response = proxy_client.post('/api/settings', base_url='https://' + PRIVATE_HOST,
        headers={'Remote-User': 'owner@example.test',
                 'X-Tsdproxy-Username': 'owner@example.test'}, json={},
        environ_overrides={'REMOTE_ADDR': PRIVATE_PEER})
    assert response.status_code == 400


def test_private_display_client_keeps_its_independent_authentication(proxy_client):
    import time
    with proxy_client.session_transaction(base_url='https://' + PRIVATE_HOST) as state:
        state.update(display_authenticated=True,
                     display_session_generation=photo_app.DISPLAY_SESSION_GENERATION,
                     display_authenticated_at=time.time())
    response = proxy_client.get('/api/images', base_url='https://' + PRIVATE_HOST,
                               environ_overrides={'REMOTE_ADDR': PRIVATE_PEER})
    assert response.status_code == 200
    assert proxy_client.get('/api/admin/security-settings',
                           base_url='https://' + PRIVATE_HOST,
                           environ_overrides={'REMOTE_ADDR': PRIVATE_PEER}).status_code == 401
