"""Synchronisation de l'inventaire de lab-media vers `Device` (contrat webcams v1, I0/I1).

Quand : à la lecture des listes de périphériques (`/api/devices/`, `/api/grants/devices/`,
`/api/admin/devices/`), au plus une fois par `DEVICE_SYNC_TTL_S` secondes et par processus.
Jamais dans le hook de lecture : il ne décide que sur la base, sans appel sortant.

Règles :
  * un périphérique rendu par I1 est créé à la première lecture, nom d'affichage = `model`
    (texte brut, jamais interprété) ; ce nom n'est ensuite plus jamais réécrit ici ;
  * les noms sont uniques (casse et espaces de bord ignorés, contrainte en base) : si `model`
    est déjà pris, le nouveau reçoit « model 2 », « model 3 »… dans l'ordre `first_seen` puis
    identifiant (le premier arrivé garde le nom nu) ;
  * tout le reste (modèle, port, micro, état, chemins…) suit I1 à chaque synchronisation ;
  * lab-media injoignable ou réponse illisible : rien n'est modifié, les périphériques déjà
    connus restent utilisables, l'état « inventaire injoignable » est exposé aux admins ;
  * une entrée mal formée est ignorée (journalisée) sans empêcher les autres ;
  * un chemin déjà porté par un autre périphérique fait ignorer l'entrée : un périphérique ne
    peut jamais hériter des droits d'un autre en reprenant ses chemins ;
  * un périphérique connu ici mais absent d'une liste lue avec succès n'est pas supprimé
    (ses droits non plus) : il est marqué `listed=False` (et non branché) et un admin peut
    l'oublier.
"""
from __future__ import annotations

import logging
import math
import re
import threading
import time
from datetime import datetime, timezone as dt_timezone

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from . import media_client
from .access import iso, parse_iso
from .models import Device

log = logging.getLogger('api.inventory')

ID_RE = re.compile(r'^usb-[0-9a-f]{4}-[0-9a-f]{4}-[sp][a-z0-9-]{1,40}$')
# Haut-parleur déclaré au registre de lab-media (contrat haut-parleur, I1) : jamais un
# identifiant de webcam (`usb-…`, `webcam…`).
SPEAKER_ID_RE = re.compile(r'^[a-z][a-z0-9-]{1,40}$')
SPEAKER_STATES = ('idle', 'talking', 'error', 'offline')
# États où la sortie peut être audible (contrat haut-parleur v2, §9.4) : `audible` recopié de
# lab-media n'est gardé vrai que dans ceux-là ; error, offline et état inconnu ⇒ faux.
SPEAKER_PLAYING_STATES = ('idle', 'talking')
# RFC 3339 strict (date, « T », heure, fraction facultative, fuseau obligatoire).
_RFC3339 = re.compile(
    r'^\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}(\.\d{1,9})?([Zz]|[+-]\d{2}:\d{2})$')
OUTPUT_JACK_MAX = 64
# Boucle imposée (contrat haut-parleur v3, I6 / I1 v3).
LOOP_STATES = ('pending', 'playing', 'suspended', 'finished', 'stopped', 'error')
LOOP_ACTIVE_STATES = ('pending', 'playing', 'suspended')
LOOP_DETAIL_MAX = 300
LOOP_SYNC_TTL_S = 3.0
LEGACY_ID = 'webcam-ancienne'
LEGACY_LABEL = 'Ancienne webcam'
_CONTROL = re.compile(r'[\x00-\x1f\x7f]')
# Segments sans « . » ni « .. » (aucun segment ne commence par un point).
_PATH_RE = re.compile(r'^[A-Za-z0-9_~-][A-Za-z0-9._~-]*(/[A-Za-z0-9_~-][A-Za-z0-9._~-]*)*$')

_lock = threading.Lock()
_last_attempt: float | None = None
_status: dict = {'reachable': None, 'checked_at': None}


def status() -> dict:
    """{'reachable': bool|None, 'checked_at': datetime|None} — dernière tentative."""
    return dict(_status)


def invalidate() -> None:
    """Force la prochaine lecture à resynchroniser (après une action d'admin)."""
    global _last_attempt
    _last_attempt = None


def sync(force: bool = False) -> bool:
    """Synchronise si le cache est périmé. Renvoie l'état joignable de la dernière tentative.

    Un seul appel à la fois par processus ; une requête concurrente n'attend pas, elle lit
    la base telle qu'elle est.

    Tant qu'une boucle est active sur un haut-parleur (contrat haut-parleur v3), le cache est
    ramené à `LOOP_SYNC_TTL_S` (3 s) : Direct et Caméras relisent le compteur toutes les 3 s
    (§10.8, §10.9), un cache de 10 s le figerait."""
    global _last_attempt
    ttl = float(getattr(settings, 'DEVICE_SYNC_TTL_S', 10))
    if ttl > LOOP_SYNC_TTL_S and _loop_active():
        ttl = LOOP_SYNC_TTL_S
    now = time.monotonic()
    if not force and _last_attempt is not None and now - _last_attempt < ttl:
        return bool(_status['reachable'])
    if not _lock.acquire(blocking=False):
        return bool(_status['reachable'])
    try:
        _last_attempt = now
        try:
            items = media_client.list_devices()
        except media_client.MediaError as exc:
            log.warning('Inventaire de lab-media injoignable, périphériques connus gardés : %s', exc)
            _set_status(False)
            return False
        apply(items)
        _set_status(True)
        return True
    finally:
        _lock.release()


def _loop_active() -> bool:
    """Une boucle active sur un haut-parleur, d'après le dernier état connu (quelques lignes)."""
    return any(isinstance(loop, dict) and loop.get('active') is True
               for loop in Device.objects.filter(kind='speaker').values_list('loop', flat=True))


def _set_status(reachable: bool) -> None:
    _status.update(reachable=reachable, checked_at=timezone.now())


def clean_text(value, limit: int) -> str:
    """Texte brut d'une source externe : chaîne, sans caractère de contrôle, bornée."""
    if not isinstance(value, str):
        return ''
    return _CONTROL.sub('', value).strip()[:limit]


def _valid_path(value) -> bool:
    return isinstance(value, str) and 0 < len(value) <= 120 and bool(_PATH_RE.match(value))


def _when(item, key) -> datetime | None:
    try:
        return parse_iso(item.get(key))
    except ValueError:
        return None


def _parse(item) -> dict | None:
    """Champs d'un objet I1 validés ; None si l'entrée est inutilisable."""
    if not isinstance(item, dict):
        return None
    kind = item.get('kind', 'webcam')          # absent : lab-media d'avant les haut-parleurs
    if kind == 'speaker':
        return _parse_speaker(item)
    if kind != 'webcam':
        return None
    dev_id = item.get('id')
    if not isinstance(dev_id, str) or not (dev_id == LEGACY_ID or ID_RE.match(dev_id)):
        return None
    paths = item.get('paths')
    if not isinstance(paths, dict):
        return None
    av, video, audio = paths.get('av'), paths.get('video'), paths.get('audio')
    if not (_valid_path(av) and _valid_path(video)):
        return None
    if audio is not None and not _valid_path(audio):
        return None
    if paths.get('talk') is not None:
        return None                          # une webcam ne reçoit jamais de voix
    if len({av, video, audio} - {None}) != (3 if audio else 2):
        return None                          # deux kinds sur un même chemin : incohérent

    state = item.get('state')
    return {
        'slug': dev_id,
        'kind': 'webcam',
        'model': clean_text(item.get('model'), 100),
        'vendor_id': clean_text(item.get('vendor_id'), 4),
        'product_id': clean_text(item.get('product_id'), 4),
        'serial': clean_text(item.get('serial'), 64),
        'usb_port': clean_text(item.get('usb_port'), 64),
        'has_audio': item.get('has_audio') is True and audio is not None,
        'connected': item.get('connected') is True,
        'state': state if state in Device.STATES and state not in ('idle', 'talking') else '',
        'error_detail': clean_text(item.get('error_detail'), 300) if state == 'error' else '',
        'record': item.get('record') is True,
        'first_seen': _when(item, 'first_seen'),
        'last_seen': _when(item, 'last_seen'),
        'path_av': av,
        'path_video': video,
        'path_audio': audio or '',
        'path_talk': '',
        'output': None,
        'loop': None,
        'listed': True,
    }


def _pct(value):
    """Pourcentage 0–100 (entier ou décimal fini, jamais un booléen) ; ValueError sinon."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not math.isfinite(value) or not 0 <= value <= 100:
        raise ValueError('pourcentage attendu')
    return value


def _rfc3339(value) -> str:
    """Horodatage RFC 3339 avec fuseau, rendu en UTC « Z » ; ValueError sinon."""
    if not isinstance(value, str) or not _RFC3339.match(value):
        raise ValueError('RFC 3339 attendu')
    frac = re.search(r'\.(\d+)', value)
    if frac and len(frac.group(1)) > 6:          # nanosecondes : tronquées à la microseconde
        value = value[:frac.start(1) + 6] + value[frac.end(1):]
    return iso(parse_iso(value.upper()))


def parse_output(raw, state: str) -> dict | None:
    """`output` d'un haut-parleur (I1 v2, contrat haut-parleur §9.4), validé strictement.

    None si absent (lab-media d'avant la v2) ou mal formé — un seul champ faux suffit : la
    sortie est alors « état inconnu », donc non audible. Les clés inconnues sont ignorées (et
    jamais recopiées). `audible` est RECOPIÉ, jamais recalculé (le seuil et le calcul vivent
    chez lab-media, §9.8) — mais forcé à faux hors des états `idle`/`talking` (error,
    offline, inconnu) et sans date de mesure : échec fermé."""
    if not isinstance(raw, dict):
        return None
    try:
        plugged, muted, audible = raw['plugged'], raw['muted'], raw['audible']
        if plugged is not None and not isinstance(plugged, bool):
            raise ValueError('plugged')
        if muted is not None and not isinstance(muted, bool):
            raise ValueError('muted')
        if not isinstance(audible, bool):
            raise ValueError('audible')
        volume = raw['volume_pct']
        volume = None if volume is None else _pct(volume)
        threshold = _pct(raw['min_volume_pct'])
        jack = raw['auto_muted_by']
        if jack is not None and not (isinstance(jack, str) and jack.strip()
                                     and len(jack) <= OUTPUT_JACK_MAX
                                     and not _CONTROL.search(jack)):
            raise ValueError('auto_muted_by')
        checked = raw['checked_at']
        checked = None if checked is None else _rfc3339(checked)
    except (KeyError, ValueError):
        log.warning('Inventaire : sortie de haut-parleur mal formée, traitée comme inconnue')
        return None
    return {
        'plugged': plugged,
        'volume_pct': volume,
        'muted': muted,
        'auto_muted_by': jack.strip() if jack is not None else None,
        'audible': audible and state in SPEAKER_PLAYING_STATES and checked is not None,
        'min_volume_pct': threshold,
        'checked_at': checked,
    }


def _count(value, low: int, high: int) -> int:
    """Entier dans [low, high], jamais un booléen ni un décimal ; ValueError sinon."""
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError('entier attendu')
    return value


def parse_loop(raw) -> dict | None:
    """`loop` d'un haut-parleur (I6, I1 v3 du contrat haut-parleur §10.4–10.5), validé
    strictement comme `output` : None si absent (lab-media d'avant la v3, ou aucune boucle
    posée) ou mal formé — un seul champ faux suffit. Clés inconnues ignorées, jamais recopiées.

    `active` doit concorder avec `state` (vrai exactement pour pending/playing/suspended) :
    un objet incohérent ne fait jamais croire qu'une boucle tourne, ni qu'elle est finie."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        log.warning('Inventaire : boucle de haut-parleur mal formée, traitée comme inconnue')
        return None
    try:
        active, state = raw['active'], raw['state']
        if not isinstance(active, bool) or state not in LOOP_STATES \
                or active != (state in LOOP_ACTIVE_STATES):
            raise ValueError('state')
        play_count = _count(raw['play_count'], 0, 10 ** 9)
        repetitions = raw['repetitions']
        repetitions = None if repetitions is None else _count(repetitions, 1, 1000)
        started_at = _rfc3339(raw['started_at'])
        duration = raw['duration_s']
        if duration is not None and (isinstance(duration, bool)
                                     or not isinstance(duration, (int, float))
                                     or not math.isfinite(duration) or not 0 <= duration <= 3600):
            raise ValueError('duration_s')
        detail = raw['error_detail']
        if detail is not None and not isinstance(detail, str):
            raise ValueError('error_detail')
    except (KeyError, ValueError):
        log.warning('Inventaire : boucle de haut-parleur mal formée, traitée comme inconnue')
        return None
    return {
        'active': active,
        'state': state,
        'play_count': play_count,
        'repetitions': repetitions,
        'started_at': started_at,
        'duration_s': duration,
        # Phrase sans secret selon I6 ; nettoyée et bornée quand même, et seulement en erreur.
        'error_detail': (clean_text(detail, LOOP_DETAIL_MAX) or None) if state == 'error' else None,
    }


def _parse_speaker(item: dict) -> dict | None:
    """Haut-parleur (I1) : un seul chemin, `paths.talk` ; aucun chemin de lecture ; jamais
    enregistré ; aucune identité USB."""
    dev_id = item.get('id')
    if not isinstance(dev_id, str) or not SPEAKER_ID_RE.match(dev_id) \
            or dev_id.startswith(('usb-', 'webcam')):
        return None
    paths = item.get('paths')
    if not isinstance(paths, dict):
        return None
    if any(paths.get(k) is not None for k in ('av', 'video', 'audio')):
        return None                          # un haut-parleur ne se lit jamais
    talk = paths.get('talk')
    # Garde de cohérence (pas une recomposition) : le préfixe `speaker` est celui que lab-media
    # ouvre à la publication WHIP (I2) ; un « talk » ailleurs serait une incohérence.
    if not _valid_path(talk) or not talk.startswith('speaker/'):
        return None
    state = item.get('state')
    state = state if state in SPEAKER_STATES else ''
    return {
        'slug': dev_id,
        'kind': 'speaker',
        'model': clean_text(item.get('model'), 100),
        'vendor_id': '', 'product_id': '', 'serial': '', 'usb_port': '',
        'has_audio': False,
        'connected': item.get('connected') is True and state != 'offline',
        'state': state,
        'error_detail': clean_text(item.get('error_detail'), 300) if state == 'error' else '',
        'record': False,
        'first_seen': _when(item, 'first_seen'),
        'last_seen': _when(item, 'last_seen'),
        'path_av': '', 'path_video': '', 'path_audio': '',
        'path_talk': talk,
        'output': parse_output(item.get('output'), state),
        'loop': parse_loop(item.get('loop')),
        'listed': True,
    }


def numbered(base: str, n: int, limit: int = 100) -> str:
    """« base » pour n = 1, « base 2 », « base 3 »… ; la base est raccourcie si besoin."""
    if n <= 1:
        return base[:limit]
    suffix = f' {n}'
    return base[:limit - len(suffix)].rstrip() + suffix


MAX_NUMBER = 1000


def _create(slug: str, base: str, fields: dict) -> bool:
    """Crée le périphérique sous le premier nom libre : « base », puis « base 2 », « base 3 »…

    Le contrôle préalable évite presque toutes les collisions ; la contrainte d'unicité de la
    base tranche les courses entre processus : une IntegrityError fait essayer le numéro
    suivant (dans un point de reprise), jamais une erreur 500. Renvoie False si un autre
    processus a créé le même périphérique entre-temps."""
    for n in range(1, MAX_NUMBER + 1):
        label = numbered(base, n)
        if Device.label_taken(label):
            continue
        try:
            with transaction.atomic():
                Device.objects.create(slug=slug, label=label, **fields)
            return True
        except IntegrityError:
            if Device.objects.filter(slug=slug).exists():
                return False
    raise RuntimeError(f'aucun nom libre pour {slug}')


def apply(items) -> None:
    """Applique une liste I1 lue avec succès (voir les règles en tête de module).

    Ordre de traitement déterministe — `first_seen` puis identifiant — pour que le premier
    arrivé garde le nom nu et que deux synchronisations concurrentes numérotent pareil."""
    parsed = []
    for item in items if isinstance(items, list) else []:
        fields = _parse(item)
        if fields is None:
            log.warning('Inventaire : entrée ignorée (forme inattendue)')
            continue
        parsed.append(fields)
    early = datetime.min.replace(tzinfo=dt_timezone.utc)   # jamais daté = le plus ancien (héritée)
    parsed.sort(key=lambda f: (f['first_seen'] or early, f['slug']))
    seen: set[str] = set()
    with transaction.atomic():
        for fields in parsed:
            slug = fields.pop('slug')
            if slug in seen:
                continue
            own_paths = {fields['path_av'], fields['path_video'], fields['path_audio'],
                         fields['path_talk']} - {''}
            clash = Device.objects.exclude(slug=slug).filter(
                Q(path_av__in=own_paths) | Q(path_video__in=own_paths)
                | Q(path_audio__in=own_paths) | Q(path_talk__in=own_paths)).exists()
            if clash:
                log.warning('Inventaire : %s ignoré, un de ses chemins appartient déjà à un autre '
                            'périphérique', slug)
                continue
            seen.add(slug)
            device = Device.objects.filter(slug=slug).first()
            if device is None:
                base = LEGACY_LABEL if slug == LEGACY_ID else (fields['model'] or slug)
                if _create(slug, base, fields):
                    log.info('Inventaire : nouveau périphérique %s', slug)
                    continue
                device = Device.objects.get(slug=slug)
            changed = [k for k, v in fields.items() if getattr(device, k) != v]
            if changed:
                for k in changed:
                    setattr(device, k, fields[k])
                device.save(update_fields=changed)
        # Absent de la liste : plus « branché » (sinon il ne pourrait pas être oublié, et un
        # haut-parleur resterait affiché prêt) ; I1 rétablit `connected` s'il revient.
        Device.objects.exclude(slug__in=seen).filter(listed=True).update(listed=False,
                                                                         connected=False)


def device_fields(item) -> dict | None:
    """Champs d'un objet I1 isolé (réponse de PATCH) ; None s'il est inutilisable."""
    fields = _parse(item)
    if fields is not None:
        fields.pop('slug')
    return fields
