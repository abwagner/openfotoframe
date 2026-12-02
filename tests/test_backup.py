"""Tests for Backup API: status, configure, run, restore, disconnect, history, settings."""

import json
from stat import S_IMODE
from subprocess import CompletedProcess
from unittest.mock import patch, MagicMock

import pytest

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))
import app as photo_app


@pytest.fixture(autouse=True)
def isolated_backup_paths(monkeypatch, tmp_dirs):
    _, data = tmp_dirs
    monkeypatch.setattr(photo_app, 'RCLONE_CONFIG_DIR', data / 'rclone')
    monkeypatch.setattr(photo_app, 'RCLONE_CONFIG_FILE', data / 'rclone' / 'rclone.conf')
    monkeypatch.setattr(photo_app, 'BACKUP_LOCK_FILE', data / '.backup.lock')
    monkeypatch.setattr(photo_app, 'BACKUP_LOG_FILE', data / 'backup_log.json')


OPENCLOUD = {
    'provider': 'opencloud',
    'url': 'https://opencloud.example.test/remote.php/dav/spaces/space-id/',
    'username': 'backup-user',
    'token': 'test-app-token',
}


def _get_admin_client(client):
    """Get an authenticated admin client with a non-default password."""
    photo_app.load_users()
    photo_app.change_user_password('admin', 'new-password-123')
    client.post('/login', data={'username': 'admin', 'password': 'new-password-123'})
    return client


class TestBackupStatus:
    """Tests for GET /api/backup/status."""

    def test_status_requires_admin(self, client):
        """GET /api/backup/status without auth returns 401."""
        resp = client.get('/api/backup/status')
        assert resp.status_code == 401

    def test_status_when_not_configured(self, client):
        """Status shows configured=False when rclone not set up."""
        client = _get_admin_client(client)
        resp = client.get('/api/backup/status')
        assert resp.status_code == 200
        data = resp.get_json()
        assert data['configured'] is False
        assert 'backup_time' in data
        assert 'backup_path' in data

    def test_status_when_configured(self, client, app):
        """Status shows configured=True when rclone config exists."""
        client = _get_admin_client(client)
        # Write a fake rclone config
        rclone_config = photo_app.RCLONE_CONFIG_FILE
        rclone_config.parent.mkdir(parents=True, exist_ok=True)
        rclone_config.write_text('[dropbox]\ntype = dropbox\ntoken = {"access_token":"fake"}')

        resp = client.get('/api/backup/status')
        data = resp.get_json()
        assert data['configured'] is True


class TestBackupConfigure:
    """Tests for POST/DELETE /api/backup/configure."""

    def test_configure_no_token(self, client):
        """POST /api/backup/configure with empty token returns 400."""
        client = _get_admin_client(client)
        resp = client.post('/api/backup/configure',
                           json={'token': ''},
                           content_type='application/json')
        assert resp.status_code == 400
        assert 'No token' in resp.get_json()['error']

    def test_configure_invalid_json_token(self, client):
        """POST /api/backup/configure with non-JSON token returns 400."""
        client = _get_admin_client(client)
        resp = client.post('/api/backup/configure',
                           json={'token': 'not-json'},
                           content_type='application/json')
        assert resp.status_code == 400
        assert 'Invalid token' in resp.get_json()['error']

    def test_configure_rclone_not_installed(self, client, app):
        """POST /api/backup/configure when rclone missing returns 500."""
        client = _get_admin_client(client)
        token = '{"access_token":"fake","token_type":"bearer"}'
        with patch('app.subprocess.run', side_effect=FileNotFoundError):
            resp = client.post('/api/backup/configure',
                               json={'token': token},
                               content_type='application/json')
        assert resp.status_code == 500
        assert 'rclone is not installed' in resp.get_json()['error']

    def test_configure_success(self, client, app):
        """POST /api/backup/configure with valid token and working rclone succeeds."""
        client = _get_admin_client(client)
        token = '{"access_token":"fake","token_type":"bearer"}'
        mock_result = MagicMock()
        mock_result.returncode = 0
        with patch('app.subprocess.run', return_value=mock_result):
            resp = client.post('/api/backup/configure',
                               json={'token': token},
                               content_type='application/json')
        assert resp.status_code == 200
        assert resp.get_json()['success'] is True

    def test_configure_rclone_test_fails(self, client, app):
        """POST /api/backup/configure when rclone test fails returns 400."""
        client = _get_admin_client(client)
        token = '{"access_token":"fake","token_type":"bearer"}'
        mock_result = MagicMock()
        mock_result.returncode = 1
        mock_result.stderr = 'auth failed'
        with patch('app.subprocess.run', return_value=mock_result):
            resp = client.post('/api/backup/configure',
                               json={'token': token},
                               content_type='application/json')
        assert resp.status_code == 400
        assert 'Connection test failed' in resp.get_json()['error']

    def test_disconnect(self, client, app):
        """DELETE /api/backup/configure removes rclone config."""
        client = _get_admin_client(client)
        # Set up a fake config first
        rclone_config = photo_app.RCLONE_CONFIG_FILE
        rclone_config.parent.mkdir(parents=True, exist_ok=True)
        rclone_config.write_text('[dropbox]\ntype = dropbox\n')

        resp = client.delete('/api/backup/configure')
        assert resp.status_code == 200
        assert not rclone_config.exists()

    def test_opencloud_connect_backup_and_restore(self, auth_client):
        def rclone(args, **kwargs):
            assert OPENCLOUD['token'] not in ' '.join(args)
            if args[1] == 'obscure':
                assert kwargs['input'] == OPENCLOUD['token'] + '\n'
                return CompletedProcess(args, 0, 'obscured-token\n', '')
            candidate = Path(args[args.index('--config') + 1])
            assert S_IMODE(candidate.stat().st_mode) == 0o600
            assert 'vendor = infinitescale' in candidate.read_text()
            return CompletedProcess(args, 0, '', '')

        with patch('app.subprocess.run', side_effect=rclone) as run:
            photo_app.save_backup_log({
                'last_backup': '2001-01-01T00:00:00',
                'last_result': 'success',
                'history': [],
            })
            response = auth_client.post('/api/backup/configure', json=OPENCLOUD)
            assert response.status_code == 200
            assert auth_client.get('/api/backup/status').get_json()['provider'] == 'opencloud'
            # A successful old Dropbox run must never skip the first OpenCloud backup.
            with patch('app._files_changed_since', return_value=False):
                assert photo_app.run_backup()['success']
            assert photo_app.run_restore()['success']
        commands = [call.args[0] for call in run.call_args_list]
        assert commands[1][1:3] == ['lsd', 'opencloud:']
        for index, direction, path in [(2, 'copy', 'uploads'), (3, 'check', 'uploads'),
                                       (4, 'copy', 'data'), (5, 'check', 'data'),
                                       (6, 'copy', 'uploads'), (7, 'copy', 'data')]:
            assert commands[index][1] == direction
            assert f'opencloud:PhotoFrameBackup/{path}' in commands[index]
            if path == 'data':
                excluded = {value for flag, value in zip(commands[index], commands[index][1:])
                            if flag == '--exclude'}
                assert {'rclone/**', '.mfa_key', '.initial_admin_password',
                        '.cec_agent_token', 'security-events.jsonl'} <= excluded
        assert all('--create-empty-src-dirs' in commands[index] for index in (2, 4))

    def test_failed_opencloud_connection_preserves_dropbox(self, auth_client):
        config = photo_app.RCLONE_CONFIG_FILE
        config.parent.mkdir()
        original = '[dropbox]\ntype = dropbox\n'
        config.write_text(original)
        with patch('app.subprocess.run', side_effect=[
            CompletedProcess([], 0, 'obscured-token\n', ''),
            CompletedProcess([], 1, '', 'upstream diagnostic with test-app-token'),
        ]):
            response = auth_client.post('/api/backup/configure', json=OPENCLOUD)
        assert response.status_code == 400
        assert OPENCLOUD['token'] not in response.get_data(as_text=True)
        assert config.read_text() == original
        assert list(config.parent.iterdir()) == [config]

    def test_connect_both_backup_both_and_disconnect_only_selected(self, auth_client):
        config = photo_app.RCLONE_CONFIG_FILE
        config.parent.mkdir()
        original = '[dropbox]\ntype = dropbox\n'
        config.write_text(original)
        with patch('app.subprocess.run', side_effect=[
            CompletedProcess([], 0, 'obscured-token\n', ''),
            CompletedProcess([], 0, '', ''),
        ]):
            assert auth_client.post('/api/backup/configure', json=OPENCLOUD).status_code == 200
        assert config.read_text() == original
        assert auth_client.get('/api/backup/status').json['providers'] == ['dropbox', 'opencloud']

        with patch('app.subprocess.run', side_effect=[
            CompletedProcess([], 1, '', ''),  # Dropbox fails.
            *[CompletedProcess([], 0, '', '') for _ in range(4)],  # OpenCloud still completes.
        ]) as run:
            assert photo_app.run_backup()['results'] == {'dropbox': 'error', 'opencloud': 'success'}
        assert any('opencloud:PhotoFrameBackup/uploads' in call.args[0] for call in run.call_args_list)
        status = auth_client.get('/api/backup/status').json
        assert status['destinations']['dropbox']['result'] == 'error'
        assert status['destinations']['opencloud']['last_backup']
        assert [entry['provider'] for entry in auth_client.get('/api/backup/history').json['history']] == [
            'dropbox', 'opencloud',
        ]

        assert auth_client.post('/api/backup/restore').status_code == 400
        with patch('app.run_restore_async') as restore:
            assert auth_client.post('/api/backup/restore?provider=opencloud').status_code == 200
            restore.assert_called_once_with('opencloud')
        assert auth_client.delete('/api/backup/configure').status_code == 400
        assert auth_client.delete('/api/backup/configure?provider=opencloud').status_code == 200
        assert auth_client.get('/api/backup/status').json['providers'] == ['dropbox']
        assert config.read_text() == original

    @pytest.mark.parametrize('url', [
        'http://cloud.example.test/dav/spaces/id/',
        'https://user:password@cloud.example.test/dav/spaces/id/',
        'https://cloud.example.test/admin/',
        'https://cloud.example.test/dav/spaces/id/?token=secret',
    ])
    def test_invalid_opencloud_url_is_rejected_before_connecting(self, auth_client, url):
        with patch('app.subprocess.run') as run:
            response = auth_client.post('/api/backup/configure', json={**OPENCLOUD, 'url': url})
        assert response.status_code == 400
        run.assert_not_called()


class TestBackupRun:
    """Tests for POST /api/backup/run and /api/backup/restore."""

    def test_run_not_configured(self, client):
        """POST /api/backup/run when not configured returns 400."""
        client = _get_admin_client(client)
        resp = client.post('/api/backup/run')
        assert resp.status_code == 400
        assert 'not configured' in resp.get_json()['error']

    def test_restore_not_configured(self, client):
        """POST /api/backup/restore when not configured returns 400."""
        client = _get_admin_client(client)
        resp = client.post('/api/backup/restore')
        assert resp.status_code == 400
        assert 'not configured' in resp.get_json()['error']


class TestBackupHistory:
    """Tests for GET /api/backup/history."""

    def test_history_empty(self, client):
        """GET /api/backup/history returns empty history when no backups."""
        client = _get_admin_client(client)
        resp = client.get('/api/backup/history')
        assert resp.status_code == 200
        data = resp.get_json()
        assert data['history'] == []

    def test_history_requires_admin(self, client):
        """GET /api/backup/history without auth returns 401."""
        resp = client.get('/api/backup/history')
        assert resp.status_code == 401


class TestBackupSettings:
    """Tests for POST /api/backup/settings."""

    def test_update_backup_time(self, client):
        """POST /api/backup/settings updates backup_time."""
        client = _get_admin_client(client)
        resp = client.post('/api/backup/settings',
                           json={'backup_time': '04:30'},
                           content_type='application/json')
        assert resp.status_code == 200

        status = client.get('/api/backup/status').get_json()
        assert status['backup_time'] == '04:30'

    def test_update_backup_time_invalid(self, client):
        """POST /api/backup/settings with bad time returns 400."""
        client = _get_admin_client(client)
        resp = client.post('/api/backup/settings',
                           json={'backup_time': '25:00'},
                           content_type='application/json')
        assert resp.status_code == 400

    def test_update_backup_path(self, client):
        """POST /api/backup/settings updates backup_path."""
        client = _get_admin_client(client)
        resp = client.post('/api/backup/settings',
                           json={'backup_path': 'my-custom-path'},
                           content_type='application/json')
        assert resp.status_code == 200

        status = client.get('/api/backup/status').get_json()
        assert status['backup_path'] == 'my-custom-path'
