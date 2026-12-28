"""
Web Push: sending a notification to a browser that subscribed to them.

A browser hands out an address at its vendor's push service plus two keys. The
message is encrypted for those keys (RFC 8291, "aes128gcm") and posted to the
address, signed with the site's own key pair (VAPID, RFC 8292) so that the push
service knows who is sending.

The key pair is made once with `manage.py webpush_keys` and kept in local.py as
WEBPUSH_VAPID_PRIVATE_KEY and WEBPUSH_VAPID_PUBLIC_KEY. Without them push is off.
"""
import base64
import json
import os
import struct
import time
from urllib.parse import urlsplit

import requests
from django.conf import settings

# The address comes from the browser, which means from anybody. The server only
# ever posts to the push services of the browser vendors.
PUSH_SERVICES = (
    'fcm.googleapis.com',           # Chrome and other Chromium browsers
    'push.services.mozilla.com',    # Firefox
    'push.apple.com',               # Safari
    'notify.windows.com',           # Edge
)
TIMEOUT_SECONDS = 5
# How long the push service keeps a message for a browser that is not running
KEEP_SECONDS = 24 * 3600


def is_configured():
    return bool(getattr(settings, 'WEBPUSH_VAPID_PRIVATE_KEY', '')
                and getattr(settings, 'WEBPUSH_VAPID_PUBLIC_KEY', ''))


def public_key():
    return settings.WEBPUSH_VAPID_PUBLIC_KEY if is_configured() else None


def is_push_service(endpoint):
    try:
        parts = urlsplit(endpoint)
        host = (parts.hostname or '').lower()
        port = parts.port
    except ValueError:
        return False
    return (parts.scheme == 'https' and port in (None, 443) and not parts.username
            and any(host == service or host.endswith('.' + service)
                    for service in PUSH_SERVICES))


def send(endpoint, p256dh, auth, message):
    """
    Send the message (a dict) to one subscription and return the HTTP status of the
    push service. 404 and 410 mean the subscription is gone for good.
    """
    if not is_push_service(endpoint):
        return 404
    response = requests.post(
        endpoint,
        data=encrypt(json.dumps(message).encode(), p256dh, auth),
        headers={
            'Authorization': authorization(endpoint),
            'Content-Encoding': 'aes128gcm',
            'Content-Type': 'application/octet-stream',
            'TTL': str(KEEP_SECONDS),
        },
        timeout=TIMEOUT_SECONDS,
        allow_redirects=False,
    )
    return response.status_code


def encrypt(plaintext, p256dh, auth):
    """ The body of a push message for the browser with these two keys (RFC 8291) """
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    def derive(length, salt, info, secret):
        return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(secret)

    browser_public_bytes = _decode(p256dh)
    browser_public = ec.EllipticCurvePublicKey.from_encoded_point(
        ec.SECP256R1(), browser_public_bytes)
    # A new key pair for every message
    own_private = ec.generate_private_key(ec.SECP256R1())
    own_public_bytes = _point(own_private.public_key())

    shared = own_private.exchange(ec.ECDH(), browser_public)
    secret = derive(32, _decode(auth),
                    b'WebPush: info\x00' + browser_public_bytes + own_public_bytes, shared)
    salt = os.urandom(16)
    key = derive(16, salt, b'Content-Encoding: aes128gcm\x00', secret)
    nonce = derive(12, salt, b'Content-Encoding: nonce\x00', secret)

    # \x02 marks the last (here the only) record
    ciphertext = AESGCM(key).encrypt(nonce, plaintext + b'\x02', None)
    header = salt + struct.pack('>IB', 4096, len(own_public_bytes)) + own_public_bytes
    return header + ciphertext


def authorization(endpoint):
    """ The Authorization header that says the message is from this site (RFC 8292) """
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

    parts = urlsplit(endpoint)
    claims = {
        'aud': '%s://%s' % (parts.scheme, parts.netloc),
        'exp': int(time.time()) + 12 * 3600,
        'sub': getattr(settings, 'WEBPUSH_VAPID_SUBJECT', 'https://www.dwitter.net'),
    }
    unsigned = '%s.%s' % (_encode(json.dumps({'typ': 'JWT', 'alg': 'ES256'}).encode()),
                          _encode(json.dumps(claims).encode()))
    private = ec.derive_private_key(
        int.from_bytes(_decode(settings.WEBPUSH_VAPID_PRIVATE_KEY), 'big'), ec.SECP256R1())
    r, s = decode_dss_signature(private.sign(unsigned.encode(), ec.ECDSA(hashes.SHA256())))
    signature = _encode(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))
    return 'vapid t=%s.%s, k=%s' % (unsigned, signature, settings.WEBPUSH_VAPID_PUBLIC_KEY)


def new_keys():
    """ A new (private, public) key pair in the form the settings take """
    from cryptography.hazmat.primitives.asymmetric import ec

    private = ec.generate_private_key(ec.SECP256R1())
    number = private.private_numbers().private_value
    return _encode(number.to_bytes(32, 'big')), _encode(_point(private.public_key()))


def _point(public_key):
    from cryptography.hazmat.primitives import serialization
    return public_key.public_bytes(serialization.Encoding.X962,
                                   serialization.PublicFormat.UncompressedPoint)


def _encode(data):
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode()


def _decode(text):
    return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))
