# Périphériques

App du lab (Django + Angular) qui donne accès, par droits individuels, aux périphériques de l'hôte
branchés en USB : **webcams** (direct, enregistrements) et **haut-parleur** (prise de parole).
Elle ne touche jamais aux appareils elle-même : c'est le rôle de lab-media.

## Rôle de lab-media

- **lab-media** voit les appareils de l'hôte, fait tourner MediaMTX (direct WebRTC/HLS) et enregistre.
  Il décrit chaque appareil dans `GET /v1/devices` (identifiant `usb-<vid>-<pid>-…`, chemins de
  lecture ou de prise de parole) et prévient l'app avant chaque lecture ou publication par un
  **hook** (`/api/media-auth/`).
- **L'app** ne garde que ce qui lui est propre : le nom d'affichage, les droits, les sessions en
  cours (pour pouvoir les expulser). Les chemins MediaMTX viennent toujours de lab-media, ils ne
  sont jamais recomposés.
- L'inventaire est synchronisé à la demande (cache de 10 s, `DEVICE_SYNC_TTL_S`). Si lab-media ne
  répond pas, les périphériques déjà connus restent affichés.
- Réglages : voir `.env.example` (`MEDIA_API_URL`, identifiants de contrôle, clé du hook,
  `PERIPHERIQUES_ADMIN_GROUPS`, `PERIPHERIQUES_BRIDGE_KEY`). Aucune valeur n'est dans le dépôt.

## Droits par email

- Un droit lie **l'email d'un compte du realm Keycloak** à **un périphérique** : Vidéo, Micro (si la
  webcam en a un) ou Parler (haut-parleur seulement, seule capacité qu'il admet).
- L'email est vérifié auprès de Keycloak à l'octroi. Un droit n'ouvre la relecture que pour les
  enregistrements **postérieurs** à son octroi ; le retirer puis le redonner remet ce point de départ à zéro.
- Retirer un droit, ou oublier un périphérique débranché, **expulse** aussitôt les lectures ou prises
  de parole en cours.
- Seuls les membres des groupes `PERIPHERIQUES_ADMIN_GROUPS` (défaut `developers`) gèrent les droits.
  Un autre membre reçoit 403 sur `/api/admin/…`.

## Pages

| Page | Accès | Contenu |
| --- | --- | --- |
| Direct | tous | caméras autorisées, direct, bouton « Parler » |
| Enregistrements | tous | relecture des segments autorisés |
| Droits | admins des droits | droits par email et par périphérique ; carte « Direct et enregistrements » (coupure générale, réactivation) |
| Périphériques | admins des droits | webcams et haut-parleur détectés, nom d'affichage (1 à 60 caractères, unique), interrupteur d'enregistrement, oubli d'un périphérique débranché |
| Matériel conseillé | admins des droits | catalogue de matériel conseillé (lu tel quel, sans cache) |

Toute webcam branchée une fois apparaît sans action humaine, sous un nom « Modèle », « Modèle 2 », etc.

## Coupure et pont google-agenda

La coupure expulse tous les directs, suspend les enregistrements (rétablis à la levée) et refuse tout
jeton Keycloak. Le pont `POST /api/bridge/model-cameras/` (clé serveur) permet à google-agenda de
montrer les caméras d'un modèle à ses watchers, sans être soumis à la coupure.

## Tests

```
cd backend && python manage.py test --settings=config.settings_test
cd frontend && npm ci && npm run build
```

Les tests backend tournent sur SQLite avec des réglages figés (`config/settings_test.py`) ; sans
`--settings` ils prendraient le `.env` de service.

## Limites connues

- Le direct est en **H.264** : le Chromium du runner de test ne le décode pas, donc l'image du direct
  n'est vérifiée qu'à la main dans un vrai navigateur (lot 3 de la feuille de route).
- WebRTC depuis le WAN suppose le port 8189 redirigé vers l'hôte ; non vérifié à ce jour.
- Une seule personne parle à la fois sur le haut-parleur ; rien n'est enregistré ni écouté.
- Les parcours réels de la coupure et du haut-parleur restent à essayer (lots 5 et 6).
