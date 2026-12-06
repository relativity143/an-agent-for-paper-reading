// 本地固定数据浏览器回归：不启动服务、不联网、不调用真实模型。
// PLAYWRIGHT_MODULE=/path/to/playwright-core node web/dev/test_reading_context.mjs
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_MODULE || 'playwright');
const root = fileURLToPath(new URL('../', import.meta.url)), paper = '2610.27436v1';
const content = JSON.parse(await readFile(path.join(root, `mock/paper-${paper}.json`), 'utf8'));
const samples = JSON.parse(await readFile(path.join(root, `mock/explanations-${paper}.json`), 'utf8')).explanations;
const names = ['线性代数', '量子态', '简并'];
const sourceId = content.blocks.find(b => /^S\d+\.p\d+$/.test(b.id)).id;
const prerequisites = { paper, ready: true, items: names.map(name => ({ name, description: `${name}的简单解释`, why: `本文用${name}理解模型`, where: { ids: [`${sourceId}.s1`], page: null, quote: null } })) };
const initial = { version: 3, concepts: [
  { name: names[0], status: 'known', note: '原来的备注', explained_in: 'old-explanation', where: 'S1.p1', updated: '2026-01-01' },
  { name: names[1], status: 'explained', note: '上次模型讲过', explained_in: 'old-explanation' },
  { name: names[2], status: 'known', note: '本次基础自评：已经会一些' },
  { name: '以前的其他概念', status: 'known', note: '需单独核对', explained_in: 'older', where: 'S1.p2', updated: '2026-01-01' },
] };
let record = structuredClone(initial), cached = false, prereqMode = 'normal', explanationMode = 'normal';
let saveMode = 'normal', cancelFails = false, receiptFails = false, pending = null, history = [{ ...samples[0], id: 'history-overview' }];
const requests = [], saves = [], preparations = [], writes = [], tasks = new Map(), browserErrors = [];
const gatewayTimeout = '模型后端未完成本轮：模型网关等待上游服务响应超时（HTTP 504），请稍后重试。';
let taskNumber = 0;
const browser = await chromium.launch({ executablePath: process.env.CHROME_EXECUTABLE || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: true, args: ['--paperread-reading-context-test'] });
console.log(`临时测试浏览器已启动（测试 PID ${process.pid}）。`);
try {
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  await context.addInitScript(() => {
    window.modelUpdates = [];
    new MutationObserver(() => {
      const label = document.querySelector('.task-activity')?.textContent;
      if (label && label !== window.modelUpdates.at(-1)) window.modelUpdates.push(label);
    }).observe(document, { childList: true, subtree: true, characterData: true });
  });
  const page = await context.newPage();
  page.on('pageerror', error => browserErrors.push(error.message));
  await context.route('**/*', async route => {
    const request = route.request(), url = new URL(request.url()), pathname = decodeURIComponent(url.pathname);
    if (url.origin !== 'https://reading.test') return route.abort();
    const json = (data, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(data) });
    if (!pathname.startsWith('/api/')) {
      const filename = path.resolve(root, pathname === '/' ? 'index.html' : pathname.slice(1));
      if (!filename.startsWith(root)) return route.abort();
      try {
        const types = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.json': 'application/json', '.woff2': 'font/woff2' };
        return route.fulfill({ status: 200, contentType: types[path.extname(filename)] || 'application/octet-stream', body: await readFile(filename) });
      } catch { return route.fulfill({ status: 404, body: 'not found' }); }
    }
    if (pathname === '/api/health') return json({ backend: 'codex', features: ['stages'] });
    if (pathname === '/api/settings') return json({ backend: 'codex', backends: [{ name: 'codex', available: true, model: 'test-model' }], timeout_seconds: 120 });
    if (pathname === '/api/papers') return json({ papers: [{ paper, title: content.title, authors: content.authors }] });
    if (pathname.endsWith('/content')) return json(content);
    if (pathname.endsWith('/explanations')) return json(history);
    if (pathname.endsWith('/map')) return json({ version: 0, nodes: [], notes: [] });
    if (pathname.endsWith('/record')) {
      if (pathname.split('/')[3] !== paper) {
        assert.equal(request.method(), 'GET', 'opening a different paper must not write a self-assessment');
        return json({ version: 0, concepts: [] });
      }
      if (request.method() === 'GET') return json(record);
      const body = request.postDataJSON(); saves.push(body);
      if (saveMode === 'fail') { saveMode = 'normal'; return json({ error: '记录保存暂时失败' }, 503); }
      if (saveMode === 'conflict') { saveMode = 'normal'; record.version += 1; record.concepts.push({ name: '别处新加的概念', status: 'unsure', note: null, where: null, explained_in: null }); return json({ error: '记录已改变' }, 409); }
      assert.equal(body.version, record.version);
      record = { version: record.version + 1, concepts: body.concepts.map(c => ({ ...record.concepts.find(old => old.name === c.name), ...c })) };
      return json(record);
    }
    if (pathname.endsWith('/prerequisites')) {
      if (request.method() === 'GET') return prereqMode === 'missing' ? json({ error: 'not supported' }, 404) : json(cached ? { ...prerequisites, paper: pathname.split('/')[3] } : { paper, ready: false, items: [] });
      const body = request.postDataJSON(); preparations.push(body); assert.deepEqual(body, {});
      if (prereqMode === 'conflict') return json({ error: '已有任务正在运行' }, 409);
      const task = `prepare-${++taskNumber}`;
      let release;
      const held = ['hold', 'cleanup-cancel'].includes(prereqMode) ? new Promise(resolve => { release = resolve; }) : null;
      tasks.set(task, { kind: 'prepare', mode: prereqMode, result: prerequisites, held, release });
      return json({ task });
    }
    if (pathname.endsWith('/displayed')) {
      writes.push(request.postDataJSON());
      if (receiptFails) { receiptFails = false; return json({ error: 'receipt unavailable' }, 503); }
      return json({ displayed: true });
    }
    if (pathname.endsWith('/explain')) {
      const body = request.postDataJSON(); requests.push(body);
      assert.ok(body.reading_context.trim()); assert.ok(Array.from(body.reading_context).length <= 2000);
      assert.match(body.reading_session, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i);
      assert.equal(body.record_version, record.version);
      const task = `explain-${++taskNumber}`, result = { ...structuredClone(samples[1]), id: `explanation-${requests.length}` };
      if (body.mode === 'ask') result.asked = { question: body.question };
      if (explanationMode === 'ended') result.progress.next = null;
      let release;
      const held = explanationMode === 'hold' ? new Promise(resolve => { release = resolve; }) : null;
      tasks.set(task, { kind: 'explain', mode: explanationMode, result, held, release });
      if (!held && !['timeout', 'gateway-timeout'].includes(explanationMode)) history.push(result);
      return json({ task });
    }
    if (pathname.endsWith('/cancel')) {
      writes.push(request.postDataJSON());
      if (cancelFails) { cancelFails = false; return json({ error: '暂时无法停止，请重试' }, 503); }
      const task = tasks.get(pathname.split('/')[3]);
      if (task.mode === 'cleanup-cancel' && !task.cancelFailed) {
        task.cancelFailed = true; task.release();
        await new Promise(resolve => setTimeout(resolve, 100));
        return json({ error: '模型进程尚未完全停止，请再次停止。' }, 503);
      }
      if (task.kind === 'explain') pending = { question: requests.at(-1).question };
      task.release?.(); return json({ cancelled: true });
    }
    if (pathname.endsWith('/events')) {
      const task = tasks.get(pathname.split('/')[3]);
      const stream = body => route.fulfill({ status: 200, contentType: 'text/event-stream', body });
      const backend = (task.kind === 'prepare' || task.mode === 'gateway-timeout') ? 'claude' : 'codex';
      const activity = phase => `event: model_status\ndata: ${JSON.stringify({ backend, phase, ignored: '内容不得显示' })}\n\n`;
      if (task.mode === 'disconnect') {
        task.connections = (task.connections || 0) + 1;
        return stream('retry: 100\n\n');
      }
      if (task.mode === 'hold') {
        // Playwright 在浏览器网络层添加 Last-Event-ID 前拦截请求，按连接次数提供后续事件。
        task.connections = (task.connections || 0) + 1;
        if (task.connections === 1) return stream('retry: 100\nid: 1\n' + activity('processing') + activity('thinking') + activity('unknown') + 'event: model_status\ndata: malformed\n\n');
        if (task.connections === 2) return stream('id: 2\nevent: status\ndata: 正在修正一次。\n\n' + activity('generating'));
        assert.equal(task.connections, 3, '重连使用同一个任务');
      }
      if (task.mode === 'timeout') return stream(activity('waiting') + activity('processing') +
        'event: error\ndata: 模型后端未完成本轮：模型生成超时，请重试、选择更快的模型，或在本机配置中增加 timeout_seconds。\n\n');
      if (task.mode === 'gateway-timeout') return stream(activity('thinking') + `event: error\ndata: ${gatewayTimeout}\n\n`);
      if (task.mode === 'fail') return stream(activity('thinking') + 'event: error\ndata: 基础分析失败\n\n');
      if (task.held) await task.held;
      if (task.kind === 'prepare' && task.mode === 'normal') cached = true;
      const body = task.mode.startsWith('cleanup') ? 'event: error\ndata: 模型进程或连接尚未完全退出，请再次停止。\n\n'
        : task.mode === 'hold' ? 'event: error\ndata: 分析已停止或失败\n\n' : `event: status\ndata: 整理本文基础…\n\nevent: result\ndata: ${JSON.stringify(task.result)}\n\n`;
      return route.fulfill({ status: 200, contentType: 'text/event-stream', body });
    }
    if (/^\/api\/papers\/[^/]+$/.test(pathname)) return json({ paper: pathname.split('/')[3], title: content.title, authors: content.authors, pending });
    return json({ error: `Unexpected request: ${request.method()} ${pathname}` }, 500);
  });
  const assertReplayed = async backend => {
    try {
      await page.waitForFunction(label => window.modelUpdates.includes(label), `${backend} 正在生成回复`, { timeout: 8000 });
    } catch (error) {
      const updates = await page.evaluate(() => window.modelUpdates.slice(-12));
      const connections = [...tasks.values()].at(-1).connections;
      throw new Error(`SSE updates=${JSON.stringify(updates)} connections=${connections}`, { cause: error });
    }
    const phases = await page.evaluate(() => window.modelUpdates);
    assert.ok(phases.includes(`${backend} 已开始处理，等待输出`));
    assert.ok(phases.includes(`${backend} 正在思考`));
    assert.ok(phases.includes('连接中断，正在重连'));
    assert.ok(phases.includes(`已重新连接 · 上次状态：${backend} 正在思考`));
    assert.ok(!phases.some(label => /unknown|malformed|内容不得显示/.test(label)));
  };
  const prepare = page.locator('[data-context-prepare]'), confirm = page.locator('[data-context-confirm]');
  const input = page.locator('[data-context-input]'), next = page.locator('#continue-btn'), ask = page.locator('#ask-btn');
  const waitIdle = () => page.waitForFunction(() => !document.querySelector('[data-context-confirm]').disabled);
  const choose = async (index, value) => page.locator(`input[name="prerequisite-${index}"][value="${value}"]`).check();
  const edit = page.locator('[data-context-edit]');
  const selectedChoices = () => page.locator('.prerequisite-item').evaluateAll(items =>
    items.map(item => item.querySelector('input:checked')?.value ?? null));
  const save = async () => { await confirm.click(); await waitIdle(); };
  const confirmOld = async () => { await page.getByRole('button', { name: '按这份记录继续', exact: true }).click(); await page.locator('#record-confirm').waitFor({ state: 'hidden' }); };
  const waitExplanation = async count => { await page.locator(`.card[data-id="explanation-${count}"]`).waitFor(); await waitIdle(); };

  await page.goto(`https://reading.test/?paper=${paper}`); await waitIdle();
  assert.equal(await prepare.isVisible(), true); assert.equal(await input.isVisible(), false);
  assert.equal(preparations.length, 0); assert.equal(saves.length, 0); assert.equal(requests.length, 0);
  assert.equal(await next.isDisabled(), true); assert.equal(await page.locator('#record-confirm').isVisible(), false);
  assert.equal(await page.locator('.card[data-id]').count(), 1, 'history readable before preparation');
  await page.locator('#question').fill('保留这个问题'); await page.locator('#question').press('Control+Enter'); await next.dispatchEvent('click');
  assert.equal(requests.length, 0, 'keyboard and synthetic clicks cannot bypass gate');
  for (const [button, dialog] of [['#mode-chip', '#settings-dialog'], ['#library-btn', '#library-dialog'], ['#map-btn', '#map-dialog']]) {
    await page.locator(button).click(); assert.equal(await page.locator(dialog).isVisible(), true); await page.locator(`${dialog} [data-close]`).click();
  }
  await prepare.click(); await page.locator('.prerequisite-item').first().waitFor(); await waitIdle();
  assert.equal(await page.locator('.prerequisite-item').count(), 3); assert.equal(await page.locator('.prerequisite-item input:checked').count(), 0);
  assert.equal(saves.length, 0); assert.equal(record.version, 3); assert.equal(requests.length, 0);
  assert.deepEqual(record, initial, 'preparation never changes knowledge records');
  await page.locator('.prerequisite-item .loc').first().click();
  assert.equal(await page.locator(`#paper [data-id="${sourceId}"].hl`).count(), 1, 'sentence source locates its parent paragraph');
  await save(); assert.match(await page.locator('[data-context-error]').textContent(), /每项/);
  await choose(0, 'known'); await choose(1, 'basics'); await choose(2, 'unsure');
  await input.evaluate(element => { element.value = '字'.repeat(2000); }); await save();
  assert.equal(saves.length, 0, 'oversized combined background is rejected');
  await input.fill('理解主要结论'); await save();
  assert.deepEqual(record.concepts.filter(c => names.includes(c.name)).map(c => c.status), ['known', 'unsure', 'unsure']);
  assert.equal(record.concepts[0].explained_in, 'old-explanation'); assert.match(record.concepts[0].note, /原来的备注/);
  assert.match(record.concepts.find(c => c.name === names[1]).note, /需要补/); assert.match(record.concepts.find(c => c.name === names[2]).note, /不确定/);
  assert.match(record.concepts.find(c => c.name === names[2]).note, /本次基础自评：已经会一些/, 'lookalike prose survives an explicit assessment');
  assert.equal(await next.isDisabled(), true, 'unlisted old records require explicit confirmation');
  assert.equal(await page.locator('#record-confirm .record-item').count(), 1, 'gate includes only unlisted old concepts');
  await page.locator('#record-confirm .record-item .record-status').selectOption('unsure'); await confirmOld();
  assert.equal(record.concepts.find(c => c.name === '以前的其他概念').status, 'unsure');
  assert.equal(record.concepts.find(c => c.name === names[0]).status, 'known', 'editing old records preserves new choices');
  assert.equal(requests.length, 0); assert.equal(await next.isEnabled(), true);
  await next.click(); await waitExplanation(1); await ask.click(); await waitExplanation(2);
  assert.equal(requests[0].reading_session, requests[1].reading_session);
  assert.match(requests[0].reading_context, /线性代数：已经会/); assert.match(requests[0].reading_context, /量子态：需要补/);
  assert.equal(requests[1].question, '保留这个问题');
  await page.locator('[data-context-edit]').click(); await input.fill('尚未保存的改动'); await page.locator('[data-context-cancel]').click();
  await page.locator('[data-context-edit]').click(); assert.equal(await input.inputValue(), '理解主要结论');
  await input.fill('先理解必要推导'); await save(); receiptFails = true;
  await next.click(); await page.locator('.receipt-warning').waitFor(); await waitIdle();
  assert.notEqual(requests[2].reading_session, requests[1].reading_session); assert.equal(await next.isDisabled(), true);
  await page.locator('.receipt-warning button').click(); await page.waitForFunction(() => !document.querySelector('#continue-btn').disabled);
  explanationMode = 'hold'; await page.locator('#question').fill('停止后仍要保留'); await ask.click();
  await page.locator('.pending-stop').waitFor(); assert.equal(await page.locator('[data-context-edit]').isDisabled(), true);
  await assertReplayed('Codex');
  await page.locator('.composer-status .task-elapsed', { hasText: /已等 \d+ 秒/ }).waitFor();
  assert.match(await page.locator('.card-pending .task-elapsed').textContent(), /已等 \d+ 秒/);
  await page.locator('.pending-stop').click(); await page.locator('.card-stopped').waitFor(); await waitIdle();
  assert.equal(await page.locator('.task-activity').count(), 0);
  assert.equal(await page.locator('#status').textContent(), '');
  assert.doesNotMatch(await page.locator('.card-stopped').textContent(), /最后模型状态/);
  assert.ok(await page.locator('[data-pending]').count() > 0);

  const savesBeforeReload = saves.length;
  await page.reload(); await edit.waitFor(); await waitIdle();
  assert.equal(preparations.length, 1, 'cached list does not regenerate');
  assert.equal(saves.length, savesBeforeReload, 'restoring a complete assessment does not write a record');
  assert.equal(await input.isVisible(), false);
  assert.equal(await next.isDisabled(), true);
  assert.deepEqual(await page.locator('#record-confirm .record-name').allTextContents(), ['以前的其他概念']);
  await edit.click();
  assert.deepEqual(await selectedChoices(), ['known', 'basics', 'unsure']);
  assert.equal(await input.inputValue(), '');
  await page.locator('[data-context-cancel]').click();
  await page.setViewportSize({ width: 390, height: 844 });
  const geometry = await page.evaluate(() => ({ cards: document.querySelector('#cards').clientHeight, bottom: document.querySelector('#composer').getBoundingClientRect().bottom, height: innerHeight, width: document.documentElement.scrollWidth }));
  assert.ok(geometry.cards > 40 && geometry.bottom <= geometry.height + 1 && geometry.width <= 390, JSON.stringify(geometry));
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.getByRole('button', { name: '清空其余旧记录', exact: true }).click(); await page.waitForFunction(() => !document.querySelector('#continue-btn').disabled);
  assert.deepEqual(record.concepts.map(c => c.name).sort(), [...names].sort(), 'clearing old records preserves restored prerequisites');
  explanationMode = 'normal'; await page.locator('#question').fill('重开后继续问'); await ask.click(); await waitExplanation(5);
  assert.notEqual(requests[4].reading_session, requests[3].reading_session, 'reload starts a fresh reading session');
  assert.doesNotMatch(requests[4].reading_context, /理解主要结论|先理解必要推导/);
  for (const text of ['线性代数：已经会', '量子态：需要补', '简并：不确定']) assert.ok(requests[4].reading_context.includes(text));

  await edit.click(); await page.locator('[data-context-zero]').click(); await input.fill('只用于这一轮的目标');
  assert.equal(await next.isDisabled(), true); await save();
  assert.ok(record.concepts.every(c => c.status === 'unsure' && /需要补/.test(c.note)));
  explanationMode = 'ended'; await next.click(); await waitExplanation(6);
  assert.match(requests[5].reading_context, /只用于这一轮的目标/);
  assert.equal(await next.isDisabled(), true); await page.locator('#question').fill('主线后继续问'); assert.equal(await ask.isEnabled(), true);
  const savesBeforeReturn = saves.length;
  await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true })));
  await edit.waitFor(); await waitIdle();
  assert.equal(await input.isVisible(), false);
  assert.equal(await page.locator('#record-confirm').isVisible(), false);
  await page.locator('#question').fill('从后退缓存返回'); await ask.click(); await waitExplanation(7);
  assert.notEqual(requests[6].reading_session, requests[5].reading_session);
  assert.doesNotMatch(requests[6].reading_context, /只用于这一轮的目标/);
  assert.equal(saves.length, savesBeforeReturn, 'BFCache restore leaves the record untouched');
  await edit.click(); assert.deepEqual(await selectedChoices(), ['basics', 'basics', 'basics']);
  assert.equal(await input.inputValue(), '');
  await choose(0, 'known'); saveMode = 'fail'; await save();
  assert.match(await page.locator('[data-context-error]').textContent(), /保存暂时失败/); assert.equal(await ask.isDisabled(), true);
  saveMode = 'conflict'; const beforeConflict = saves.length; await save();
  assert.equal(saves.length, beforeConflict + 1, '409 never silently retries or overwrites');
  assert.match(await page.locator('[data-context-error]').textContent(), /本次选择没有保存/); assert.equal(await ask.isDisabled(), true);
  await confirmOld(); await save();
  assert.ok(record.concepts.some(c => c.name === '别处新加的概念'), 'retry preserves concurrent unlisted additions');
  const storage = await page.evaluate(() => ({ local: { ...localStorage }, session: { ...sessionStorage } }));
  assert.deepEqual(storage.session, {});
  assert.ok(Object.keys(storage.local).every(key => ['paperread-view', 'paperread-split'].includes(key)), 'only existing layout preferences may persist, never prerequisite choices');
  assert.ok(writes.every(body => !Object.hasOwn(body, 'reading_context') && !Object.hasOwn(body, 'reading_session')));

  for (const [mode, lastActivity] of [
    ['timeout', 'Codex 已开始处理，等待输出'], ['gateway-timeout', 'Claude Code 正在思考'],
  ]) {
    explanationMode = mode;
    await page.locator('#stage-btn').click(); await page.getByRole('menuitem', { name: /回顾与术语表/ }).click();
    const card = page.locator('.card-error');
    await card.waitFor(); await waitIdle();
    const message = await card.locator('p').first().textContent();
    if (mode === 'timeout') assert.match(message, /模型在限定的时间内没有答完/);
    else assert.equal(message, gatewayTimeout);
    assert.equal(await card.getByRole('button', { name: '打开设置' }).count(), mode === 'timeout' ? 1 : 0);
    assert.ok((await card.locator('.status').textContent()).includes(`最后模型状态：${lastActivity} · 用时`));
    assert.equal(await page.locator('.task-activity').count(), 0);
    assert.equal(await page.locator('#status').textContent(), '');
  }

  cached = false; prereqMode = 'fail'; await page.goto(`https://reading.test/?paper=${paper}`); await waitIdle();
  await prepare.click(); await waitIdle(); assert.equal(await input.isVisible(), false); assert.equal(await next.isDisabled(), true);
  assert.match(await page.locator('[data-context-error]').textContent(), /最后模型状态：Claude Code 正在思考 · 用时/);
  assert.equal(await page.locator('.task-activity').count(), 0);
  prereqMode = 'conflict'; await prepare.click(); await waitIdle(); assert.match(await page.locator('[data-context-error]').textContent(), /已有任务/);
  prereqMode = 'hold'; const savedBeforeStop = saves.length; await prepare.click(); await page.locator('[data-context-stop]').waitFor();
  await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true })));
  assert.equal(await page.locator('[data-context-stop]').isVisible(), true, 'bfcache keeps in-flight analysis cancellation');
  assert.equal(await prepare.isDisabled(), true);
  await assertReplayed('Claude Code');
  await page.locator('[data-context-stop]').click(); await waitIdle();
  assert.equal(await page.locator('.task-activity').count(), 0);
  assert.doesNotMatch(await page.locator('[data-context-error]').textContent(), /最后模型状态/);
  assert.match(await page.locator('[data-context-error]').textContent(), /停止/);
  assert.equal(saves.length, savedBeforeStop); assert.equal(await input.isVisible(), false);
  prereqMode = 'disconnect'; await prepare.click();
  await page.waitForFunction(() => document.querySelector('[data-context-error]').textContent.includes('分析可能仍在运行'));
  assert.equal([...tasks.values()].at(-1).connections, 5, 'empty reconnects stop after four retries');
  const beforeReconnect = preparations.length;
  assert.equal(await prepare.isDisabled(), true); await prepare.dispatchEvent('click');
  assert.equal(preparations.length, beforeReconnect, 'disconnected analysis cannot spawn duplicate request');
  cancelFails = true; await page.locator('[data-context-stop]').click();
  await page.waitForFunction(() => document.querySelector('[data-context-error]').textContent.includes('暂时无法停止'));
  assert.equal(await page.locator('[data-context-stop]').isEnabled(), true, 'failed cancel preserves task handle');
  await page.locator('[data-context-stop]').click(); await page.waitForFunction(() => !document.querySelector('[data-context-prepare]').disabled);
  prereqMode = 'cleanup'; await prepare.click(); await waitIdle();
  assert.match(await page.locator('[data-context-error]').textContent(), /尚未完全退出/);
  assert.equal(await page.locator('[data-context-stop]').isEnabled(), true); assert.equal(await prepare.isDisabled(), true);
  await page.locator('[data-context-stop]').click(); await page.waitForFunction(() => !document.querySelector('[data-context-prepare]').disabled);
  prereqMode = 'cleanup-cancel'; await prepare.click(); await page.locator('[data-context-stop]').waitFor();
  await page.locator('[data-context-stop]').click();
  await page.waitForFunction(() => document.querySelector('[data-context-error]').textContent.includes('尚未完全停止'));
  assert.equal(await page.locator('[data-context-stop]').isEnabled(), true, 'cleanup error and failed cancel keep the same task despite SSE/HTTP ordering');
  assert.equal(await prepare.isDisabled(), true);
  assert.doesNotMatch(await page.locator('[data-context-error]').textContent(), /已停止分析/);
  await page.locator('[data-context-stop]').click(); await page.waitForFunction(() => !document.querySelector('[data-context-prepare]').disabled);
  prereqMode = 'missing'; await page.reload(); await waitIdle(); assert.match(await page.locator('[data-context-error]').textContent(), /更新后端/);
  assert.equal(await input.isVisible(), false, 'old backend never falls back to blank self-report');
  cached = true; prereqMode = 'normal';
  history = [{ ...samples[0], id: 'history-overview' }]; pending = null;
  // Records created before this change only carry the explicit assessment in the note.
  record = { version: 17, concepts: [
    { name: names[0], status: 'known', note: '原来的备注\n本次基础自评：已经会' },
    { name: '清单外的旧记录', status: 'explained', note: '原来的位置在两项基础之间' },
    { name: names[1], status: 'unsure', note: '本次基础自评：需要补' },
    { name: names[2], status: 'unsure', note: '本次基础自评：不确定' },
  ] };
  const legacySaves = saves.length;
  await page.reload(); await edit.waitFor(); await waitIdle();
  assert.equal(await input.isVisible(), false); assert.equal(await next.isDisabled(), true);
  assert.deepEqual(await page.locator('#record-confirm .record-name').allTextContents(), ['清单外的旧记录']);
  await confirmOld();
  assert.equal(saves.length, legacySaves, 'confirming unchanged interleaved records makes no write even when display order differs');
  assert.equal(await next.isEnabled(), true);
  await edit.click(); assert.deepEqual(await selectedChoices(), ['known', 'basics', 'unsure']);
  await page.locator('[data-context-cancel]').click();
  assert.equal(saves.length, legacySaves, 'legacy self-assessments restore without migration writes');

  await page.locator('#record-btn').click();
  const recordDialog = page.locator('#record-dialog');
  await recordDialog.locator('.record-item', { hasText: names[0] }).locator('.record-status').selectOption('explained');
  await recordDialog.getByRole('button', { name: '保存', exact: true }).click();
  await recordDialog.waitFor({ state: 'hidden' });
  const afterRecordEdit = saves.length;
  await page.reload(); await input.waitFor(); await waitIdle();
  assert.deepEqual(await selectedChoices(), [null, 'basics', 'unsure'], 'editing a record invalidates only its conflicting assessment');
  assert.equal(await next.isDisabled(), true);
  await save(); assert.equal(saves.length, afterRecordEdit);
  await choose(0, 'unsure'); await save(); await edit.waitFor();
  assert.equal(await next.isDisabled(), true); await confirmOld();
  assert.equal(saves.length, afterRecordEdit + 1, 'only the new self-assessment writes to the record');
  assert.equal(await next.isEnabled(), true);

  // 自评“需要补”、后来在讲解下点了“这个我会”：重开后按“已经会”恢复，重新确认清单也不会改回 unsure。
  record = { version: 30, concepts: [
    { name: names[0], status: 'known', note: '本次基础自评：需要补' },
    { name: names[1], status: 'explained', note: '本次基础自评：需要补' },
    { name: names[2], status: 'unsure', note: '本次基础自评：不确定' },
  ] };
  const laterFeedback = saves.length;
  await page.reload(); await edit.waitFor(); await waitIdle();
  assert.equal(await input.isVisible(), false, 'later feedback still restores a complete assessment');
  await edit.click(); assert.deepEqual(await selectedChoices(), ['known', 'basics', 'unsure']);
  await save(); await edit.waitFor();
  assert.equal(saves.length, laterFeedback, 're-confirming never writes the opening assessment over later feedback');
  assert.deepEqual(record.concepts.map(c => c.status), ['known', 'explained', 'unsure']);
  await page.locator('#question').fill('反馈之后再问'); await ask.click(); await page.locator('.card[data-id]').last().waitFor(); await waitIdle();
  assert.ok(requests.at(-1).reading_context.includes('线性代数：已经会'), 'context follows the record after later feedback');

  await page.goto('https://reading.test/?paper=another-paper'); await input.waitFor(); await waitIdle();
  assert.equal(await page.locator('.prerequisite-item input:checked').count(), 0); assert.equal(await next.isDisabled(), true);
  await checkApiModelSettings(page);
  await page.goto('https://reading.test/?mock=1'); await page.locator('.card[data-id]').waitFor();
  assert.equal(await page.locator('#reading-context').isVisible(), false);
  assert.deepEqual(browserErrors, []);
  console.log('PASS: prerequisite-first/cache, explicit and legacy assessment restore, later feedback over the opening assessment, partial assessment after a record edit, no implicit knowledge, preserved sources/unlisted records, old-record edit/clear, versioned save/409/failure, context/session/receipts/cancel, native SSE progress/reconnect, timeout detail, reopen/mobile/map/settings/API model choices/custom/legacy/library/static mock.');
} finally { await browser.close(); console.log('本次临时测试浏览器已关闭。'); }

async function checkApiModelSettings(page) {
  const codex = { name: 'codex', available: true, model: 'test-model' };
  const api = { name: 'api', available: true, can_set_model: true, model: 'first',
    model_suggestions: ['first', 'provider/second', 'third'] };
  const settings = { backend: 'api', backends: [codex, api],
    api: { base_url: 'https://gateway.example/v1', model: api.model, key_configured: true } };
  const settingsWrites = [];
  const endpoint = '**/api/settings';
  await page.route(endpoint, async route => {
    if (route.request().method() === 'PUT') {
      const changes = route.request().postDataJSON();
      settingsWrites.push(changes);
      if ('backend' in changes) settings.backend = changes.backend;
      if ('pdf_equations' in changes) settings.pdf_equations = changes.pdf_equations;
      if ('model' in changes) {
        api.model = settings.api.model = changes.model;
        api.available = true;
      }
    }
    return route.fulfill({ json: settings });
  });
  const chip = page.locator('#mode-chip');
  const dialog = page.locator('#settings-dialog');
  const select = dialog.getByRole('combobox', { name: 'API 模型', exact: true });
  const custom = dialog.getByLabel('自定义模型 ID');
  const save = dialog.getByRole('button', { name: '保存', exact: true });
  const status = dialog.getByRole('status');
  const close = () => dialog.locator('[data-close]').click();
  const saveChanges = async () => {
    await Promise.all([page.waitForResponse(r => r.url().endsWith('/api/settings') && r.request().method() === 'PUT'), save.click()]);
    await status.filter({ hasText: '已保存' }).waitFor();
  };

  await chip.click(); await select.waitFor();
  assert.equal(await select.inputValue(), 'first');
  assert.deepEqual(await select.locator('option').allTextContents(), ['first', 'provider/second', 'third', '自定义模型…']);
  await select.selectOption('provider/second'); await saveChanges();
  assert.deepEqual(settingsWrites.at(-1), { backend: 'api', model: 'provider/second' });
  assert.match(await chip.textContent(), /provider\/second/);

  await select.selectOption({ label: '自定义模型…' });
  await custom.fill('provider/third/invalid'); await save.click();
  await status.filter({ hasText: '每段' }).waitFor();
  assert.equal(settingsWrites.length, 1);
  await custom.fill('provider/new-v2:fast');
  await dialog.locator('[value="codex"]').check(); await dialog.locator('[value="api"]').check();
  assert.equal(await custom.inputValue(), 'provider/new-v2:fast');
  await saveChanges(); await close(); await chip.click(); await select.waitFor();
  assert.equal(await select.inputValue(), 'provider/new-v2:fast', 'unlisted saved ID stays selected after reopening');
  assert.deepEqual(settingsWrites.at(-1), { backend: 'api', model: 'provider/new-v2:fast' });
  await close();

  settings.backend = 'codex'; api.available = false; api.model = settings.api.model = '';
  await chip.click(); await dialog.locator('[value="api"]').check(); await save.click();
  await status.filter({ hasText: '请选择 API 模型' }).waitFor();
  assert.equal(settingsWrites.length, 2);
  await select.selectOption('third'); await saveChanges();
  assert.deepEqual(settingsWrites.at(-1), { backend: 'api', model: 'third' });
  await close();

  // A configured model hidden by the service survives a save unchanged.
  api.model = null; settings.api.model = '';
  await chip.click(); await select.waitFor();
  assert.equal(await select.locator('option:checked').textContent(), '沿用已配置的模型');
  await saveChanges(); assert.deepEqual(settingsWrites.at(-1), { backend: 'api' }); await close();

  api.available = false; api.can_set_model = false; settings.pdf_equations = true;
  await chip.click(); await dialog.locator('.api-details').waitFor();
  assert.equal(await dialog.locator('[value="api"]').isDisabled(), true);
  assert.equal(await select.isVisible(), false);
  await dialog.getByRole('checkbox').uncheck(); await saveChanges();
  assert.deepEqual(settingsWrites.at(-1), { pdf_equations: false }); await close();
  api.available = true; delete settings.pdf_equations;

  delete api.model; delete api.model_suggestions; delete api.can_set_model; settings.api.model = 'legacy-model';
  await chip.click(); await dialog.locator('.api-details').waitFor();
  assert.equal(await select.isVisible(), false);
  assert.equal(await custom.isVisible(), false);
  assert.match(await dialog.locator('.api-details').textContent(), /legacy-model/);
  await saveChanges(); assert.deepEqual(settingsWrites.at(-1), { backend: 'api' }); await close();
  await page.unroute(endpoint);
}
