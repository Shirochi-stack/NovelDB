"""kpage comic pages served AES-GCM encrypted (December 2026) are saved decrypted."""
import base64
import os
import types

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from external_scraper import ExternalScraper
from noveldb.core.external.image_crypto import decrypt_image, split_image_key, with_image_key
from noveldb.core.external.pipeline import ExternalPipelineMixin

JPEG = b"\xff\xd8\xff\xe0" + b"picture" * 40


def _encrypt(data):
    raw = os.urandom(16)
    iv = os.urandom(12)
    return iv + AESGCM(raw).encrypt(iv, data, None), base64.urlsafe_b64encode(raw).decode().rstrip("=")


def test_decrypts_with_the_file_key():
    sealed, key = _encrypt(JPEG)
    assert decrypt_image(sealed, key) == JPEG


def test_plain_pictures_and_keyless_files_are_kept():
    assert decrypt_image(JPEG, "anything") == JPEG
    assert decrypt_image(b"abc" * 50, "") == b"abc" * 50


def test_wrong_key_is_no_picture():
    sealed, _ = _encrypt(JPEG)
    _, other = _encrypt(JPEG)
    assert decrypt_image(sealed, other) is None


def test_key_rides_on_the_address():
    url = "https://edge.example/sdownload/resource?kid=1&filename=a.jpeg"
    keyed = with_image_key(url, "KEY_-1")
    assert split_image_key(keyed) == (url, "KEY_-1")
    assert with_image_key(url, "") == url
    assert split_image_key(url) == (url, "")


def test_image_chapter_carries_keys():
    scraper = ExternalScraper.__new__(ExternalScraper)
    files = [{"no": 1, "url": "https://edge.example/r?filename=a.jpeg", "filename": "a.jpeg", "key": "K1"},
             {"no": 2, "url": "https://edge.example/r?filename=b.jpeg", "filename": "b.jpeg", "key": ""}]
    chapter = scraper._kpage_build_image_chapter(files, "Ep 1")
    assert [split_image_key(i["url"])[1] for i in chapter["images"]] == ["K1", ""]
    assert chapter["images"][0]["url"] in chapter["contentHtml"]


def test_download_decrypts_and_sends_no_key():
    sealed, key = _encrypt(JPEG)
    asked = []

    class Session:
        def get(self, url, **_):
            asked.append(url)
            return types.SimpleNamespace(status_code=200, content=sealed, headers={})

    job = types.SimpleNamespace(_log=lambda *_: None)
    url = "https://edge.example/r?filename=a.jpeg"
    data = ExternalPipelineMixin._download_image_python(job, with_image_key(url, key), session=Session())
    assert data == JPEG
    assert asked == [url]


def test_cached_chapter_with_encrypted_bytes_is_read_again():
    unusable = ExternalPipelineMixin._cached_images_unusable
    sealed, _ = _encrypt(JPEG)
    as_data = lambda raw: "data:image/jpeg;base64," + base64.b64encode(raw).decode()
    assert unusable({"images": [{"url": "u", "data": as_data(sealed)}]})
    assert not unusable({"images": [{"url": "u", "data": as_data(JPEG)}]})
    assert not unusable({"images": [{"url": "u"}], "contentHtml": "<p>text</p>"})


def test_kpage_comic_cached_before_the_fix_is_read_again():
    unusable = ExternalPipelineMixin._cached_images_unusable
    html = '<div class="kpage-image-chapter"><img src="u"/></div>'
    assert unusable({"contentHtml": html, "images": [{"url": "u"}]})
    assert not unusable({"contentHtml": html, "images": [{"url": "u"}], "_kpageImageKeys": True})


def test_new_kpage_comic_chapters_are_marked():
    scraper = ExternalScraper.__new__(ExternalScraper)
    chapter = scraper._kpage_build_image_chapter([{"no": 1, "url": "https://e.example/r", "key": "K"}], "Ep")
    assert chapter["_kpageImageKeys"] is True
    assert not ExternalPipelineMixin._cached_images_unusable(chapter)
