"""Écoute en boucle imposée sur un haut-parleur (contrat haut-parleur v3, §10).

Logique commune au pont (I7, `api.bridge`, droit du MODÈLE) et aux routes Keycloak de la page
Direct (`api.views.DeviceLoopView`, droit de l'utilisateur) — chacune contrôle d'abord son
propre droit, puis passe ici :

  * `check_upload` : message ≤ 5 Mio, type audio/webm | audio/ogg | audio/mp4 (paramètres de
    codec tolérés, envoyés sans eux à lab-media), répétitions vides (sans fin) ou 1–1000 ;
  * `impose` : PUT I6, réponse relayée (201 + `loop`, 409, 413, 415, 400 ; 502 si lab-media
    injoignable ou sans la route — un 404 de lab-media n'est jamais « haut-parleur inconnu ») ;
    ligne de journal (`SpeakerLoop`) à chaque boucle acceptée ;
  * `stop` : DELETE I6 (204, idempotent ; 502 si injoignable) ;
  * `stop_revoked` : retrait du droit « Parler » de celui pour qui la boucle a été imposée ⇒
    DELETE I6, à côté de l'expulsion de la parole (`api.kick.kick_revoked`) ;
  * `stop_all_for_cutoff` : activation de la coupure ⇒ DELETE I6 sur chaque haut-parleur dont
    la boucle n'a pas été imposée par le pont.

Coupure (§10.10, v3.2 du 2026-11-27) : comme pour la parole, **le pont y échappe** — une boucle
imposée depuis google-agenda n'est ni bloquée ni arrêtée. Une boucle de la page Direct (jeton
Keycloak) est arrêtée à l'activation et ne peut pas être imposée pendant (403 `cutoff`).
`impose` relit la coupure avant le PUT puis juste après (origine `keycloak` seulement) : une
boucle acceptée par lab-media pendant l'activation est arrêtée aussitôt (l'activation inscrit
la coupure en base avant d'arrêter les boucles, donc l'un des deux la voit). L'arrêt reste
permis pendant la coupure. Le hook n'est pas concerné (la boucle ne passe pas par WHIP).

Journal : emails, identifiant du haut-parleur, taille, répétitions — jamais la clé du pont, ni
le contenu du message, ni son nom de fichier.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from django.utils import timezone

from . import inventory, media_client
from .access import kind_allowed, rights_for
from .models import Cutoff, Device, SpeakerLoop

log = logging.getLogger('api.loops')

# Marge d'en-têtes multipart au-delà du message : une requête plus lourde est refusée (413)
# avant même d'être lue.
MULTIPART_SLACK = 64 * 1024
_REPETITIONS = re.compile(r'^[0-9]{1,4}$')

MESSAGES = {
    'loop_busy': "Une boucle est déjà active sur ce haut-parleur : arrêtez-la d'abord.",
    'too_large': 'Message trop lourd : 5 Mio au plus.',
    'unsupported_media': 'Format audio non pris en charge (audio/webm, audio/ogg ou audio/mp4).',
    'bad_repetitions': 'Répétitions : un nombre entier de 1 à 1000, ou vide pour sans fin.',
    'bad_request': 'Message audio attendu (champ « audio »).',
    'empty': 'Message audio vide.',
    'media_unavailable': 'Serveur média indisponible : réessayez dans un instant.',
    'cutoff': ("Le direct est coupé par un administrateur : impossible d'imposer une écoute en "
               "boucle avant son rétablissement."),
}


class LoopError(Exception):
    """Refus à rendre tel quel : `status` HTTP et `code` (corps `{"error", "detail"}`)."""

    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status = status
        self.code = 'bad_request' if code == 'empty' else code
        self.detail = MESSAGES.get(code, code)

    def body(self) -> dict:
        return {'error': self.code, 'detail': self.detail}


@dataclass(frozen=True)
class Upload:
    data: bytes
    content_type: str
    repetitions: int | None


def too_long(content_length) -> bool:
    """Requête annoncée plus lourde que le message admis (+ marge multipart)."""
    try:
        n = int(content_length or 0)
    except (TypeError, ValueError):
        return False
    return n > media_client.LOOP_MAX_BYTES + MULTIPART_SLACK


def base_type(value) -> str:
    """« audio/webm;codecs=opus » → « audio/webm » (minuscules, sans paramètre)."""
    if not isinstance(value, str):
        return ''
    return value.split(';', 1)[0].strip().lower()


def parse_repetitions(raw) -> int | None:
    """Champ `repetitions` : absent ou vide ⇒ None (sans fin) ; sinon 1–1000 ; LoopError(400)."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise LoopError(400, 'bad_repetitions')
    raw = raw.strip()
    if raw == '':
        return None
    if not _REPETITIONS.match(raw) or not 1 <= int(raw) <= media_client.LOOP_MAX_REPETITIONS:
        raise LoopError(400, 'bad_repetitions')
    return int(raw)


def check_upload(upload, repetitions_raw) -> Upload:
    """Fichier téléversé (`UploadedFile`) et répétitions ⇒ `Upload` ; LoopError sinon.
    Ordre : présence (400), taille (413), type (415), répétitions (400)."""
    if upload is None:
        raise LoopError(400, 'bad_request')
    size = getattr(upload, 'size', None) or 0
    if size > media_client.LOOP_MAX_BYTES:
        raise LoopError(413, 'too_large')
    if size <= 0:
        raise LoopError(400, 'empty')
    # Django sépare déjà les paramètres (`content_type_extra`) ; `base_type` en filet.
    ctype = base_type(getattr(upload, 'content_type', ''))
    if ctype not in media_client.LOOP_TYPES:
        raise LoopError(415, 'unsupported_media')
    repetitions = parse_repetitions(repetitions_raw)
    data = upload.read(media_client.LOOP_MAX_BYTES + 1)
    if len(data) > media_client.LOOP_MAX_BYTES:
        raise LoopError(413, 'too_large')
    if not data:
        raise LoopError(400, 'empty')
    return Upload(data=data, content_type=ctype, repetitions=repetitions)


def speaker(slug) -> Device | None:
    """Haut-parleur connu (avec un chemin `talk`), ou None."""
    if not isinstance(slug, str) or not slug:
        return None
    return Device.objects.filter(slug=slug, kind='speaker').exclude(path_talk='').first()


def may_speak(email: str, device: Device) -> bool:
    """Droit « Parler » courant de `email` sur ce haut-parleur (relu en base)."""
    return device.is_speaker and kind_allowed(rights_for(email, device), 'talk')


def impose(device: Device, upload: Upload, *, email: str, viewer_email: str = '',
           origin: str) -> tuple[int, dict | None]:
    """PUT I6. Rend (201, loop validé ou None) ; LoopError sur refus relayé, coupure (403,
    origine `keycloak` seulement : le pont y échappe) ou 502."""
    cutoff_applies = origin != 'bridge'
    if cutoff_applies and Cutoff.is_active():
        raise LoopError(403, 'cutoff')
    try:
        raw = media_client.put_loop(device.slug, upload.data, upload.content_type,
                                    upload.repetitions)
    except media_client.LoopRefused as exc:
        log.info('Boucle refusée sur %s pour %s (%s) : HTTP %s %s — %d octets', device.slug,
                 email, origin, exc.status, exc.code, len(upload.data))
        raise LoopError(exc.status, exc.code) from exc
    except media_client.MediaError as exc:
        log.warning('Boucle sur %s impossible pour %s (%s) : %s', device.slug, email, origin, exc)
        raise LoopError(502, 'media_unavailable') from exc
    loop = inventory.parse_loop(raw)
    SpeakerLoop.objects.create(device=device, email=email.lower(),
                               viewer_email=(viewer_email or '').lower(), origin=origin,
                               size=len(upload.data), repetitions=upload.repetitions)
    if cutoff_applies and Cutoff.is_active():
        # Coupure activée pendant le PUT : la boucle ne doit pas survivre.
        try:
            media_client.delete_loop(device.slug)
        except media_client.MediaError as exc:
            log.warning('Boucle sur %s acceptée pendant la coupure, arrêt impossible : %s',
                        device.slug, exc)
        if loop is not None:
            Device.objects.filter(slug=device.slug).update(loop=loop)
        _mark_stopped(device, 'cutoff', '')
        log.info('Boucle sur %s pour %s (%s) arrêtée : coupure activée pendant son envoi',
                 device.slug, email, origin)
        raise LoopError(403, 'cutoff')
    if loop is not None:
        Device.objects.filter(slug=device.slug).update(loop=loop)
    inventory.invalidate()
    log.info('Boucle imposée sur %s par %s%s (%s) — %d octets, %s', device.slug, email,
             f' (watcher {viewer_email})' if viewer_email else '', origin, len(upload.data),
             'sans fin' if upload.repetitions is None else f'{upload.repetitions} répétition(s)')
    return 201, loop


def _mark_stopped(device: Device, reason: str, by: str) -> None:
    latest = SpeakerLoop.objects.filter(device=device).order_by('-started_at', '-id').first()
    if latest is not None and latest.stopped_at is None:
        latest.stopped_at = timezone.now()
        latest.stop_reason = reason
        latest.stopped_by = (by or '').lower()
        latest.save(update_fields=['stopped_at', 'stop_reason', 'stopped_by'])
    # Dernier état connu mis à jour tout de suite (lab-media dira la même chose à la prochaine
    # synchronisation) : la page ne montre pas « En cours » après un arrêt réussi.
    current = Device.objects.filter(slug=device.slug).values_list('loop', flat=True).first()
    if isinstance(current, dict) and current.get('active') is True:
        Device.objects.filter(slug=device.slug).update(
            loop={**current, 'active': False, 'state': 'stopped'})
    inventory.invalidate()


def stop(device: Device, *, by: str, viewer_email: str = '', origin: str) -> None:
    """DELETE I6 (204, idempotent) ; LoopError(502) si lab-media injoignable."""
    try:
        media_client.delete_loop(device.slug)
    except media_client.MediaError as exc:
        log.warning('Arrêt de la boucle sur %s impossible pour %s (%s) : %s', device.slug, by,
                    origin, exc)
        raise LoopError(502, 'media_unavailable') from exc
    _mark_stopped(device, 'stopped', by)
    log.info('Boucle arrêtée sur %s par %s%s (%s)', device.slug, by,
             f' (watcher {viewer_email})' if viewer_email else '', origin)


def stop_revoked(email: str, device: Device) -> bool:
    """Retrait du droit « Parler » : arrête la boucle du haut-parleur si c'est `email` qui l'a
    imposée (dernière ligne du journal, pas encore arrêtée) et qu'il n'a plus le droit.

    Best-effort comme l'expulsion : la révocation en base est acquise, un lab-media
    injoignable est journalisé. Une boucle imposée par quelqu'un d'autre n'est pas touchée."""
    if not device.is_speaker or may_speak(email, device):
        return False
    latest = SpeakerLoop.objects.filter(device=device).order_by('-started_at', '-id').first()
    if latest is None or latest.stopped_at is not None or latest.email != (email or '').lower():
        return False
    try:
        media_client.delete_loop(device.slug)
    except media_client.MediaError as exc:
        log.warning('Révocation : arrêt de la boucle de %s sur %s impossible : %s', email,
                    device.slug, exc)
        return False
    _mark_stopped(device, 'revoked', '')
    log.info('Boucle de %s sur %s arrêtée après retrait du droit Parler', email, device.slug)
    return True


def stop_all_for_cutoff(by: str) -> bool:
    """Activation de la coupure : DELETE I6 sur chaque haut-parleur connu, boucle affichée ou
    non (le dernier état connu peut dater), SAUF si la dernière boucle du journal, toujours
    ouverte, vient du pont (elle échappe à la coupure, comme la parole du pont). Rend False si un
    arrêt a échoué (l'admin le voit et rejoue l'activation)."""
    ok = True
    for device in Device.objects.filter(kind='speaker').exclude(path_talk='').order_by('slug'):
        latest = SpeakerLoop.objects.filter(device=device).order_by('-started_at', '-id').first()
        if latest is not None and latest.stopped_at is None and latest.origin == 'bridge':
            continue
        try:
            media_client.delete_loop(device.slug)
        except media_client.MediaError as exc:
            log.warning('Coupure : arrêt de la boucle sur %s impossible : %s', device.slug, exc)
            ok = False
            continue
        _mark_stopped(device, 'cutoff', by)
    return ok
