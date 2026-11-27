// 模型活动只显示约定的阶段，等待时间由页面独立计时。
const BACKENDS = { claude: 'Claude Code', codex: 'Codex', api: '模型 API' };

export function backendLabel(name) {
  return Object.hasOwn(BACKENDS, name) ? BACKENDS[name] : name || '';
}

export function modelActivityLabel(event) {
  if (!event || typeof event.backend !== 'string' || !Object.hasOwn(BACKENDS, event.backend)) return '';
  const name = backendLabel(event.backend);
  switch (event.phase) {
    case 'starting': return `正在启动 ${name} 请求`;
    case 'waiting': return `等待 ${name} 返回`;
    case 'processing': return `${name} 已开始处理，等待输出`;
    case 'thinking': return `${name} 正在思考`;
    case 'generating': return `${name} 正在生成回复`;
    case 'validating': return `正在校验 ${name} 的回复`;
    default: return '';
  }
}

export function startTaskProgress(container, initialStage, { live = true, mirror } = {}) {
  const stage = document.createElement('span');
  const activity = document.createElement('strong');
  const elapsed = document.createElement('span');
  activity.className = 'task-activity';
  elapsed.className = 'task-elapsed';
  elapsed.setAttribute('role', 'timer');
  elapsed.setAttribute('aria-live', 'off');
  container.replaceChildren(stage, activity);
  container.after(elapsed);
  const timers = [elapsed];
  if (mirror) {
    const fixedTimer = elapsed.cloneNode();
    mirror.after(fixedTimer);
    timers.push(fixedTimer);
  }

  const waiting = live ? '等待后端报告模型状态' : '';
  let lastModelStatus = '';
  function setActivity(text, reported = false) {
    if (reported) lastModelStatus = text;
    activity.textContent = text || waiting;
    if (mirror) mirror.textContent = text || stage.textContent;
  }
  function setStage(text) {
    stage.textContent = text;
    setActivity('');
  }
  setStage(initialStage);
  const startedAt = Date.now();
  const ticker = setInterval(() => {
    const seconds = Math.floor((Date.now() - startedAt) / 1000);
    if (seconds < 5) return;
    for (const timer of timers) timer.textContent = `已等 ${seconds} 秒`;
  }, 1000);
  return {
    setStage, setActivity,
    failureDetail() {
      const seconds = Math.floor((Date.now() - startedAt) / 1000);
      const duration = seconds ? `用时 ${seconds} 秒` : '用时不足 1 秒';
      return lastModelStatus ? `最后模型状态：${lastModelStatus} · ${duration}` : duration;
    },
    finish() {
      clearInterval(ticker);
      container.replaceChildren();
      for (const timer of timers) timer.remove();
      if (mirror) mirror.textContent = '';
    },
  };
}
