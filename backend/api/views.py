import json
import logging

from django.conf import settings
from django.http import HttpResponse

from django.db import IntegrityError, transaction
from django.db.models import Count, F
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import APIException, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from . import cutoff, inventory, keycloak_admin, loops, media_client
from .access import CAPS, has_any, iso, now_s, rights_for
from .kick import kick_paths, kick_revoked
from .models import Cutoff, Device, Grant
from .permissions import IsPeripheriquesAdmin
from .serializers import (NO_ACCOUNT, GrantCreateSerializer, GrantSerializer,
                          GrantUpdateSerializer)

log = logging.getLogger('api.views')


class KeycloakUnavailable(APIException):
    status_code = 503
    default_detail = "Impossible de vérifier l'email auprès de Keycloak pour l'instant."


class MeView(APIView):
    """GET /api/me/ → {email, is_admin}"""

    def get(self, request):
        return Response({'email': request.user.email, 'is_admin': request.user.is_admin})


def devices_in_order():
    """Ordre de I1 : premier branchement d'abord ; l'inconnu (jamais vu) en dernier."""
    return Device.objects.order_by(F('first_seen').asc(nulls_last=True), 'slug')


def _online(device: Device) -> bool:
    if device.is_speaker:
        # Haut-parleur : pas de chemin à interroger (rien n'y est publié tant que personne ne
        # parle) — c'est l'état de son lecteur dans l'inventaire (I1) qui fait foi.
        return device.connected and device.state in ('idle', 'talking')
    return bool(device.path_av) and media_client.path_ready(device.path_av)


class DeviceListView(APIView):
    """GET /api/devices/ — périphériques visibles et droits de l'appelant.

    `paths` : chemins donnés par lab-media (I1) — le frontend les utilise tels quels, sans
    jamais les recomposer ; `paths.talk` (haut-parleur) est le chemin où PUBLIER (WHIP)."""

    def get(self, request):
        inventory.sync()
        user = request.user
        out = []
        for device in devices_in_order():
            # v3 : admin compris, seuls les périphériques avec un Grant.
            rights = rights_for(user.email, device)
            if not has_any(rights):
                continue
            out.append({
                'slug': device.slug,
                'kind': device.kind,
                'label': device.label,
                'state': device.state,
                'online': _online(device),
                'has_audio': device.has_audio,
                'paths': device.paths(),
                # Haut-parleur : état réel de la sortie (I1 v2), affichage seul ; null = inconnu.
                'output': device.output_view(),
                # Haut-parleur : boucle imposée (I6 / I1 v3) ; null = aucune connue.
                'loop': device.loop_view(),
                **{cap: {'allowed': rights[cap].allowed, 'since': iso(rights[cap].since)}
                   for cap in CAPS},
            })
        return Response(out)


CUTOFF_LOOP = ("Le direct est coupé par un administrateur : impossible d'imposer une écoute en "
               "boucle avant son rétablissement.")
NO_SPEAKER_RIGHT = "Vous n'avez pas le droit Parler sur ce haut-parleur."


class DeviceLoopView(APIView):
    """/api/devices/<slug>/loop/ (contrat haut-parleur v3, §10.8) — page Direct, jeton Keycloak.

    POST (multipart : audio, repetitions vide = sans fin) : impose une boucle — droit « Parler »
    de l'utilisateur **et** coupure inactive, comme pour parler. DELETE : l'arrête — tout
    titulaire du droit « Parler » sur ce haut-parleur. Réponses de lab-media relayées comme par
    le pont (201 + loop, 409, 413, 415, 400, 502)."""

    def _device(self, request, slug):
        device = loops.speaker(slug)
        if device is None:
            return None, Response({'detail': 'Haut-parleur inconnu.'}, status=404)
        if not loops.may_speak(request.user.email, device):
            return None, Response({'error': 'forbidden', 'detail': NO_SPEAKER_RIGHT}, status=403)
        return device, None

    def post(self, request, slug):
        if loops.too_long(request.META.get('CONTENT_LENGTH')):
            err = loops.LoopError(413, 'too_large')
            return Response(err.body(), status=err.status)
        device, refusal = self._device(request, slug)
        if refusal is not None:
            return refusal
        if Cutoff.is_active():
            return Response({'error': 'cutoff', 'detail': CUTOFF_LOOP}, status=403)
        if request.content_type.split(';', 1)[0].strip() != 'multipart/form-data':
            err = loops.LoopError(400, 'bad_request')
            return Response(err.body(), status=err.status)
        files = request.FILES
        data = request.POST
        if set(files) != {'audio'} or len(files.getlist('audio')) != 1 \
                or set(data) - {'repetitions'} or len(data.getlist('repetitions')) > 1:
            err = loops.LoopError(400, 'bad_request')
            return Response(err.body(), status=err.status)
        try:
            upload = loops.check_upload(files.get('audio'), data.get('repetitions'))
            code, loop = loops.impose(device, upload, email=request.user.email, origin='keycloak')
        except loops.LoopError as err:
            return Response(err.body(), status=err.status)
        return Response(loop, status=code)

    def delete(self, request, slug):
        device, refusal = self._device(request, slug)
        if refusal is not None:
            return refusal
        try:
            loops.stop(device, by=request.user.email, origin='keycloak')
        except loops.LoopError as err:
            return Response(err.body(), status=err.status)
        return Response(status=status.HTTP_204_NO_CONTENT)


class GrantViewSet(mixins.ListModelMixin, mixins.CreateModelMixin,
                   mixins.RetrieveModelMixin, mixins.UpdateModelMixin,
                   mixins.DestroyModelMixin, viewsets.GenericViewSet):
    """Droits par email — admins uniquement. PUT désactivé : PATCH seulement."""

    queryset = Grant.objects.select_related('device')
    permission_classes = [IsPeripheriquesAdmin]
    http_method_names = ['get', 'post', 'patch', 'delete', 'head', 'options']

    @action(detail=False, methods=['get'], url_path='devices')
    def devices(self, request):
        """GET /api/grants/devices/ (v4) — TOUS les périphériques, pour le
        sélecteur de la page Droits, indépendamment de tout Grant. Sans elle, un
        admin sans Grant ne pouvait accorder aucun droit, même à lui-même.
        Route de liste : le SimpleRouter la déclare avant `grants/<pk>/`."""
        inventory.sync()
        return Response([
            {'slug': d.slug, 'kind': d.kind, 'label': d.label, 'online': _online(d),
             'has_audio': d.has_audio, 'state': d.state, 'connected': d.connected}
            for d in devices_in_order()
        ])

    def get_serializer_class(self):
        if self.action == 'create':
            return GrantCreateSerializer
        if self.action == 'partial_update':
            return GrantUpdateSerializer
        return GrantSerializer

    def perform_create(self, serializer):
        email = serializer.validated_data['email']
        try:
            exists = keycloak_admin.find_user_by_email(email) is not None
        except keycloak_admin.KeycloakAdminError as exc:
            log.error('Vérification Keycloak de %s impossible : %s', email, exc)
            raise KeycloakUnavailable() from exc
        if not exists:
            raise ValidationError({'email': [NO_ACCOUNT]})
        now = now_s()
        data = serializer.validated_data
        serializer.save(
            granted_by=self.request.user.email,
            video_since=now if data.get('video') else None,
            audio_since=now if data.get('audio') else None,
            speaker_since=now if data.get('speaker') else None,
        )

    def partial_update(self, request, *args, **kwargs):
        grant = self.get_object()
        ser = GrantUpdateSerializer(grant, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        now = now_s()
        revoked = False
        with transaction.atomic():
            grant = Grant.objects.select_for_update().get(pk=grant.pk)
            for cap in CAPS:
                if cap not in ser.validated_data:
                    continue
                new = ser.validated_data[cap]
                old = getattr(grant, cap)
                if new and not old:
                    setattr(grant, f'{cap}_since', now)
                elif old and not new:
                    setattr(grant, f'{cap}_since', None)
                    revoked = True
                setattr(grant, cap, new)
            grant.granted_by = request.user.email
            grant.save()
        if revoked:
            kick_revoked(grant.email, grant.device)
            loops.stop_revoked(grant.email, grant.device)
        return Response(GrantSerializer(grant).data)

    def update(self, request, *args, **kwargs):  # PUT
        return self.http_method_not_allowed(request, *args, **kwargs)

    def destroy(self, request, *args, **kwargs):
        grant = self.get_object()
        email, device = grant.email, grant.device
        grant.delete()
        kick_revoked(email, device)
        loops.stop_revoked(email, device)
        return Response(status=status.HTTP_204_NO_CONTENT)


class MaterielView(APIView):
    """GET /api/admin/materiel/ (v6, admins) — catalogue I7 servi tel quel.

    Relu à chaque requête, sans cache : quelques ko, page consultée rarement,
    et un cache par processus serverait un contenu périmé après mise à jour.
    Le JSON est seulement validé syntaxiquement ; les octets du fichier sont
    renvoyés sans transformation.
    """

    permission_classes = [IsPeripheriquesAdmin]

    def get(self, request):
        try:
            with open(settings.MATERIEL_PATH, 'rb') as fh:
                raw = fh.read()
            json.loads(raw)
        except (OSError, ValueError) as exc:
            log.error('Catalogue matériel illisible (%s) : %s', settings.MATERIEL_PATH, exc)
            return Response({'detail': 'Catalogue matériel indisponible.'}, status=503)
        return HttpResponse(raw, content_type='application/json')


# ── Gestion des périphériques (chantier webcams, admins des droits) ───────────

LABEL_MAX = 60
LABEL_ERROR = "Nom d'affichage : de 1 à 60 caractères, sur une seule ligne."
LABEL_TAKEN = "Ce nom est déjà porté par un autre périphérique : choisissez-en un autre."
MEDIA_DOWN = 'Serveur média indisponible.'
MEDIA_ODD = 'Réponse inattendue du serveur média.'
NOT_RECORDABLE = "Un haut-parleur ne s'enregistre jamais."
CUTOFF_HOLDS = ("Le direct et les enregistrements sont coupés : l'enregistrement ne peut pas "
                "être activé avant leur rétablissement (page Droits).")


class _CutoffHolds(Exception):
    pass


def admin_device(device: Device, grants: int | None = None) -> dict:
    return {
        'id': device.slug,
        'kind': device.kind,
        'label': device.label,
        'model': device.model,
        'vendor_id': device.vendor_id,
        'product_id': device.product_id,
        'serial': device.serial,
        'usb_port': device.usb_port,
        'has_audio': device.has_audio,
        'connected': device.connected,
        'state': device.state,
        'error_detail': device.error_detail,
        'record': device.record,
        'first_seen': iso(device.first_seen),
        'last_seen': iso(device.last_seen),
        'paths': device.paths(),
        'output': device.output_view(),
        'listed': device.listed,
        'grants': device.grants.count() if grants is None else grants,
    }


def _inventory_status() -> dict:
    st = inventory.status()
    return {'reachable': st['reachable'], 'checked_at': iso(st['checked_at'])}


class AdminDeviceListView(APIView):
    """GET /api/admin/devices/ — tous les périphériques déjà vus, branchés ou non."""

    permission_classes = [IsPeripheriquesAdmin]

    def get(self, request):
        inventory.sync()
        rows = devices_in_order().annotate(n_grants=Count('grants'))
        return Response({
            'inventory': _inventory_status(),
            'items': [admin_device(d, d.n_grants) for d in rows],
        })


class AdminDeviceView(APIView):
    """/api/admin/devices/<id>/ — GET ; PATCH {label?, record?} ; DELETE (oubli).

    `record` est relayé à lab-media (le réglage vit là-bas, contrat §7) ; `label` est
    propre à l'app. L'oubli est relayé à lab-media, puis le périphérique et ses
    droits sont supprimés ici et toutes les lectures ouvertes sur lui sont expulsées."""

    permission_classes = [IsPeripheriquesAdmin]

    def _device(self, slug) -> Device | None:
        return Device.objects.filter(slug=slug).first()

    def get(self, request, slug):
        device = self._device(slug)
        if device is None:
            return Response({'detail': 'Périphérique inconnu.'}, status=404)
        return Response(admin_device(device))

    def patch(self, request, slug):
        device = self._device(slug)
        if device is None:
            return Response({'detail': 'Périphérique inconnu.'}, status=404)
        body = request.data if isinstance(request.data, dict) else None
        if not body or set(body) - {'label', 'record'}:
            return Response({'detail': 'Champs admis : label, record.'}, status=400)
        label = None
        if 'label' in body:
            label = body['label']
            if not isinstance(label, str) or inventory.clean_text(label, 10_000) != label.strip() \
                    or not 1 <= len(label.strip()) <= LABEL_MAX:
                return Response({'label': [LABEL_ERROR]}, status=400)
            label = label.strip()
            if Device.label_taken(label, exclude=device.slug):
                return Response({'label': [LABEL_TAKEN]}, status=400)
        if 'record' in body and not isinstance(body['record'], bool):
            return Response({'record': ['Vrai ou faux attendu.']}, status=400)
        if 'record' in body and device.is_speaker:
            return Response({'record': [NOT_RECORDABLE]}, status=409)

        if 'record' in body:
            try:
                item = self._set_record(device, body['record'])
            except _CutoffHolds:
                return Response({'record': [CUTOFF_HOLDS]}, status=409)
            except media_client.DeviceRefused as exc:
                if exc.status == 409 and exc.code == 'legacy':
                    return Response({'record': ["L'ancienne webcam ne s'enregistre plus."]},
                                    status=409)
                if exc.status == 404:
                    return Response({'detail': 'Le serveur média ne connaît pas ce périphérique.'},
                                    status=404)
                log.warning('Réglage d\'enregistrement de %s refusé : %s', device.slug, exc)
                return Response({'detail': MEDIA_ODD}, status=502)
            except media_client.MediaError as exc:
                log.warning('Réglage d\'enregistrement de %s impossible : %s', device.slug, exc)
                return Response({'detail': MEDIA_DOWN}, status=503)
            device.record = item.get('record') is True
            inventory.invalidate()
            # Réglage explicite d'un admin : la coupure ne le rétablira pas à sa place.
            cutoff.forget(device.slug)
        if label is not None:
            previous, device.label = device.label, label
            try:
                with transaction.atomic():
                    device.save()
            except IntegrityError:
                # Course : un autre processus vient de donner ce nom (contrainte d'unicité).
                device.label = previous
                device.save()
                return Response({'label': [LABEL_TAKEN]}, status=400)
        else:
            device.save()
        return Response(admin_device(device))

    @staticmethod
    def _set_record(device: Device, record: bool) -> dict:
        """Relais à lab-media, sous le verrou de la coupure : une activation concurrente
        attend la fin de ce réglage, puis le voit dans l'inventaire et l'arrête."""
        with transaction.atomic():
            if Cutoff.locked().active and record:
                raise _CutoffHolds()
            return media_client.set_device_record(device.slug, record)

    def delete(self, request, slug):
        device = self._device(slug)
        if device is None:
            return Response({'detail': 'Périphérique inconnu.'}, status=404)
        try:
            media_client.forget_device(device.slug)
        except media_client.DeviceRefused as exc:
            if exc.status == 409:
                return Response({'detail': 'Ce périphérique est branché : il ne peut pas être '
                                           'oublié. Débranchez-le d\'abord.'}, status=409)
            if exc.status != 404:       # 404 : déjà oublié par lab-media — on termine ici
                log.warning('Oubli de %s refusé : %s', device.slug, exc)
                return Response({'detail': MEDIA_ODD}, status=502)
        except media_client.MediaError as exc:
            log.warning('Oubli de %s impossible : %s', device.slug, exc)
            return Response({'detail': MEDIA_DOWN}, status=503)
        paths = [p for p in device.paths().values() if p]
        slug = device.slug
        device.delete()                  # ses droits partent avec lui (CASCADE)
        inventory.invalidate()
        cutoff.forget(slug)              # rebranché plus tard, il revient comme neuf
        kick_paths(paths, f'oubli de {slug}')
        log.info('Périphérique %s oublié par %s', slug, request.user.email)
        return Response(status=status.HTTP_204_NO_CONTENT)
