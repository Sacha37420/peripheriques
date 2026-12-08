"""Calcul des droits — seule source de vérité pour l'API REST, le hook (I2),
la relecture (I3) et la décision de kick (I4).

Vocabulaire :
  capacité (cap) : 'video' | 'audio' | 'speaker' — ce qu'un Grant accorde ('speaker' =
                   « Parler », publier sa voix sur un haut-parleur ; contrat haut-parleur) ;
  kind           : 'video' | 'audio' | 'av' | 'talk' — rôle d'un chemin MediaMTX parmi ceux
                   que I1 donne au périphérique (jamais déduit en découpant le chemin) ;
                   'talk' est un chemin de PUBLICATION : jamais lu (le hook le refuse en read) ;
  since          : instant d'octroi d'une capacité, borne basse de la relecture.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from django.conf import settings

from .models import Device, Grant

CAPS = ('video', 'audio', 'speaker')
# Capacités qui portent des pistes enregistrées (relecture). « Parler » n'est jamais enregistré.
TRACK_CAPS = ('video', 'audio')
KIND_CAPS: dict[str, frozenset[str]] = {
    'video': frozenset({'video'}),
    'audio': frozenset({'audio'}),
    'av': frozenset({'video', 'audio'}),
    'talk': frozenset({'speaker'}),
}


@dataclass(frozen=True)
class Right:
    allowed: bool
    since: datetime | None  # toujours renseigné quand allowed (None ⇔ refusé)


Rights = dict[str, Right]

NO_RIGHT = Right(False, None)


def rights_for(email: str, device: Device | str) -> Rights:
    """Droits courants de `email` sur `device` (relus en base à chaque appel).

    Seul un Grant compte (contrat v3) : être admin (PERIPHERIQUES_ADMIN_GROUPS)
    permet de GÉRER les droits, jamais de voir/écouter ni de relire. Un admin
    qui veut voir se donne un Grant, soumis au même `since` que tout le monde.
    """
    slug = device.slug if isinstance(device, Device) else device
    grant = Grant.objects.filter(email=(email or '').lower(), device_id=slug).first()
    if grant is None:
        return {cap: NO_RIGHT for cap in CAPS}
    out: Rights = {}
    for cap in CAPS:
        since = getattr(grant, f'{cap}_since')
        # Fail closed : un droit sans instant d'octroi n'ouvrirait aucune borne
        # de relecture — il est traité comme absent.
        out[cap] = Right(True, since) if getattr(grant, cap) and since is not None else NO_RIGHT
    return out


def has_any(rights: Rights) -> bool:
    return any(r.allowed for r in rights.values())


def kind_allowed(rights: Rights, kind: str) -> bool:
    """Lecture en direct de `<slug>/<kind>` : toutes les capacités du kind requises."""
    caps = KIND_CAPS.get(kind)
    return bool(caps) and all(rights[c].allowed for c in caps)


def can_view(rights: Rights) -> bool:
    """Un droit de lecture (vidéo ou micro) — la relecture n'a rien à offrir à « Parler »."""
    return any(rights[c].allowed for c in TRACK_CAPS)


def tracks_at(rights: Rights, instant: datetime) -> list[str]:
    """Pistes relisibles à partir de `instant` (since ≤ instant), ordre stable."""
    return [
        cap for cap in TRACK_CAPS
        if rights[cap].allowed and rights[cap].since is not None and rights[cap].since <= instant
    ]


# ── Clé de signature des tickets ─────────────────────────────────────────────

# Les tickets du pont (`pt1.`) et de la relecture sont signés par SECRET_KEY
# (`django.core.signing`). Une valeur connue de tous (défaut de settings.py, gabarit
# .env.example, vide) permettrait à quiconque d'en fabriquer pour n'importe quel email :
# aucun ticket n'est alors ni émis ni accepté.
PUBLIC_SECRET_KEYS = frozenset({'', 'CHANGE_ME'})


def signing_key_ok() -> bool:
    key = (getattr(settings, 'SECRET_KEY', '') or '').strip()
    return key not in PUBLIC_SECRET_KEYS and not key.startswith('django-insecure')


# ── Horodatages (convention commune du contrat : ISO 8601 UTC avec `Z`) ──────

def now_s() -> datetime:
    """Maintenant, tronqué à la seconde : un `since` exposé à la seconde près
    doit être exactement celui stocké, sinon un client qui relit à partir du
    `since` affiché se ferait refuser pour quelques microsecondes."""
    return datetime.now(timezone.utc).replace(microsecond=0)


def iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')


def parse_iso(value) -> datetime:
    """Analyse un ISO 8601 **avec fuseau** ; ValueError sinon."""
    if not isinstance(value, str):
        raise ValueError('horodatage attendu')
    dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if dt.tzinfo is None:
        raise ValueError('fuseau requis (ex. 2026-10-04T12:00:00Z)')
    return dt.astimezone(timezone.utc)
