// Save the text and a screenshot of each Kueue dashboard page.
// Usage: node dashboard.mjs PAGES_JSON BASE_URL CHROME PROFILE_DIR
import {readFileSync, writeFileSync} from 'node:fs';
import {spawn} from 'node:child_process';
const [pagesFile, base, chrome, profile] = process.argv.slice(2);
const proc = spawn(chrome, ['--headless=new', '--remote-debugging-port=29222', `--user-data-dir=${profile}`, '--no-first-run', '--window-size=1300,1000', 'about:blank'], {stdio: 'ignore'});
const sleep = ms => new Promise(r => setTimeout(r, ms));
for (let i = 0; i < 40; i++) { try { await fetch('http://localhost:29222/json/version'); break; } catch { await sleep(250); } }
async function shoot(url) {
  const t = await (await fetch('http://localhost:29222/json/new?about:blank', {method: 'PUT'})).json();
  const ws = new WebSocket(t.webSocketDebuggerUrl);
  await new Promise(r => ws.onopen = r);
  let id = 0; const wait = new Map();
  ws.onmessage = m => { const d = JSON.parse(m.data); wait.get(d.id)?.(d.result); };
  const send = (method, params = {}) => new Promise(r => { wait.set(++id, r); ws.send(JSON.stringify({id, method, params})); });
  await send('Page.navigate', {url});
  let text = '', same = 0;
  for (let i = 0; i < 30 && same < 4; i++) {   // stop once the page has settled
    await sleep(400);
    const now = (await send('Runtime.evaluate', {expression: 'document.body.innerText'})).result.value ?? '';
    same = now === text && now.length > 200 ? same + 1 : 0; text = now;
  }
  const png = (await send('Page.captureScreenshot', {format: 'png', captureBeyondViewport: true})).data;
  ws.close(); await fetch(`http://localhost:29222/json/close/${t.id}`);
  return {text, png};
}
const work = JSON.parse(readFileSync(pagesFile)).map(async ({dir, pages}, k) => {
  await sleep(k * 150);
  let out = '';
  for (const p of pages) {
    const {text, png} = await shoot(base + p);
    out += `===== dashboard page ${p}\n${text}\n\n`;
    writeFileSync(`${dir}/dashboard-${p.split('/')[1]}${p.endsWith('-b') ? '-b' : ''}.png`, Buffer.from(png, 'base64'));
  }
  writeFileSync(`${dir}/dashboard.txt`, out);
});
await Promise.all(work);
proc.kill();
