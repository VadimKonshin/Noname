"""Yandex Delivery calculator for the other-day platform.

The price stored on an order always comes from this response, never from the form.
Without a token and a warehouse id the shop keeps the fixed tariff on the method.
Creating a shipment in Yandex is a later step: checkout only stores the price and the pickup point.
"""
import json
import logging
import re
import ssl
import urllib.request
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

import certifi
from django.conf import settings

logger = logging.getLogger(__name__)

ALLOWED_HOSTS = {'b2b-authproxy.taxi.yandex.net', 'b2b.taxi.tst.yandex.net'}
MAX_POINTS = 12
MAX_BODY = 8_000_000
_STATION = re.compile(r'^[0-9a-fA-F-]{8,64}$')
_MONEY = re.compile(r'\d+(?:[.,]\d+)?')


class YandexUnavailable(Exception):
    """The carrier did not return a usable price. Callers must not invent one."""


class YandexQuote:
    def __init__(self, price, eta, points, city, pieces, weight):
        self.price = price
        self.eta = eta
        self.points = points
        self.city = city
        self.pieces = pieces
        self.weight = weight


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise YandexUnavailable


def configured():
    token = settings.YANDEX_DELIVERY_TOKEN
    station = settings.YANDEX_DELIVERY_STATION_ID
    return bool(
        token
        and len(token) <= 2048
        and not any(character.isspace() or ord(character) < 32 for character in token)
        and _STATION.fullmatch(station or '')
    )


def quote_delivery(city, pieces, weight_grams, point_id=''):
    """Points for the city. The price is calculated only for a point from that list."""
    if not configured():
        raise YandexUnavailable
    place = ' '.join(str(city or '').split())
    if not 2 <= len(place) <= 120:
        raise YandexUnavailable
    pieces = max(1, min(int(pieces), 50))
    weight = max(100, min(int(weight_grams), 30000))
    chosen = (point_id or '').strip()
    if chosen and not _STATION.fullmatch(chosen):
        chosen = ''
    points = _points(_geo_id(place))
    if not points:
        raise YandexUnavailable
    match = next((point for point in points if point['code'] == chosen), None)
    if match is None:
        return YandexQuote(price=None, eta='', points=points, city=place, pieces=pieces, weight=weight)
    price, eta = _price(match['code'], weight)
    return YandexQuote(price=price, eta=eta, points=points, city=place, pieces=pieces, weight=weight)


def _geo_id(city):
    payload = _request('POST', '/api/b2b/platform/location/detect', {'location': city})
    variants = payload.get('variants') if isinstance(payload, dict) else None
    candidates = variants if isinstance(variants, list) else [payload]
    for item in candidates:
        if not isinstance(item, dict):
            continue
        geo = _positive_int(item.get('geo_id', item.get('geoId')))
        if geo is not None:
            return geo
    raise YandexUnavailable


def _points(geo_id):
    payload = _request('POST', '/api/b2b/platform/pickup-points/list', {
        'geo_id': geo_id,
        'type': 'pickup_point',
        'payment_methods': ['already_paid'],
        'operator_ids': ['market_l4g'],
    })
    rows = payload.get('points') if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return []
    points = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        code = str(item.get('id') or '').strip()
        if not _STATION.fullmatch(code):
            continue
        address = item.get('address') if isinstance(item.get('address'), dict) else {}
        full = str(address.get('full_address') or '').strip()
        if not full:
            locality = str(address.get('locality') or '').strip()
            street = str(address.get('street') or '').strip()
            house = str(address.get('house') or '').strip()
            full = ', '.join(part for part in (locality, street, house) if part)
        name = str(item.get('name') or '').strip()
        if not full:
            continue
        points.append({'code': code, 'name': (name or 'Пункт выдачи')[:120], 'address': full[:250]})
        if len(points) == MAX_POINTS:
            break
    return points


def _price(point_id, weight):
    payload = _request('POST', '/api/b2b/platform/pricing-calculator', {
        'source': {'platform_station_id': settings.YANDEX_DELIVERY_STATION_ID},
        'destination': {'platform_station_id': point_id},
        'tariff': 'self_pickup',
        'total_weight': weight,
        'payment_method': 'already_paid',
        'places': [{
            'physical_dims': {'weight_gross': weight, 'dx': 20, 'dy': 15, 'dz': 10},
        }],
    })
    if not isinstance(payload, dict):
        raise YandexUnavailable
    price = _money(payload.get('pricing_total'))
    if price is None or price <= 0:
        raise YandexUnavailable
    days = payload.get('delivery_days')
    if isinstance(days, int) and not isinstance(days, bool) and 1 <= days <= 60:
        eta = f'{days} дн.'
    else:
        eta = ''
    return price, eta


def _positive_int(value):
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value <= 0 or value > 2_000_000_000:
        return None
    return value


def _money(value):
    if isinstance(value, str):
        found = _MONEY.search(value.replace(' ', ''))
        value = found.group(0).replace(',', '.') if found else ''
    try:
        amount = Decimal(str(value)).quantize(Decimal('0.01'))
    except (InvalidOperation, TypeError, ValueError):
        return None
    if amount < 0 or amount > Decimal('100000.00'):
        return None
    return amount


def _base_url():
    parsed = urlsplit(settings.YANDEX_DELIVERY_API_URL.strip())
    host = (parsed.hostname or '').lower()
    if (
        parsed.scheme != 'https'
        or host not in ALLOWED_HOSTS
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.port not in (None, 443)
        or parsed.path not in ('', '/')
    ):
        raise YandexUnavailable
    return f'https://{host}'


def _request(method, path, payload):
    if not path.startswith('/api/b2b/platform/'):
        raise YandexUnavailable
    data = json.dumps(payload).encode()
    headers = {
        'Accept': 'application/json',
        'Content-Type': 'application/json',
        'Authorization': f'Bearer {settings.YANDEX_DELIVERY_TOKEN}',
        'User-Agent': 'NoName',
    }
    request = urllib.request.Request(f'{_base_url()}{path}', data=data, headers=headers, method=method)
    context = ssl.create_default_context(cafile=certifi.where())
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.HTTPSHandler(context=context))
    try:
        with opener.open(request, timeout=8) as response:
            raw = response.read(MAX_BODY + 1)
    except YandexUnavailable:
        raise
    except Exception:
        logger.warning('Yandex Delivery request failed for %s', path)
        raise YandexUnavailable
    if len(raw) > MAX_BODY:
        raise YandexUnavailable
    try:
        parsed = json.loads(raw.decode())
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise YandexUnavailable
    if not isinstance(parsed, dict):
        raise YandexUnavailable
    return parsed
