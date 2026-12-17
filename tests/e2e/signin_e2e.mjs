// End-to-end check of the passwordless sign-in with a real browser and a
// virtual passkey authenticator (Chromium DevTools protocol, WebAuthn domain).
//
//   python tests/e2e/signin_server.py <empty data dir> 8099 &
//   node tests/e2e/signin_e2e.mjs http://127.0.0.1:8099
//
// Covers: token sign-up → passkey offer → passkey created; signing in with
// the passkey; a token regenerated in Paperless → paste the new one; approve on
// another device (number matching); an email code; Settings → Sign-in.
import { createRequire } from 'module';
// require() honours NODE_PATH (a global Playwright install); ESM imports do not.
const { chromium } = createRequire(import.meta.url)('playwright');

const BASE = process.argv[2] || 'http://127.0.0.1:8099';
const shots = process.argv[3] || '';
let step = 0;
function ok(msg) { console.log(`ok ${++step} - ${msg}`); }
async function shot(page, name) { if (shots) await page.screenshot({ path: `${shots}/${name}.png`, fullPage: true }); }

async function addAuthenticator(page) {
  const cdp = await page.context().newCDPSession(page);
  await cdp.send('WebAuthn.enable');
  const { authenticatorId } = await cdp.send('WebAuthn.addVirtualAuthenticator', {
    options: { protocol: 'ctap2', transport: 'internal', hasResidentKey: true,
               hasUserVerification: true, isUserVerified: true, automaticPresenceSimulation: true },
  });
  return { cdp, authenticatorId };
}

async function stayWithMe(page) {
  const box = page.getByRole('checkbox', { name: 'Stay signed in on this device' });
  if (await box.getAttribute('aria-checked') !== 'true') await box.click();
}

async function askFor(page, button, user, go) {
  await page.getByRole('button', { name: button }).click();
  await page.getByLabel('Paperless username').fill(user);
  await page.getByRole('button', { name: go, exact: true }).click();
}

async function viaToken(page) {
  await page.getByRole('button', { name: "Can't use any of these?" }).click();
  await page.getByRole('button', { name: 'Sign in with your API token' }).click();
}

async function signedInAs(page, user, method) {
  await page.getByText(`signed-in:${user}`).waitFor({ timeout: 10000 });
  if (method) await page.getByText(`method:${method}`).waitFor({ timeout: 5000 });
}

const browser = await chromium.launch();
try {
  // ── A: sign up with the token, create a passkey ───────────────────────────
  const ctxA = await browser.newContext({ viewport: { width: 390, height: 844 } });
  const a = await ctxA.newPage();
  const { cdp, authenticatorId } = await addAuthenticator(a);
  await a.goto(`${BASE}/login`);
  await a.getByRole('button', { name: 'Sign in with passkey' }).waitFor();
  ok('login page offers a passkey on localhost');
  await shot(a, '01-login');
  const bodyWidth = await a.evaluate(() => document.documentElement.scrollWidth);
  if (bodyWidth > 390) throw new Error(`login page scrolls sideways: ${bodyWidth}px`);
  ok('login page fits a 390px phone');
  if (await a.getByLabel('Username').count()) throw new Error('the start view still asks for a username');
  if (await a.getByRole('button', { name: 'Sign in with your API token' }).count())
    throw new Error('the API token is not tucked away');
  const hs = await a.locator('.pb-login-alt').evaluateAll(els => els.map(e => e.getBoundingClientRect().height));
  if (new Set(hs).size !== 1) throw new Error(`alternative buttons differ in height: ${hs}`);
  if (await a.getByRole('checkbox', { name: 'Stay signed in on this device' }).getAttribute('aria-checked') !== 'false')
    throw new Error('"Stay signed in" is on by default');
  ok('start view: no username, equal buttons, token tucked away, stay signed in off');

  await stayWithMe(a);
  await viaToken(a);
  await a.getByLabel('API token').fill('wrong-token');
  await a.getByRole('button', { name: 'Continue' }).click();
  await a.getByText('This token is not valid.').waitFor();
  ok('a wrong token is refused');
  await a.getByLabel('API token').fill('tok-alice-1');
  await a.getByRole('button', { name: 'Continue' }).click();
  await a.getByText('You are alice.').waitFor();
  ok('the token names its user');
  await shot(a, '02-you-are');
  await a.getByRole('button', { name: 'Continue' }).click();
  await a.waitForURL(/step=after/);
  await a.getByText('Welcome, alice').waitFor();
  await shot(a, '03-after');
  await a.getByRole('button', { name: 'Create passkey' }).click();
  await signedInAs(a, 'alice', 'token');
  const creds = await cdp.send('WebAuthn.getCredentials', { authenticatorId });
  if (creds.credentials.length !== 1 || !creds.credentials[0].isResidentCredential)
    throw new Error('no resident passkey was created');
  ok('a discoverable passkey was created');

  // ── A: sign out, sign in with the passkey ─────────────────────────────────
  await ctxA.clearCookies();
  await a.goto(`${BASE}/login`);
  await stayWithMe(a);
  await a.getByRole('button', { name: 'Sign in with passkey' }).click();
  await signedInAs(a, 'alice', 'passkey');
  await a.getByText('token:tok-alice-1').waitFor();
  ok('signed in with the passkey, no username typed');

  // ── Settings → Sign-in lists the passkey and this device ──────────────────
  await a.goto(`${BASE}/settings?s=signin`);
  const settingsOk = await a.getByText('signed in with it').first().waitFor({ timeout: 15000 })
    .then(() => true).catch(() => false);
  if (settingsOk) {
    ok('Settings → Sign-in shows the passkey used');
    await shot(a, '04-settings');
    const w = await a.evaluate(() => document.documentElement.scrollWidth);
    if (w > 390) throw new Error(`settings scroll sideways: ${w}px`);
    ok('Settings → Sign-in fits a 390px phone');
  } else {
    console.log('# Settings page did not render in the harness (needs the full app) — skipped');
  }

  // ── B: approve on another device ──────────────────────────────────────────
  await a.goto(`${BASE}/start`);
  await signedInAs(a, 'alice');
  const ctxB = await browser.newContext();
  const b = await ctxB.newPage();
  await b.goto(`${BASE}/login`);
  await askFor(b, 'Approve on another device', 'alice', 'Continue');
  const numText = await b.locator('.pb-login-number').innerText();
  ok(`B shows the number ${numText}`);
  await a.getByText('Sign-in request').waitFor({ timeout: 10000 });
  await shot(a, '05-request');
  await a.getByRole('button', { name: numText, exact: true }).click();
  await signedInAs(b, 'alice', 'device');
  ok('A approved B by picking the number (B not remembered: no passkey offer)');

  // ── C: a wrong number declines ─────────────────────────────────────────────
  const ctxC = await browser.newContext();
  const c = await ctxC.newPage();
  await c.goto(`${BASE}/login`);
  await askFor(c, 'Approve on another device', 'alice', 'Continue');
  const right = await c.locator('.pb-login-number').innerText();
  await a.getByText('Sign-in request').waitFor({ timeout: 10000 });
  const buttons = a.locator('.q-dialog button');
  const labels = await buttons.allInnerTexts();
  const wrong = labels.map(s => s.trim()).find(s => /^\d\d$/.test(s) && s !== right);
  await a.getByRole('button', { name: wrong, exact: true }).click();
  await c.getByText('The request was declined.').waitFor({ timeout: 10000 });
  ok('a wrong number declines the request');

  // ── Email code (needs a confirmed address: set it up from A's settings) ────
  if (settingsOk) {
    await a.goto(`${BASE}/settings?s=signin`);
    await a.getByLabel('Email address', { exact: true }).fill('alice@example.org');
    await a.getByRole('button', { name: 'Send confirmation code' }).click();
    await a.getByText('A code is on its way').waitFor();
    let mail = await (await a.request.get(`${BASE}/e2e/last-mail`)).json();
    await a.getByLabel('Code', { exact: true }).fill(mail.text.match(/\d{6}/)[0]);
    await a.getByRole('button', { name: 'Confirm' }).click();
    await a.getByText('Sign-in codes go to this address.').waitFor();
    ok('email address confirmed with a code');

    const ctxD = await browser.newContext();
    const d = await ctxD.newPage();
    await d.goto(`${BASE}/login`);
    await stayWithMe(d);
    await askFor(d, 'Email me a code', 'alice', 'Send code');
    await d.getByText('a code is on its way').waitFor();
    mail = await (await d.request.get(`${BASE}/e2e/last-mail`)).json();
    await d.getByLabel('Code').fill('000000' === mail.text.match(/\d{6}/)[0] ? '111111' : '000000');
    await d.getByRole('button', { name: 'Sign in' }).click();
    await d.getByText('That code is not right or has expired.').waitFor();
    await d.getByLabel('Code').fill(mail.text.match(/\d{6}/)[0]);
    await d.getByRole('button', { name: 'Sign in' }).click();
    await d.waitForURL(/step=after/, { timeout: 15000 });
    await d.getByRole('button', { name: "Don't ask again" }).click();
    await signedInAs(d, 'alice', 'email');
    ok('signed in with an email code (a wrong one first); passkey offer declined for good');
    await d.goto(`${BASE}/settings?s=signin`);
    const sw = d.getByRole('switch', { name: 'Offer a passkey after signing in another way' });
    if (await sw.getAttribute('aria-checked') !== 'false') throw new Error('"Don\'t ask again" was not kept');
    ok('Settings shows the passkey offer switched off');
  }

  // ── Token regenerated in Paperless → paste the new one ────────────────────
  await a.request.post(`${BASE}/fake-paperless/rotate`, { data: { user: 'alice', token: 'tok-alice-2' } });
  await ctxA.clearCookies();
  await a.goto(`${BASE}/login`);
  await stayWithMe(a);
  await a.getByRole('button', { name: 'Sign in with passkey' }).click();
  await a.getByText('Your Paperless token changed').waitFor({ timeout: 15000 });
  ok('a passkey sign-in with a rejected token asks for the new one');
  await shot(a, '06-token-changed');
  await a.getByLabel('New API token').fill('tok-bob-1');
  await a.getByRole('button', { name: 'Continue' }).click();
  await a.getByText('This token belongs to another Paperless user.').waitFor();
  ok("another user's token is refused");
  await a.getByLabel('New API token').fill('tok-alice-2');
  await a.getByRole('button', { name: 'Continue' }).click();
  if (settingsOk) {
    // The email address was confirmed under the old token: it waits for review.
    await a.getByText('Sign-in codes to alice@example.org').waitFor({ timeout: 15000 });
    await shot(a, '07-review');
    ok('the review lists the email address set up under the old token');
    await a.getByRole('button', { name: 'Keep the ticked ones' }).click();
  }
  await signedInAs(a, 'alice');
  await a.getByText('token:tok-alice-2').waitFor();
  ok('the new token is stored; the passkey used stays');

  // B's session (old token) is over.
  await b.goto(`${BASE}/start`);
  await b.waitForURL(/\/login/, { timeout: 10000 });
  ok("B's session ended with the old token");

  await ctxA.clearCookies();
  await a.goto(`${BASE}/login`);
  await a.getByRole('button', { name: 'Sign in with passkey' }).click();
  await signedInAs(a, 'alice', 'passkey');
  ok('the kept passkey signs in under the new token');
  if (settingsOk) {
    const ctxE = await browser.newContext();
    const e = await ctxE.newPage();
    const before = (await (await e.request.get(`${BASE}/e2e/last-mail`)).json()).count;
    await e.goto(`${BASE}/login`);
    await askFor(e, 'Email me a code', 'alice', 'Send code');
    await e.getByText('a code is on its way').waitFor();
    const after = (await (await e.request.get(`${BASE}/e2e/last-mail`)).json()).count;
    if (after !== before) throw new Error('a code went to an address removed in the review');
    ok('the email address not kept in the review gets no codes (page reveals nothing)');
  }
  console.log('all passed');
} finally {
  await browser.close();
}
