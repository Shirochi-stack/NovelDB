"""Chapter images a site serves encrypted, with the key that opens each one.

Since December 2026 kpage serves a comic chapter's image files AES-GCM encrypted
(`imageDownloadData.isEncrypted`): each file has its own `decryptKey` (16 bytes, base64url),
the file starts with the 12-byte IV, and the rest is the ciphertext with its tag. This is the
same scheme as its text files.

The key rides on the image's address as a fragment (`#nd-key=...`). A fragment is never sent to
the server, and the address is what every download path (the chapter lookahead, the export
step, the chapter cache) already carries, so each of them can decrypt the bytes it gets.
"""
import base64

_MARK = "#nd-key="


def with_image_key(url, key):
    """`url` carrying `key`, or `url` alone when there is no key."""
    key = (key or "").strip()
    if not url or not key:
        return url
    return split_image_key(url)[0] + _MARK + key


def split_image_key(url):
    """(address to request, key or "")."""
    url = url or ""
    at = url.find(_MARK)
    if at < 0:
        return url, ""
    return url[:at], url[at + len(_MARK):]


def _looks_like_image(data):
    return (data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n"
            or data[:4] == b"GIF8" or (data[:4] == b"RIFF" and data[8:12] == b"WEBP")
            or data[4:12] in (b"ftypavif", b"ftypavis"))


def decrypt_image(data, key):
    """The image in `data`, decrypted with `key`; `data` as it is when it is not encrypted.

    None when it is encrypted and the key does not open it (wrong key, cut-off download).
    """
    if not data or not key or _looks_like_image(data):
        return data
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    try:
        raw = base64.urlsafe_b64decode(key + "=" * (-len(key) % 4))
        if len(data) <= 28:
            return None
        return AESGCM(raw).decrypt(data[:12], data[12:], None)
    except (InvalidTag, ValueError):
        return None
