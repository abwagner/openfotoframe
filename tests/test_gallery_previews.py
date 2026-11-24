"""Preserve the preview routes already shipped in the production image."""
import io

from PIL import Image

import app as photo_app


def test_preview_inventory_and_thumbnails_still_require_login(client):
    assert client.get('/api/gallery/display-slides').status_code == 401
    assert client.get('/api/gallery/display-thumbnails/default/example').status_code == 401


def test_gallery_preview_inventory_and_thumbnail(auth_client, tmp_path, monkeypatch):
    slide = {'images': [{'filename': 'synthetic.png'}]}
    profile = {'id': 'default', 'width': 1920, 'height': 1080}
    monkeypatch.setattr(photo_app, '_gallery_display_slides', lambda display_id: ([slide], profile))
    monkeypatch.setattr(photo_app, 'SNAPSHOT_FOLDER', tmp_path)
    monkeypatch.setattr(photo_app, '_profile_snapshot_url', lambda *args: '/snapshots/synthetic.png')
    Image.new('RGB', (1920, 1080), 'blue').save(tmp_path / 'synthetic.png')
    response = auth_client.get('/api/gallery/display-slides')
    assert response.status_code == 200
    thumbnail = response.get_json()['slides'][0]['thumbnail_path']
    response = auth_client.get(thumbnail)
    assert response.status_code == 200
    assert response.mimetype == 'image/jpeg'
    assert max(Image.open(io.BytesIO(response.data)).size) <= 400
    assert response.headers['Cache-Control'] == 'no-store, private'
    assert auth_client.get('/api/gallery/display-thumbnails/default/missing').status_code == 404


def test_portrait_pairing_preserves_existing_crop_classification():
    assert photo_app._is_portrait({'width': 1000, 'height': 600, 'crop': {'w': 0.25, 'h': 1}})
    assert not photo_app._is_portrait({'width': 600, 'height': 1000, 'crop': {'w': 1, 'h': 0.25}})
