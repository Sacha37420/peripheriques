"""Client de l'API de contrôle de lab-media (lab-media/API.md §1) — transport seul, aucune décision.

Le backend ne parle plus jamais à MediaMTX. Tout passe par `lab-media-auth`
(MEDIA_API_URL, réseau dev-net), en Basic avec les identifiants de contrôle de
l'app (MEDIA_INTERNAL_USER / MEDIA_INTERNAL_PASSWORD), qui ne donnent accès
qu'aux chemins de l'app :

    GET  /v1/paths/<chemin>                       état d'un chemin
    GET  /v1/sessions?protocol=webrtc|hls         sessions en cours
    POST /v1/sessions/<protocol>/<id>/kick        expulsion d'un lecteur
    GET  /v1/recordings?path=<chemin>             plages enregistrées
    GET  /v1/recordings/get?path=&start=&duration=&format=fmp4    une plage, en flux
    GET    /v1/devices                            inventaire des périphériques (webcams, I1)
    PATCH  /v1/devices/<id>  {"record": bool}     interrupteur d'enregistrement
    DELETE /v1/devices/<id>                       oubli d'un périphérique débranché
    PUT    /v1/speakers/<id>/loop?repetitions=N   boucle imposée (contrat haut-parleur v3, I6)
    DELETE /v1/speakers/<id>/loop                 arrêt de la boucle (idempotent)

Brique injoignable, réponse inattendue ou identifiants refusés : `MediaError`
(ou `False` pour `path_ready`). Aucune de ces pannes n'ouvre quoi que ce soit —
la lecture en direct, elle, est refusée par la brique tant qu'elle ne peut pas
interroger notre hook.
"""
from __future__ import annotations

import logging
from urllib.parse import quote

import requests
from django.conf import settings

log = logging.getLogger('api.media')

_TIMEOUT = 5

# Protocoles dont une session de lecture peut être listée et expulsée par l'app.
# L'`id` reçu par le hook == `id` de la liste (API.md §1.2). HLS DOIT en faire
# partie : son hook n'est appelé qu'à l'ouverture de la session.
SESSION_PROTOCOLS = ('webrtc', 'hls')


class MediaError(RuntimeError):
    """lab-media injoignable ou réponse inattendue."""


class MediaAuthError(MediaError):
    """lab-media a refusé nos identifiants de contrôle (401) : erreur de
    configuration (MEDIA_INTERNAL_USER/PASSWORD ≠ lab-media/.env), pas une panne."""


class DeviceRefused(MediaError):
    """lab-media a refusé une action sur un périphérique (I1) : `status` HTTP
    (404, 409, 400) et `code` (`legacy`, `connected`, …) tels qu'il les rend."""

    def __init__(self, status: int, code: str):
        super().__init__(f'périphérique refusé : HTTP {status} {code}')
        self.status = status
        self.code = code


def _auth() -> tuple[str, str]:
    return settings.MEDIA_INTERNAL_USER, settings.MEDIA_INTERNAL_PASSWORD


def _request(method: str, path: str, *, what: str, timeout=_TIMEOUT, **kwargs) -> requests.Response:
    url = f'{settings.MEDIA_API_URL.rstrip("/")}{path}'
    try:
        resp = requests.request(method, url, auth=_auth(), timeout=timeout, **kwargs)
    except requests.RequestException as exc:
        raise MediaError(f'lab-media injoignable ({what}) : {type(exc).__name__}') from exc
    if resp.status_code == 401:
        resp.close()
        log.error('lab-media refuse les identifiants de contrôle (%s) : vérifier '
                  'MEDIA_INTERNAL_USER/PASSWORD et lab-media/.env', what)
        raise MediaAuthError(f'identifiants de contrôle refusés ({what})')
    return resp


def path_ready(path: str) -> bool:
    """`.ready` du chemin ; False si inconnu, non publié, ou lab-media
    injoignable / identifiants refusés (le périphérique s'affiche « hors ligne »)."""
    try:
        resp = _request('GET', f'/v1/paths/{quote(path)}', what='état du chemin', timeout=2)
    except MediaError:
        return False
    if resp.status_code != 200:
        return False
    try:
        return resp.json().get('ready') is True
    except (ValueError, AttributeError):
        return False


def list_sessions(protocol: str) -> list[dict]:
    """[{id, path, state, …}] : sessions en cours de `protocol` sur NOS chemins."""
    if protocol not in SESSION_PROTOCOLS:
        raise KeyError(protocol)
    resp = _request('GET', '/v1/sessions', what=f'sessions {protocol}', params={'protocol': protocol})
    if resp.status_code != 200:
        raise MediaError(f'sessions {protocol} → HTTP {resp.status_code}')
    try:
        items = resp.json()['items']
    except (ValueError, KeyError, TypeError) as exc:
        raise MediaError(f'sessions {protocol} : réponse illisible') from exc
    if not isinstance(items, list):
        raise MediaError(f'sessions {protocol} : réponse illisible')
    return items


def kick_session(protocol: str, session_id: str) -> None:
    """Expulse un lecteur. 204 : expulsé ; 404 : session déjà terminée — but atteint."""
    if protocol not in SESSION_PROTOCOLS:
        raise KeyError(protocol)
    resp = _request('POST', f'/v1/sessions/{protocol}/{quote(session_id, safe="")}/kick',
                    what=f'expulsion {protocol}')
    if resp.status_code not in (204, 404):
        raise MediaError(f'expulsion {protocol}/{session_id} → HTTP {resp.status_code}')


def playback_list(path: str) -> list[dict]:
    """[{start: iso, duration: float s}] ; [] si aucun enregistrement."""
    resp = _request('GET', '/v1/recordings', what='liste des enregistrements', params={'path': path})
    if resp.status_code != 200:
        # 404 = « pas un chemin de l'app » côté lab-media : erreur de registre, pas une liste vide.
        raise MediaError(f'liste des enregistrements → HTTP {resp.status_code}')
    try:
        items = resp.json()
    except ValueError as exc:
        raise MediaError('liste des enregistrements : réponse illisible') from exc
    if not isinstance(items, list):
        raise MediaError('liste des enregistrements : réponse illisible')
    return items


def playback_get(path: str, start_iso: str, duration_s: float) -> requests.Response:
    """Réponse **en flux** (stream=True) du fMP4 ; l'appelant la ferme."""
    resp = _request(
        'GET', '/v1/recordings/get', what='lecture d\'une plage', stream=True, timeout=(_TIMEOUT, 60),
        params={'path': path, 'start': start_iso, 'duration': duration_s, 'format': 'fmp4'},
    )
    if resp.status_code != 200:
        resp.close()
        raise MediaError(f'lecture d\'une plage → HTTP {resp.status_code}')
    return resp


# ── Inventaire des périphériques (contrat webcams v1, I1) ─────────────────────

def _error_code(resp: requests.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        return ''
    return str(body.get('error') or '') if isinstance(body, dict) else ''


def list_devices() -> list[dict]:
    """Tous les périphériques déjà vus (branchés ou non), tels que lab-media les rend."""
    resp = _request('GET', '/v1/devices', what='inventaire des périphériques')
    if resp.status_code != 200:
        raise MediaError(f'inventaire des périphériques → HTTP {resp.status_code}')
    try:
        items = resp.json()
    except ValueError as exc:
        raise MediaError('inventaire des périphériques : réponse illisible') from exc
    if not isinstance(items, list):
        raise MediaError('inventaire des périphériques : réponse illisible')
    return items


def set_device_record(device_id: str, record: bool) -> dict:
    """Interrupteur d'enregistrement : rend l'objet à jour ; `DeviceRefused` (400, 404, 409)."""
    resp = _request('PATCH', f'/v1/devices/{quote(device_id, safe="")}',
                    what='réglage d\'enregistrement', json={'record': bool(record)})
    if resp.status_code in (400, 404, 409):
        raise DeviceRefused(resp.status_code, _error_code(resp))
    if resp.status_code != 200:
        raise MediaError(f'réglage d\'enregistrement → HTTP {resp.status_code}')
    try:
        item = resp.json()
    except ValueError as exc:
        raise MediaError('réglage d\'enregistrement : réponse illisible') from exc
    if not isinstance(item, dict):
        raise MediaError('réglage d\'enregistrement : réponse illisible')
    return item


def forget_device(device_id: str) -> None:
    """Oubli d'un périphérique débranché (204) ; `DeviceRefused` sur 404 ou 409 (`connected`)."""
    resp = _request('DELETE', f'/v1/devices/{quote(device_id, safe="")}', what='oubli d\'un périphérique')
    if resp.status_code == 204:
        return
    if resp.status_code in (400, 404, 409):
        raise DeviceRefused(resp.status_code, _error_code(resp))
    raise MediaError(f'oubli d\'un périphérique → HTTP {resp.status_code}')


# ── Boucle imposée sur un haut-parleur (contrat haut-parleur v3, I6) ──────────

# Types admis par I6 (sans paramètre : « audio/webm;codecs=opus » est ramené à « audio/webm »
# par l'appelant avant envoi).
LOOP_TYPES = ('audio/webm', 'audio/ogg', 'audio/mp4')
LOOP_MAX_BYTES = 5 * 1024 * 1024
LOOP_MAX_REPETITIONS = 1000
# Codes de forme d'I6 relayés tels quels à l'appelant (pont I7, routes Keycloak).
LOOP_REFUSALS = {409: 'loop_busy', 413: 'too_large', 415: 'unsupported_media',
                 400: 'bad_repetitions'}


class LoopRefused(MediaError):
    """lab-media a refusé la boucle pour une raison de forme ou d'état (409, 413, 415, 400) :
    `status` et `code` à relayer tels quels."""

    def __init__(self, status: int, code: str):
        super().__init__(f'boucle refusée : HTTP {status} {code}')
        self.status = status
        self.code = code


def _loop_url(speaker_id: str) -> str:
    return f'/v1/speakers/{quote(speaker_id, safe="")}/loop'


def put_loop(speaker_id: str, data: bytes, content_type: str, repetitions: int | None):
    """Pose une boucle (I6). Rend l'objet `loop` brut de la réponse 201 (à valider par
    l'appelant ; None s'il n'est pas un objet JSON). `LoopRefused` sur 409/413/415/400.

    Un `404` est une `MediaError` (⇒ 502), jamais « haut-parleur inconnu » : l'appelant a déjà
    vérifié que le haut-parleur est connu ici, et un lab-media d'avant I6 répond 404 sur une
    route qu'il n'a pas encore — ce n'est pas au demandeur de croire que le haut-parleur
    n'existe pas."""
    if content_type not in LOOP_TYPES:
        raise ValueError(content_type)
    params = {} if repetitions is None else {'repetitions': str(int(repetitions))}
    resp = _request('PUT', _loop_url(speaker_id), what='pose d\'une boucle',
                    timeout=(_TIMEOUT, 30), data=data, params=params,
                    headers={'Content-Type': content_type})
    if resp.status_code == 201:
        try:
            body = resp.json()
        except ValueError:
            return None
        return body if isinstance(body, dict) else None
    if resp.status_code in LOOP_REFUSALS:
        code = _error_code(resp) or LOOP_REFUSALS[resp.status_code]
        # Code inattendu : on relaie le code fixe du contrat pour ce statut, rien d'autre.
        if code not in LOOP_REFUSALS.values():
            code = LOOP_REFUSALS[resp.status_code]
        raise LoopRefused(resp.status_code, code)
    raise MediaError(f'pose d\'une boucle → HTTP {resp.status_code}')


def delete_loop(speaker_id: str) -> None:
    """Arrête la boucle et efface le message (204, idempotent). Tout autre code — 404 compris
    (lab-media d'avant I6) — est une `MediaError`."""
    resp = _request('DELETE', _loop_url(speaker_id), what='arrêt d\'une boucle')
    if resp.status_code != 204:
        raise MediaError(f'arrêt d\'une boucle → HTTP {resp.status_code}')
