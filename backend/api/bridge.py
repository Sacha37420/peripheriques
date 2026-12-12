"""Pont « caméras d'un modèle » (contrat webcams-modeles v1, I1 et I2).

google-agenda (cadriciel dev2, autre realm) demande, par une clé serveur, les webcams sur
lesquelles un modèle a la vidéo, et reçoit un ticket de lecture court que le navigateur du
watcher présente ensuite en `Bearer` au WHEP de lab-media. peripheriques reste seul juge :
le hook (`api.hook`) revérifie à chaque ouverture le droit **du modèle** sur le chemin.

    POST /api/bridge/model-cameras/
    Authorization: Bridge <PERIPHERIQUES_BRIDGE_KEY>
    {"model_email": "...", "viewer_email": "..."}

Règles tenues ici :
  * la clé est contrôlée en tout premier, en temps constant, avant la méthode et le corps ;
    clé absente, fausse ou pont désactivé (clé vide) ⇒ le même `404 {"detail": "Not found."}` ;
  * vue Django simple, hors DRF : aucune classe d'authentification ne s'interpose, et un jeton
    Keycloak (`Bearer`) n'est simplement pas une clé de pont ⇒ 404 ;
  * la coupure (`Cutoff`, I0) n'est jamais consultée ;
  * on ne journalise que `viewer_email`, `model_email` et le nombre de périphériques — jamais
    la clé ni le ticket.

Contrat haut-parleur v1 (I4, I5) : la réponse gagne `speakers` (toujours présente, `[]` si
aucun) — les haut-parleurs où le modèle a le droit « Parler » ; le même ticket sert aussi à
PUBLIER (WHIP) sur leur chemin `talk`, le hook revérifiant le droit « Parler » du modèle.
Contrat haut-parleur v2 (I4 v3) : chaque haut-parleur gagne `output` (état réel de la sortie,
recopié de lab-media), absent quand il est inconnu.

Contrat haut-parleur v3 (I4 v4) : chaque haut-parleur gagne `loop` (objet d'I6 recopié, ou
null). I7 : `POST/DELETE /api/bridge/model-speakers/<id>/loop/` (`model_speaker_loop`).

Ticket (I2) : `pt1.` + `django.core.signing.dumps` (SECRET_KEY, sel propre) de
`{"m": model, "v": viewer, "exp": epoch}` — 120 s pour OUVRIR des sessions WebRTC.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from datetime import datetime, timezone

from django.conf import settings
from django.core import signing
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.http import HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt

from django.http.multipartparser import MultiPartParserError

from . import inventory, loops
from .access import iso, kind_allowed, rights_for, signing_key_ok
from .models import Device

log = logging.getLogger('api.bridge')

TICKET_PREFIX = 'pt1.'
TICKET_SALT = 'peripheriques.bridge-ticket.v1'
TICKET_TTL_S = 120
_SCHEME = 'Bridge '
_FIELDS = {'model_email', 'viewer_email'}


# ── Clé ──────────────────────────────────────────────────────────────────────

def key_ok(header) -> bool:
    """`Authorization: Bridge <clé>` correct. Temps constant (empreintes de même longueur) ;
    une clé configurée vide ne valide jamais rien."""
    expected = settings.PERIPHERIQUES_BRIDGE_KEY or ''
    given = header[len(_SCHEME):] if isinstance(header, str) and header.startswith(_SCHEME) else ''
    a = hashlib.sha256(given.encode('utf-8', 'surrogatepass')).digest()
    b = hashlib.sha256(expected.encode('utf-8', 'surrogatepass')).digest()
    return hmac.compare_digest(a, b) and bool(expected) and bool(given)


def _not_found() -> JsonResponse:
    return JsonResponse({'detail': 'Not found.'}, status=404)


def _bad(detail: str) -> JsonResponse:
    return JsonResponse({'detail': detail}, status=400)


# ── Ticket ───────────────────────────────────────────────────────────────────

def issue_ticket(model_email: str, viewer_email: str) -> tuple[str, datetime]:
    exp = int(time.time()) + TICKET_TTL_S
    raw = signing.dumps({'m': model_email, 'v': viewer_email, 'exp': exp}, salt=TICKET_SALT)
    return TICKET_PREFIX + raw, datetime.fromtimestamp(exp, tz=timezone.utc)


def is_ticket(token) -> bool:
    return isinstance(token, str) and token.startswith(TICKET_PREFIX)


def read_ticket(token: str) -> tuple[str, str] | None:
    """(model_email, viewer_email) d'un ticket valide et non expiré ; None sinon."""
    if not is_ticket(token) or not signing_key_ok():
        return None
    try:
        # max_age : seconde barrière, indépendante du champ `exp` signé.
        payload = signing.loads(token[len(TICKET_PREFIX):], salt=TICKET_SALT,
                                max_age=TICKET_TTL_S + 1)
    except signing.BadSignature:          # SignatureExpired en hérite
        return None
    if not isinstance(payload, dict):
        return None
    model, viewer, exp = payload.get('m'), payload.get('v'), payload.get('exp')
    if not (isinstance(model, str) and model and isinstance(viewer, str) and viewer
            and isinstance(exp, int) and not isinstance(exp, bool)):
        return None
    if time.time() > exp:
        return None
    return model, viewer


# ── Vue I1 ───────────────────────────────────────────────────────────────────

def _email(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip().lower()
    if not value or len(value) > 254:
        return None
    try:
        validate_email(value)
    except ValidationError:
        return None
    return value


def model_devices(model_email: str) -> list[dict]:
    """Périphériques où le modèle a au moins la vidéo, triés par nom d'affichage (I1)."""
    out = []
    for device in sorted(Device.objects.filter(kind='webcam'),
                         key=lambda d: (d.label.casefold(), d.slug)):
        rights = rights_for(model_email, device)
        if not device.path_video or not kind_allowed(rights, 'video'):
            continue
        av = device.path_av if (device.has_audio and device.path_av
                                and kind_allowed(rights, 'av')) else None
        out.append({
            'id': device.slug,
            'label': device.label,
            'connected': device.connected,
            'state': device.state,
            'paths': {'video': device.path_video, 'av': av},
        })
    return out


def model_speakers(model_email: str) -> list[dict]:
    """Haut-parleurs où le modèle a le droit « Parler », triés par nom d'affichage (I4)."""
    out = []
    for device in sorted(Device.objects.filter(kind='speaker').exclude(path_talk=''),
                         key=lambda d: (d.label.casefold(), d.slug)):
        if not kind_allowed(rights_for(model_email, device), 'talk'):
            continue
        item = {
            'id': device.slug,
            'label': device.label,
            'connected': device.connected,
            'state': device.state,
        }
        # I4 v3 : `output` recopié d'I1 v2 (sans recalcul, `audible` forcé à faux hors
        # idle/talking). Sortie inconnue ⇒ clé ABSENTE, que le consommateur traite comme
        # « audible: false, état inconnu » (§9.6). Jamais pcm, carte ni error_detail.
        output = device.output_view()
        if output is not None:
            item['output'] = output
        # I4 v4 : `loop` toujours présent (objet d'I6 recopié, null si aucun ou illisible).
        item['loop'] = device.loop_view()
        item['paths'] = {'talk': device.path_talk}
        out.append(item)
    return out


@csrf_exempt
def model_cameras(request):
    # 1. Clé — avant toute autre chose, méthode comprise.
    if not key_ok(request.META.get('HTTP_AUTHORIZATION')):
        return _not_found()
    if not signing_key_ok():
        # SECRET_KEY publique : un ticket serait falsifiable — pont désactivé.
        log.error('Pont désactivé : SECRET_KEY absente ou laissée à une valeur publique.')
        return _not_found()
    if request.method != 'POST':
        return JsonResponse({'detail': 'Méthode non autorisée.'}, status=405,
                            headers={'Allow': 'POST'})
    # 2. Corps : exactement {model_email, viewer_email}, deux emails valides.
    try:
        body = json.loads(request.body or b'')
    except (ValueError, UnicodeDecodeError):
        return _bad('Corps JSON attendu.')
    if not isinstance(body, dict) or set(body) != _FIELDS:
        return _bad('Champs attendus : model_email, viewer_email.')
    model, viewer = _email(body['model_email']), _email(body['viewer_email'])
    if model is None or viewer is None:
        return _bad('Email invalide.')
    # 3. Inventaire relu au plus une fois par DEVICE_SYNC_TTL_S ; injoignable ⇒ dernier état connu.
    inventory.sync()
    devices = model_devices(model)
    speakers = model_speakers(model)
    ticket, expires_at = issue_ticket(model, viewer) if (devices or speakers) else (None, None)
    log.info('Pont : %s demande les caméras de %s — %d périphérique(s), %d haut-parleur(s)',
             viewer, model, len(devices), len(speakers))
    return JsonResponse({'model_email': model, 'devices': devices, 'speakers': speakers,
                         'ticket': ticket, 'expires_at': iso(expires_at)})


# ── Vue I7 — boucle sur un haut-parleur d'un modèle (contrat haut-parleur v3) ──

_LOOP_POST_FIELDS = {'model_email', 'viewer_email'}
_LOOP_POST_OPTIONAL = {'repetitions'}


def _loop_error(err: loops.LoopError) -> JsonResponse:
    return JsonResponse(err.body(), status=err.status)


def _single(qdict, key):
    """Valeur unique d'un champ multipart ; None s'il est répété."""
    values = qdict.getlist(key)
    return values[0] if len(values) == 1 else None


@csrf_exempt
def model_speaker_loop(request, speaker_id):
    """POST (multipart : model_email, viewer_email, audio, repetitions) — impose une boucle ;
    DELETE (JSON {model_email, viewer_email}) — l'arrête.

    Ordre : clé (même 404 que `model_cameras`), méthode, taille annoncée (413, avant lecture),
    corps (400), droit `speaker` du MODÈLE sur ce haut-parleur (sinon le même 404 : l'existence
    du haut-parleur n'est pas révélée), forme du message (413/415/400), puis lab-media.
    La coupure n'est jamais consultée (v3.2 : la boucle du pont y échappe, comme sa parole). N'importe quel watcher d'un modèle qui a le droit peut
    arrêter la boucle (google-agenda a vérifié qu'il est watcher de ce modèle)."""
    # 1. Clé — avant toute autre chose, méthode comprise.
    if not key_ok(request.META.get('HTTP_AUTHORIZATION')):
        return _not_found()
    if request.method not in ('POST', 'DELETE'):
        return JsonResponse({'detail': 'Méthode non autorisée.'}, status=405,
                            headers={'Allow': 'POST, DELETE'})
    if request.method == 'POST':
        if loops.too_long(request.META.get('CONTENT_LENGTH')):
            return _loop_error(loops.LoopError(413, 'too_large'))
        if request.content_type != 'multipart/form-data':
            return _bad('Corps multipart attendu : model_email, viewer_email, audio, repetitions.')
        try:
            post, files = request.POST, request.FILES
        except (MultiPartParserError, ValueError):
            return _bad('Corps multipart illisible.')
        fields = set(post)
        if not (_LOOP_POST_FIELDS <= fields <= _LOOP_POST_FIELDS | _LOOP_POST_OPTIONAL) \
                or set(files) != {'audio'} or len(files.getlist('audio')) != 1:
            return _bad('Champs attendus : model_email, viewer_email, audio, repetitions.')
        model, viewer = _email(_single(post, 'model_email')), _email(_single(post, 'viewer_email'))
        repetitions = post.getlist('repetitions')
        if len(repetitions) > 1:
            return _loop_error(loops.LoopError(400, 'bad_repetitions'))
    else:
        try:
            body = json.loads(request.body or b'')
        except (ValueError, UnicodeDecodeError):
            return _bad('Corps JSON attendu.')
        if not isinstance(body, dict) or set(body) != _FIELDS:
            return _bad('Champs attendus : model_email, viewer_email.')
        model, viewer = _email(body['model_email']), _email(body['viewer_email'])
    if model is None or viewer is None:
        return _bad('Email invalide.')

    # 2. Droit « Parler » du modèle, relu en base à l'instant de l'appel.
    device = loops.speaker(speaker_id)
    if device is None or not loops.may_speak(model, device):
        log.info('Pont : boucle refusée sur %s pour %s (watcher %s) — haut-parleur inconnu ou '
                 'sans droit', speaker_id if isinstance(speaker_id, str) else '?', model, viewer)
        return _not_found()

    # 3. Action.
    try:
        if request.method == 'DELETE':
            loops.stop(device, by=model, viewer_email=viewer, origin='bridge')
            return HttpResponse(status=204)
        upload = loops.check_upload(files.get('audio'),
                                    repetitions[0] if repetitions else None)
        status, loop = loops.impose(device, upload, email=model, viewer_email=viewer,
                                    origin='bridge')
    except loops.LoopError as err:
        return _loop_error(err)
    return JsonResponse(loop, status=status, safe=False)
