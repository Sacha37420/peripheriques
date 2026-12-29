import { test, expect } from '@playwright/test';
import { ouvrir, surveiller, unique } from './outils';
import { DOMAINE_ABSENT, proteger } from './garde';

test('un administrateur sans droit ne voit, n\'entend et ne relit rien', async ({ page }) => {
  const garde = await proteger(page);
  const bilan = surveiller(page);
  const vide = page.getByText('Aucun périphérique ne vous est accessible.');

  const demande = page.waitForRequest((r) => r.url().endsWith('/api/devices/'));
  await ouvrir(page);
  const jeton = (await demande).headers()['authorization'];
  await expect(vide).toBeVisible();
  await expect(page.locator('video, audio')).toHaveCount(0);

  await page.locator('nav.nav').getByTitle('Enregistrements', { exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Enregistrements', level: 1 })).toBeVisible();
  await expect(vide).toBeVisible();
  await expect(page.locator('#rec-device')).toHaveCount(0);

  // Il est pourtant administrateur : la page Droits, elle, connaît les périphériques.
  const inventaire = page.waitForResponse((r) => r.url().endsWith('/api/grants/devices/'));
  await page.getByRole('link', { name: 'Ouvrir la page Droits' }).click();
  await expect(page.getByRole('heading', { name: "Droits d'accès", level: 1 })).toBeVisible();
  const webcam = (await (await inventaire).json()).find((d: { kind: string }) => d.kind === 'webcam');
  expect(webcam, 'une webcam connue').toBeDefined();
  bilan.verifier(); // avant l'appel qui suit, dont le refus est attendu

  // Et le serveur refuse la relecture sans passer par l'écran.
  const refus = await page.evaluate(async ({ url, jeton }) => {
    const r = await fetch(url, { headers: { Authorization: jeton } });
    return { code: r.status, corps: await r.json() };
  }, { url: `${process.env.ESSAI_API_URL}api/recordings/?device=${webcam.slug}&date=${new Date().toISOString().slice(0, 10)}`, jeton });
  expect(refus).toEqual({ code: 403, corps: { detail: 'Aucun droit sur ce périphérique.' } });
  expect(garde.ecritures).toEqual([]);
  garde.verifier();
});

test("aucun droit n'est accordé sans capacité choisie ni à un compte non vérifié", async ({ page }) => {
  const garde = await proteger(page);
  // Le compte de service de l'essai n'a aucun rôle : Keycloak ne confirme personne, l'API répond 503 à l'ajout.
  const bilan = surveiller(page, [/\/api\/grants\/$/]);
  const inventaire = page.waitForResponse((r) => r.url().endsWith('/api/grants/devices/'));
  await ouvrir(page, 'droits');
  const webcam = (await (await inventaire).json()).find((d: { kind: string }) => d.kind === 'webcam');
  expect(webcam, 'une webcam connue').toBeDefined();

  const formulaire = page.locator('form[data-test="grant-form"]');
  const email = formulaire.getByLabel('Email du compte');
  const accorder = formulaire.getByRole('button', { name: 'Accorder' });
  const erreurs = formulaire.getByRole('alert');
  const absent = unique('parcours').replace(' ', '-') + DOMAINE_ABSENT;
  await formulaire.locator('#grant-device').selectOption(webcam.slug);

  // Une adresse mal formée ne part même pas.
  await email.fill('pas-une-adresse');
  await accorder.click();
  await expect(page.locator('#grant-email:invalid')).toHaveCount(1);
  expect(garde.ecritures).toEqual([]);

  await email.fill(absent);
  await formulaire.getByLabel('Vidéo', { exact: true }).uncheck();
  await accorder.click();
  await expect(erreurs).toHaveText('Au moins un droit (vidéo ou micro) est requis.');

  await formulaire.getByLabel('Vidéo', { exact: true }).check();
  await accorder.click();
  // Hors essai, Keycloak répondrait que le compte n'existe pas : dans les deux cas, rien n'est accordé.
  await expect(erreurs).toHaveText(/Impossible de vérifier l'email auprès de Keycloak|Aucun compte du lab avec cet email/);
  expect(garde.ecritures).toEqual(['POST api/grants/', 'POST api/grants/']);

  const relus = page.waitForResponse((r) => r.url().endsWith('/api/grants/') && r.request().method() === 'GET');
  await page.reload();
  const accordes: { email: string }[] = await (await relus).json();
  expect(accordes.map((droit) => droit.email)).not.toContain(absent);
  await expect(formulaire.locator(`#grant-device option[value="${webcam.slug}"]`)).toBeAttached(); // liste affichée
  await expect(page.getByText(absent)).toHaveCount(0);
  garde.verifier();
  bilan.verifier();
});
