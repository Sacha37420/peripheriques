import { Component, EventEmitter, Input, OnDestroy, Output, signal } from '@angular/core';

/** Message enregistré, prêt à être imposé en boucle. */
export interface BoucleRecording {
  blob: Blob;
  /** Type réel du Blob, sans paramètre (audio/webm, audio/mp4 sous Safari, audio/ogg). */
  mime: string;
  duree_s: number;
  /** Nombre de lectures voulu ; null = sans fin. */
  repetitions: number | null;
}

type Step = 'closed' | 'ready' | 'recording' | 'recorded';

export const BOUCLE_MAX_S = 120;
/** Bornes d'I6 (contrat haut-parleur v3, §10.4). */
export const BOUCLE_MAX_REPETITIONS = 1000;
/** Ordre de préférence du contrat (§10 ; Firefox/Chrome, Safari, repli). */
const MIME_PREFS = ['audio/webm;codecs=opus', 'audio/mp4', 'audio/ogg;codecs=opus'];

/**
 * « Imposer une écoute en boucle » (contrat haut-parleur v3, §10.8).
 *
 * COPIE adaptée de `<app-boucle-recorder>` de google-agenda (dev2, session Voix) — volontairement
 * copiée et non importée : les deux cadriciels ne partagent aucun code. Différences : boutons
 * aux classes globales de peripheriques, répétitions 1–1000 (bornes d'I6), pas de FormsModule.
 *
 * Enregistre le micro du navigateur (≤ 120 s, arrêt automatique), laisse réécouter, choisir le
 * nombre de répétitions (vide = sans fin), puis émet `submitted`. Aucun appel réseau ici :
 * l'hôte envoie le message et appelle `reset()` une fois la boucle acceptée.
 */
@Component({
  selector: 'app-boucle-recorder',
  standalone: true,
  template: `
    <div class="rec">
      @switch (step()) {
        @case ('closed') {
          <span [attr.title]="disabled && disabledReason ? disabledReason : null">
            <button type="button" class="btn btn-ghost" data-test="loop-open" [disabled]="disabled"
                    (click)="open()">
              Imposer une écoute en boucle
            </button>
          </span>
        }
        @case ('ready') {
          <p class="muted">Enregistrez le message à rejouer en boucle ({{ max / 60 }} min au plus).</p>
          <div class="row">
            <button type="button" class="btn btn-primary" data-test="loop-record" (click)="start()">Enregistrer</button>
            <button type="button" class="btn btn-ghost" (click)="reset()">Annuler</button>
          </div>
        }
        @case ('recording') {
          <p class="live" role="status"><span class="dot" aria-hidden="true"></span>
            Enregistrement… {{ clock(elapsed()) }} / {{ clock(max) }}</p>
          <button type="button" class="btn btn-danger" data-test="loop-record-stop" (click)="stop()">Arrêter l’enregistrement</button>
        }
        @case ('recorded') {
          <audio class="preview" controls [src]="previewUrl()"></audio>
          <label class="rep">
            <span>Répétitions</span>
            <input class="input" type="number" min="1" [attr.max]="maxRepetitions" inputmode="numeric"
                   data-test="loop-repetitions" placeholder="sans fin" [attr.aria-describedby]="hintId"
                   [value]="repetitionsText()" (input)="onRepetitions($event)" />
          </label>
          <p class="muted" [id]="hintId">Laisser vide pour rejouer sans fin, jusqu’à l’arrêt.</p>
          <div class="row">
            <button type="button" class="btn btn-primary" data-test="loop-submit" [disabled]="busy" (click)="submit()">
              {{ busy ? 'Envoi…' : 'Imposer' }}
            </button>
            <button type="button" class="btn btn-ghost" [disabled]="busy" (click)="start()">Recommencer</button>
            <button type="button" class="btn btn-ghost" [disabled]="busy" (click)="reset()">Annuler</button>
          </div>
        }
      }
      @if (localError() || error) {
        <p class="error-msg" role="alert">{{ localError() || error }}</p>
      }
    </div>
  `,
  styles: [`
    .rec { display: flex; flex-direction: column; gap: var(--space-2); align-items: flex-start; }
    .row { display: flex; flex-wrap: wrap; gap: var(--space-2); }
    .live { display: flex; align-items: center; gap: var(--space-2); margin: 0; font-size: var(--text-sm);
      font-variant-numeric: tabular-nums; }
    .dot { width: 10px; height: 10px; border-radius: 50%; background: var(--danger); flex: none; }
    .preview { width: 100%; max-width: 360px; height: 40px; }
    .rep { display: flex; align-items: center; gap: var(--space-2); font-size: var(--text-sm);
      color: var(--text-mute); }
    .input {
      width: 120px; min-height: 44px; padding: var(--space-2) var(--space-3);
      border: 1px solid var(--border); border-radius: var(--radius-sm);
      background: var(--card); color: var(--text); font: inherit; font-size: var(--text-sm);
    }
    .muted { margin: 0; color: var(--text-mute); font-size: var(--text-sm); }
    .error-msg { margin: 0; }
  `],
})
export class BoucleRecorderComponent implements OnDestroy {
  /** Envoi en cours chez l'hôte. */
  @Input() busy = false;
  /** Message d'erreur de l'hôte (refus du serveur…). */
  @Input() error = '';
  /** Bouton d'ouverture désactivé. */
  @Input() disabled = false;
  /** Raison affichée en infobulle quand le bouton est désactivé. */
  @Input() disabledReason: string | null = null;
  @Output() submitted = new EventEmitter<BoucleRecording>();

  private static seq = 0;
  readonly hintId = `boucle-rep-hint-${++BoucleRecorderComponent.seq}`;

  readonly max = BOUCLE_MAX_S;
  readonly maxRepetitions = BOUCLE_MAX_REPETITIONS;
  readonly step = signal<Step>('closed');
  readonly elapsed = signal(0);
  readonly previewUrl = signal('');
  readonly localError = signal('');
  readonly repetitionsText = signal('');

  private recorder?: MediaRecorder;
  private stream?: MediaStream;
  private chunks: Blob[] = [];
  private startedAt = 0;
  private tick?: ReturnType<typeof setInterval>;
  private result?: { blob: Blob; mime: string; duree_s: number };
  /** Incrémenté par `discard()` : une demande de micro dépassée (double clic, annulation,
   *  sortie de page pendant l'autorisation) rend aussitôt le micro qu'elle obtient. */
  private gen = 0;

  get supported(): boolean {
    return typeof MediaRecorder !== 'undefined' && !!navigator.mediaDevices?.getUserMedia;
  }

  open(): void {
    if (this.disabled) return;
    this.localError.set(this.supported ? '' : 'Ce navigateur ne sait pas enregistrer le micro.');
    if (this.supported) this.step.set('ready');
  }

  onRepetitions(ev: Event): void {
    this.repetitionsText.set((ev.target as HTMLInputElement).value);
  }

  async start(): Promise<void> {
    this.discard();
    const gen = this.gen;
    this.localError.set('');
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
        video: false,
      });
      if (gen !== this.gen) {
        stream.getTracks().forEach(t => t.stop());
        return;
      }
      this.stream = stream;
    } catch (e) {
      if (gen !== this.gen) return;
      const name = e instanceof DOMException ? e.name : '';
      this.localError.set(name === 'NotAllowedError' || name === 'SecurityError'
        ? 'Accès au micro refusé : autorisez le micro pour ce site.'
        : 'Aucun micro utilisable sur cet appareil.');
      this.step.set('ready');
      return;
    }
    const mime = MIME_PREFS.find(m => MediaRecorder.isTypeSupported?.(m));
    const rec = new MediaRecorder(this.stream, mime ? { mimeType: mime } : undefined);
    this.recorder = rec;
    this.chunks = [];
    rec.ondataavailable = ev => { if (ev.data.size) this.chunks.push(ev.data); };
    rec.onstop = () => this.finish(rec);
    rec.start(1000);
    this.startedAt = Date.now();
    this.elapsed.set(0);
    this.step.set('recording');
    this.tick = setInterval(() => {
      const s = Math.floor((Date.now() - this.startedAt) / 1000);
      this.elapsed.set(s);
      if (s >= BOUCLE_MAX_S) this.stop();
    }, 250);
  }

  stop(): void {
    clearInterval(this.tick);
    if (this.recorder?.state === 'recording') this.recorder.stop();
  }

  private finish(rec: MediaRecorder): void {
    if (rec !== this.recorder) return;
    this.releaseMic();
    const duree = Math.min(BOUCLE_MAX_S, (Date.now() - this.startedAt) / 1000);
    const type = (rec.mimeType || this.chunks[0]?.type || 'audio/webm').split(';')[0];
    const blob = new Blob(this.chunks, { type });
    this.chunks = [];
    if (duree < 0.5 || !blob.size) {
      this.localError.set('Enregistrement trop court.');
      this.step.set('ready');
      return;
    }
    this.result = { blob, mime: type, duree_s: Math.round(duree * 10) / 10 };
    this.previewUrl.set(URL.createObjectURL(blob));
    this.step.set('recorded');
  }

  submit(): void {
    if (!this.result) return;
    const raw = this.repetitionsText().trim();
    let r: number | null = null;
    if (raw !== '') {
      r = Number(raw);
      if (!/^\d+$/.test(raw) || r < 1 || r > BOUCLE_MAX_REPETITIONS) {
        this.localError.set(`Répétitions : un nombre entier de 1 à ${BOUCLE_MAX_REPETITIONS}, ou vide.`);
        return;
      }
    }
    this.localError.set('');
    this.submitted.emit({ ...this.result, repetitions: r });
  }

  /** Referme l'enregistreur (après envoi accepté, ou annulation). */
  reset(): void {
    this.discard();
    this.repetitionsText.set('');
    this.localError.set('');
    this.step.set('closed');
  }

  private discard(): void {
    this.gen++;
    clearInterval(this.tick);
    if (this.recorder) {
      this.recorder.onstop = null;
      if (this.recorder.state === 'recording') this.recorder.stop();
      this.recorder = undefined;
    }
    this.releaseMic();
    if (this.previewUrl()) URL.revokeObjectURL(this.previewUrl());
    this.previewUrl.set('');
    this.result = undefined;
  }

  private releaseMic(): void {
    this.stream?.getTracks().forEach(t => t.stop());
    this.stream = undefined;
  }

  clock(s: number): string {
    return `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`;
  }

  ngOnDestroy(): void { this.discard(); }
}
