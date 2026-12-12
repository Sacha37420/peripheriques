from django.db import models
from django.db.models.functions import Lower, Trim


# Champs de `output` (I1 v2, contrat haut-parleur §9.4), dans l'ordre du contrat.
OUTPUT_FIELDS = ('plugged', 'volume_pct', 'muted', 'auto_muted_by', 'audible', 'min_volume_pct',
                 'checked_at')
# Champs de `loop` (I6, contrat haut-parleur v3 §10.4), dans l'ordre du contrat.
LOOP_FIELDS = ('active', 'state', 'play_count', 'repetitions', 'started_at', 'duration_s',
               'error_detail')


class Device(models.Model):
    """Périphérique de l'hôte tel que lab-media le décrit (contrat webcams, I0/I1).

    `slug` porte l'identifiant I0 calculé par lab-media (`usb-<vid>-<pid>-<s|p>…`,
    ou `webcam-ancienne` pour l'entrée héritée) : il ne change jamais pour un même
    appareil. Le nom d'affichage (`label`) est propre à l'app : `model` à la
    création, modifiable ensuite par les administrateurs des droits, jamais
    réécrit par la synchronisation.

    Les chemins MediaMTX (`path_*`) sont ceux que donne I1, jamais recomposés :
    le hook (I2), la relecture et l'expulsion retrouvent le périphérique par eux.
    Tout le reste est le dernier état connu de l'inventaire (`api.inventory`).
    """

    STATES = ('live', 'waiting', 'starting', 'error', 'offline', 'legacy',
              # haut-parleur (contrat haut-parleur, I1) : prêt / quelqu'un parle
              'idle', 'talking')
    KINDS = ('webcam', 'speaker')

    slug = models.SlugField(primary_key=True, max_length=64)
    # `webcam` (chemins de lecture av/video/audio) ou `speaker` (un seul chemin de
    # publication, `path_talk` ; contrat haut-parleur, I1). Donné par lab-media.
    kind = models.CharField(max_length=10, default='webcam')
    label = models.CharField(max_length=100)
    model = models.CharField(max_length=100, blank=True, default='')
    vendor_id = models.CharField(max_length=4, blank=True, default='')
    product_id = models.CharField(max_length=4, blank=True, default='')
    serial = models.CharField(max_length=64, blank=True, default='')
    usb_port = models.CharField(max_length=64, blank=True, default='')
    has_audio = models.BooleanField(default=False)
    connected = models.BooleanField(default=False)
    state = models.CharField(max_length=20, blank=True, default='')
    error_detail = models.CharField(max_length=300, blank=True, default='')
    record = models.BooleanField(default=False)
    first_seen = models.DateTimeField(null=True, blank=True)
    last_seen = models.DateTimeField(null=True, blank=True)
    path_av = models.CharField(max_length=120, blank=True, default='')
    path_video = models.CharField(max_length=120, blank=True, default='')
    path_audio = models.CharField(max_length=120, blank=True, default='')
    # Chemin de prise de parole d'un haut-parleur (`paths.talk` d'I1) : on y PUBLIE, personne
    # ne le lit jamais. Vide pour une webcam.
    path_talk = models.CharField(max_length=120, blank=True, default='')
    # État réel de la sortie d'un haut-parleur (contrat haut-parleur v2, I1 v2 §9.4), tel que
    # validé par `api.inventory.parse_output` : {plugged, volume_pct, muted, auto_muted_by,
    # audible, min_volume_pct, checked_at}. None = inconnu (lab-media d'avant la v2, objet mal
    # formé) ⇒ jamais audible. Toujours None pour une webcam. Un seul champ JSON plutôt que
    # sept colonnes : c'est un instantané recopié de lab-media, jamais filtré ni modifié ici,
    # et toujours rendu d'un bloc (API du frontend, pont I4 v3). AFFICHAGE SEUL : ni le hook
    # ni aucune décision de droits ne le consulte (§9.8).
    output = models.JSONField(null=True, blank=True, default=None)
    # Boucle imposée sur un haut-parleur (contrat haut-parleur v3, I6 / I1 v3) : objet `loop`
    # validé par `api.inventory.parse_loop` ({active, state, play_count, repetitions,
    # started_at, duration_s, error_detail}), recopié de lab-media ; None = aucune boucle connue
    # ou objet mal formé. Toujours None pour une webcam. Le message lui-même n'est jamais ici.
    loop = models.JSONField(null=True, blank=True, default=None)
    # Faux quand la dernière lecture réussie de l'inventaire ne le contenait plus.
    listed = models.BooleanField(default=True)

    class Meta:
        db_table = 'devices'
        ordering = ['slug']
        constraints = [
            # Deux périphériques ne portent jamais le même nom d'affichage, à la casse et aux
            # espaces de bord près (garantie en base : une course finit en IntegrityError,
            # que l'inventaire et le renommage savent traiter).
            models.UniqueConstraint(Lower(Trim('label')), name='device_label_unique_ci'),
        ]

    def __str__(self) -> str:
        return self.slug

    @classmethod
    def label_taken(cls, label: str, exclude: str | None = None) -> bool:
        """Nom déjà porté par un autre périphérique — même comparaison que la contrainte
        (`lower(trim(label))`, faite par la base)."""
        qs = cls.objects.annotate(_key=Lower(Trim('label'))).filter(
            _key=Lower(Trim(models.Value(label))))
        if exclude is not None:
            qs = qs.exclude(slug=exclude)
        return qs.exists()

    @property
    def is_speaker(self) -> bool:
        return self.kind == 'speaker'

    def output_view(self) -> dict | None:
        """`output` à rendre (frontend, pont) : copie des seuls champs d'I1 v2, `audible` vrai
        uniquement s'il l'était et que le lecteur est prêt (idle/talking) ; None si inconnu ou
        webcam."""
        out = self.output
        if not self.is_speaker or not isinstance(out, dict):
            return None
        view = {k: out.get(k) for k in OUTPUT_FIELDS}
        view['audible'] = out.get('audible') is True and self.state in ('idle', 'talking')
        return view

    def loop_view(self) -> dict | None:
        """`loop` à rendre (frontend, pont I4 v4) : copie des seuls champs d'I6 ; None si
        inconnu ou webcam."""
        loop = self.loop
        if not self.is_speaker or not isinstance(loop, dict):
            return None
        return {k: loop.get(k) for k in LOOP_FIELDS}

    def paths(self) -> dict[str, str | None]:
        """Chemins connus, par kind ; None si absent (pas de micro, pas de haut-parleur)."""
        return {'av': self.path_av or None, 'video': self.path_video or None,
                'audio': self.path_audio or None, 'talk': self.path_talk or None}

    def kind_of(self, path: str) -> str | None:
        """Kind ('av' | 'video' | 'audio' | 'talk') du chemin `path` pour CE périphérique."""
        for kind, known in self.paths().items():
            if known and known == path:
                return kind
        return None

    @classmethod
    def by_path(cls, path: str) -> 'tuple[Device, str] | tuple[None, None]':
        """Retrouve le périphérique par un chemin exact parmi ses chemins connus.
        Chemin vide, inconnu ou ambigu (deux périphériques) ⇒ (None, None)."""
        if not isinstance(path, str) or not path:
            return None, None
        found = list(cls.objects.filter(
            models.Q(path_av=path) | models.Q(path_video=path) | models.Q(path_audio=path)
            | models.Q(path_talk=path))[:2])
        if len(found) != 1:
            return None, None
        return found[0], found[0].kind_of(path)


class Grant(models.Model):
    """Droit d'un compte du realm (par email) sur un périphérique.

    `<cap>_since` est l'instant d'octroi de la capacité : il borne la relecture
    (un droit ne donne accès qu'aux enregistrements postérieurs à son octroi).
    Il est remis à zéro à chaque retrait puis ré-octroi.
    """

    email = models.EmailField(max_length=255)
    device = models.ForeignKey(Device, on_delete=models.CASCADE, related_name='grants')
    video = models.BooleanField(default=False)
    audio = models.BooleanField(default=False)
    video_since = models.DateTimeField(null=True, blank=True)
    audio_since = models.DateTimeField(null=True, blank=True)
    # « Parler » (contrat haut-parleur) : publier sa voix sur un haut-parleur. N'existe que sur
    # un haut-parleur, où c'est la seule capacité admise (et inversement sur une webcam).
    speaker = models.BooleanField(default=False)
    speaker_since = models.DateTimeField(null=True, blank=True)
    granted_by = models.EmailField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'grants'
        ordering = ['device_id', 'email']
        constraints = [
            models.UniqueConstraint(fields=['email', 'device'], name='grant_unique_email_device'),
        ]

    def __str__(self) -> str:
        return f'{self.email} → {self.device_id}'


class MediaSession(models.Model):
    """Lecture en direct — ou prise de parole sur un haut-parleur (chemin `talk`) — autorisée
    par le hook, gardée pour pouvoir l'expulser (lab-media/API.md §1.2) quand le droit correspondant est retiré.

    Purge : une ligne disparaît quand son expulsion réussit, quand une révocation
    la trouve absente des sessions listées par lab-media (session déjà terminée),
    ou au bout de `SESSION_RETENTION` (filet de sécurité, cf. api.hook).
    """

    id = models.CharField(primary_key=True, max_length=100)
    email = models.EmailField(max_length=255, db_index=True)
    path = models.CharField(max_length=120)
    protocol = models.CharField(max_length=20, blank=True)
    # Session ouverte par un ticket du pont (contrat webcams-modeles, I2) : `email` est alors
    # celui du MODÈLE (sa révocation coupe ses watchers), `viewer_email` celui du watcher
    # (journal seulement). La coupure (I0) épargne ces sessions.
    bridge = models.BooleanField(default=False)
    viewer_email = models.EmailField(max_length=255, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    last_seen = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'media_sessions'


class Cutoff(models.Model):
    """Coupure globale du direct et des enregistrements (contrat webcams-modeles, I0).

    Une seule ligne (pk = 1), lue par le hook à chaque lecture : rien n'est mis en cache, une
    coupure vaut pour toutes les lectures suivantes de tous les processus.

      * `active` : le hook refuse toute lecture par jeton Keycloak ; `PATCH record=true` → 409 ;
      * `paused` : identifiants des webcams dont l'enregistrement était actif et que la coupure
        a arrêté (ou tenté d'arrêter) — exactement celles à rétablir à la réactivation. Une
        ligne reste après une réactivation dont le rétablissement a échoué (rejouable) ;
      * `failures` : [{"id", "action": "stop" | "restore"}] — dernier échec par webcam ;
      * `media_errors` : codes fixes (`sessions`, `inventory`) d'une étape qui n'a pas pu
        joindre lab-media lors du dernier passage.
    """

    id = models.PositiveSmallIntegerField(primary_key=True, default=1)
    active = models.BooleanField(default=False)
    since = models.DateTimeField(null=True, blank=True)
    by = models.EmailField(max_length=255, blank=True, default='')
    paused = models.JSONField(default=list, blank=True)
    failures = models.JSONField(default=list, blank=True)
    media_errors = models.JSONField(default=list, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'cutoff'

    @classmethod
    def current(cls) -> 'Cutoff':
        return cls.objects.get_or_create(pk=1)[0]

    @classmethod
    def locked(cls) -> 'Cutoff':
        """La ligne, verrouillée jusqu'à la fin de la transaction en cours."""
        cls.objects.get_or_create(pk=1)
        return cls.objects.select_for_update().get(pk=1)

    @classmethod
    def is_active(cls) -> bool:
        return cls.objects.filter(pk=1, active=True).exists()


class SpeakerLoop(models.Model):
    """Journal des boucles imposées sur un haut-parleur (contrat haut-parleur v3, §10.6).

    Une ligne par boucle ACCEPTÉE par lab-media (201). Toutes les boucles passent par
    peripheriques (seule app à détenir les identifiants du préfixe `speaker`) : la ligne la plus
    récente d'un haut-parleur est donc celle de la boucle qu'il porte (ou a portée en dernier).

      * `email` : compte dont le droit « Parler » a permis d'imposer la boucle — le MODÈLE pour
        le pont, l'utilisateur connecté pour une route Keycloak. Retirer son droit `speaker`
        sur ce haut-parleur arrête la boucle (`api.loops.stop_revoked`), comme la révocation
        expulse la parole ;
      * `viewer_email` : watcher de google-agenda qui l'a imposée (pont), vide sinon ;
      * `origin` : `bridge` ou `keycloak` ;
      * `size` : taille du message en octets (le message, lui, n'est jamais gardé ici) ;
      * `stopped_at`/`stop_reason`/`stopped_by` : arrêt demandé par peripheriques (route
        DELETE, révocation ou coupure). Une boucle finie d'elle-même chez lab-media (`finished`,
        `error`) garde `stopped_at` vide : elle n'est de toute façon plus active.
    """

    ORIGINS = (('bridge', 'Pont google-agenda'), ('keycloak', 'Jeton Keycloak'))
    REASONS = (('', ''), ('stopped', 'Arrêtée'), ('revoked', 'Droit retiré'),
               ('cutoff', 'Coupure'))

    device = models.ForeignKey(Device, on_delete=models.CASCADE, related_name='loops')
    email = models.EmailField(max_length=255)
    viewer_email = models.EmailField(max_length=255, blank=True, default='')
    origin = models.CharField(max_length=10, choices=ORIGINS)
    size = models.PositiveIntegerField(default=0)
    repetitions = models.PositiveSmallIntegerField(null=True, blank=True)
    started_at = models.DateTimeField(auto_now_add=True)
    stopped_at = models.DateTimeField(null=True, blank=True)
    stop_reason = models.CharField(max_length=10, blank=True, default='', choices=REASONS)
    stopped_by = models.EmailField(max_length=255, blank=True, default='')

    class Meta:
        db_table = 'speaker_loops'
        ordering = ['-started_at', '-id']
        indexes = [models.Index(fields=['device', '-started_at'], name='speaker_loop_device_idx')]

    def __str__(self) -> str:
        return f'{self.email} → {self.device_id} ({self.started_at:%Y-%m-%d %H:%M})'
