import { Component, EventEmitter, Input, Output, ViewChild, inject, signal } from '@angular/core';
import { ApiService } from '../../core/api.service';
import { SpeakerLoop, apiErrorMessages } from '../../core/models';
import { loopLabel, loopTone } from '../../core/speaker-loop';
import { BoucleRecorderComponent, BoucleRecording } from '../boucle-recorder/boucle-recorder.component';

const BUSY_REASON = 'Une boucle est déjà active sur ce haut-parleur : arrêtez-la d’abord.';

/** Message d'un refus de l'API : `detail` s'il existe (corps {"error", "detail"}), sinon le reste. */
function refusal(err: unknown): string {
  const body = (err as { error?: unknown })?.error;
  if (body && typeof body === 'object' && typeof (body as { detail?: unknown }).detail === 'string') {
    return (body as { detail: string }).detail;
  }
  return apiErrorMessages(err).join(' ');
}

/**
 * Écoute en boucle imposée sur un haut-parleur (contrat haut-parleur v3, §10.8) : état et
 * compteur de la boucle, « Arrêter la boucle », et l'enregistreur pour en imposer une.
 *
 * Imposer est désactivé (pas masqué) si la sortie n'est pas audible (`blockedReason`, côté
 * interface seulement, comme « Parler ») ou si une boucle est déjà active. Arrêter reste
 * toujours possible. Le serveur refuse en plus pendant une coupure (message affiché tel quel).
 */
@Component({
  selector: 'app-speaker-loop',
  standalone: true,
  imports: [BoucleRecorderComponent],
  template: `
    <div class="loop" data-test="speaker-loop">
      @if (loop; as l) {
        <p class="state" [attr.data-tone]="tone(l)" role="status" data-test="loop-state">
          <span class="dot" aria-hidden="true"></span>
          Boucle : {{ label(l) }}
        </p>
        @if (l.state === 'error' && l.error_detail) {
          <p class="error-msg" data-test="loop-error">{{ l.error_detail }}</p>
        }
        @if (l.active) {
          <button type="button" class="btn btn-danger" data-test="loop-stop" [disabled]="stopping()"
                  (click)="stop()">
            {{ stopping() ? 'Arrêt…' : 'Arrêter la boucle' }}
          </button>
        }
      }
      @if (!loop?.active) {
        <app-boucle-recorder [busy]="sending()" [error]="error()" [disabled]="!!reason()"
                             [disabledReason]="reason()" (submitted)="impose($event)" />
        @if (blockedReason) {
          <p class="status" data-test="loop-blocked">{{ blockedReason }}</p>
        }
      } @else if (error()) {
        <p class="error-msg" role="alert">{{ error() }}</p>
      }
    </div>
  `,
  styles: [`
    .loop { display: flex; flex-direction: column; gap: var(--space-2); align-items: flex-start;
            border-top: 1px solid var(--border); padding-top: var(--space-3); }
    .state { display: flex; align-items: center; gap: var(--space-2); margin: 0; font-size: var(--text-sm);
             font-weight: 600; font-variant-numeric: tabular-nums; }
    .dot { width: 10px; height: 10px; border-radius: 50%; flex: none; background: var(--text-mute); }
    .state[data-tone="live"] .dot { background: var(--success); }
    .state[data-tone="pause"] .dot { background: var(--warning); }
    .state[data-tone="error"] .dot { background: var(--danger); }
    .status { margin: 0; color: var(--text-mute); font-size: var(--text-sm); }
    .error-msg { margin: 0; }
  `],
})
export class SpeakerLoopComponent {
  /** Identifiant du haut-parleur. */
  @Input({ required: true }) slug!: string;
  /** Boucle connue (null = aucune). */
  @Input() loop: SpeakerLoop | null = null;
  /** Raison de ne pas imposer (sortie non audible, comme « Parler ») ; null = permis. */
  @Input() blockedReason: string | null = null;
  /** Boucle posée (objet rendu, ou null s'il est inconnu) ou arrêtée (undefined) : à relire. */
  @Output() changed = new EventEmitter<SpeakerLoop | null | undefined>();

  @ViewChild(BoucleRecorderComponent) private recorder?: BoucleRecorderComponent;

  private api = inject(ApiService);

  readonly sending = signal(false);
  readonly stopping = signal(false);
  readonly error = signal('');

  label(l: SpeakerLoop): string { return loopLabel(l); }
  tone(l: SpeakerLoop): string { return loopTone(l); }

  reason(): string | null {
    if (this.loop?.active) return BUSY_REASON;
    return this.blockedReason;
  }

  impose(rec: BoucleRecording): void {
    if (this.reason() || this.sending()) return;
    this.sending.set(true);
    this.error.set('');
    this.api.imposeLoop(this.slug, rec.blob, rec.mime, rec.repetitions).subscribe({
      next: loop => {
        this.sending.set(false);
        this.recorder?.reset();
        this.changed.emit(loop);
      },
      error: err => {
        this.sending.set(false);
        this.error.set(refusal(err));
        // 409 : une boucle tourne déjà (posée ailleurs) — relire pour l'afficher.
        if ((err as { status?: number })?.status === 409) this.changed.emit(undefined);
      },
    });
  }

  stop(): void {
    if (this.stopping()) return;
    this.stopping.set(true);
    this.error.set('');
    this.api.stopLoop(this.slug).subscribe({
      next: () => {
        this.stopping.set(false);
        this.changed.emit(undefined);
      },
      error: err => {
        this.stopping.set(false);
        this.error.set(refusal(err));
      },
    });
  }
}
