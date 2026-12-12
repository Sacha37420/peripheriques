import { Component, OnDestroy, OnInit, inject, signal } from '@angular/core';
import { RouterLink } from '@angular/router';
import { ApiService } from '../../core/api.service';
import { Device, SpeakerLoop, StreamKind, apiErrorMessages, streamKind } from '../../core/models';
import { talkBlockReason } from '../../core/speaker-output';
import { LivePlayerComponent } from '../../shared/live-player/live-player.component';
import { NoAccessComponent } from '../../shared/no-access/no-access.component';
import { SpeakerLoopComponent } from '../../shared/speaker-loop/speaker-loop.component';
import { SpeakerOutputComponent } from '../../shared/speaker-output/speaker-output.component';
import { TalkButtonComponent } from '../../shared/talk-button/talk-button.component';

interface DirectItem {
  device: Device;
  kind: StreamKind | null;
  /** Chemin à lire, pris tel quel dans l'inventaire (I1) ; null s'il n'existe pas. */
  path: string | null;
}

/** Relecture de l'état des haut-parleurs (= cache d'inventaire du backend, §9.7). */
const SPEAKER_REFRESH_MS = 10_000;
/** Tant qu'une boucle est active : compteur relu toutes les 3 s (contrat haut-parleur v3, §10.8). */
const LOOP_REFRESH_MS = 3_000;
/** Avance de l'horloge pour l'âge de la mesure. */
const CLOCK_MS = 5_000;

const KIND_LABEL: Record<StreamKind, string> = {
  av: 'Vidéo + micro',
  video: 'Vidéo seule',
  audio: 'Micro seul',
};

@Component({
  selector: 'app-direct',
  standalone: true,
  imports: [LivePlayerComponent, NoAccessComponent, RouterLink, SpeakerLoopComponent,
            SpeakerOutputComponent, TalkButtonComponent],
  templateUrl: './direct.component.html',
  styleUrl: './direct.component.scss',
})
export class DirectComponent implements OnInit, OnDestroy {
  private api = inject(ApiService);

  readonly loading = signal(true);
  readonly errors = signal<string[]>([]);
  readonly items = signal<DirectItem[]>([]);
  /** Haut-parleurs où l'utilisateur a le droit « Parler » (contrat haut-parleur). */
  readonly speakers = signal<Device[]>([]);
  readonly kindLabel = KIND_LABEL;
  /** Instant courant, pour l'âge des mesures de sortie. */
  readonly now = signal(Date.now());

  private timers: ReturnType<typeof setInterval>[] = [];
  private refreshTimer?: ReturnType<typeof setTimeout>;
  private destroyed = false;

  ngOnInit(): void {
    this.load();
    this.timers.push(setInterval(() => this.now.set(Date.now()), CLOCK_MS));
    this.scheduleRefresh();
  }

  ngOnDestroy(): void {
    this.destroyed = true;
    this.timers.forEach(t => clearInterval(t));
    clearTimeout(this.refreshTimer);
  }

  /** Une boucle est active sur un des haut-parleurs affichés. */
  private loopActive(): boolean {
    return this.speakers().some(sp => sp.loop?.active === true);
  }

  /** Prochaine relecture : 3 s tant qu'une boucle est active, 10 s sinon. */
  private scheduleRefresh(delay?: number): void {
    clearTimeout(this.refreshTimer);
    if (this.destroyed) return;
    const ms = delay ?? (this.loopActive() ? LOOP_REFRESH_MS : SPEAKER_REFRESH_MS);
    this.refreshTimer = setTimeout(() => {
      this.refreshSpeakers();
      this.scheduleRefresh();
    }, ms);
  }

  /**
   * Boucle posée (objet rendu par le serveur) ou arrêtée / refusée (undefined) : on affiche
   * tout de suite ce qu'on sait, puis on relit l'état sans attendre le prochain tour.
   */
  onLoopChanged(slug: string, loop: SpeakerLoop | null | undefined): void {
    if (loop) {
      this.speakers.update(list => list.map(sp => sp.slug === slug ? { ...sp, loop } : sp));
    }
    this.refreshSpeakers();
    this.scheduleRefresh();
  }

  /** Raison d'interdire le démarrage d'une parole ; null si la sortie est audible. */
  blockReason(sp: Device): string | null {
    return talkBlockReason(sp.output, sp.online, sp.state);
  }

  /**
   * Relit l'état des haut-parleurs seulement (les lecteurs vidéo ne sont pas touchés), tant que
   * la page est visible. Les boutons « Parler » sont suivis par identifiant : une parole en
   * cours continue quel que soit le nouvel état (§9.7), l'enregistreur de boucle aussi.
   * Échec : on garde le dernier état.
   */
  private refreshSpeakers(): void {
    if (this.loading() || this.errors().length || document.hidden || !this.speakers().length) return;
    this.api.getDevices().subscribe({
      next: devices => this.speakers.set(
        devices.filter(d => d.kind === 'speaker' && d.speaker?.allowed)),
      error: () => undefined,
    });
  }

  load(): void {
    this.loading.set(true);
    this.errors.set([]);
    this.api.getDevices().subscribe({
      next: devices => {
        this.items.set(devices.filter(d => d.kind !== 'speaker').map(device => {
          const kind = streamKind(device);
          return { device, kind, path: kind ? device.paths[kind] : null };
        }));
        this.speakers.set(devices.filter(d => d.kind === 'speaker' && d.speaker?.allowed));
        this.loading.set(false);
      },
      error: err => {
        this.errors.set(apiErrorMessages(err));
        this.loading.set(false);
      },
    });
  }
}
