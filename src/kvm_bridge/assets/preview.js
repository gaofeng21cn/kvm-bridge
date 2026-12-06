const token = new URLSearchParams(location.hash.slice(1)).get('token');
const $ = id => document.getElementById(id);
let objectURL, lastFrame = 0, busy = false, dead = false, viewEpoch = 0, recording = false;

async function api(path, options = {}) {
  const headers = { Authorization: 'Bearer ' + token, ...(options.headers || {}) };
  const response = await fetch('/api/' + path, {
    ...options,
    cache: 'no-store',
    headers,
    signal: AbortSignal.timeout(path.startsWith('control/') ? 60000 : 10000),
  });
  if (!response.ok) {
    throw new Error(response.status === 401 ? '预览链接已失效，请从 MCP 获取新链接。' : '连接暂不可用，请等待后重试。');
  }
  return response;
}

function clearFrame(label) {
  $('screen').hidden = true;
  $('screen').removeAttribute('src');
  if (objectURL) URL.revokeObjectURL(objectURL);
  objectURL = null;
  lastFrame = 0;
  $('empty').hidden = false;
  $('empty').textContent = label;
  $('freshness').textContent = '无实时画面';
}

function showState(s) {
  $('device').textContent = `${s.device} (${s.backend || 'kvm'})`;
  $('policy').textContent = `出站视觉策略: ${s.vision_policy || 'ocr_only'} · 已录打点: ${s.recorder?.buffered_events || 0} 步`;
  recording = Boolean(s.recorder?.recording_enabled);
  $('record').textContent = recording ? '停止教学打点录制' : '开启教学打点录制';
  $('record').classList.toggle('recording', recording);
  const labels = {
    agent: s.connected ? 'Agent 可操作' : '等待连接',
    manual: '人工控制中',
    paused: s.action_in_progress ? '正在暂停…' : 'Agent 已暂停',
    handoff: s.connected ? '正在交还…' : '已交还人工',
  };
  $('status').textContent = labels[s.control_mode] || '状态未知';
  $('pause').disabled = busy || !s.connected || s.control_mode !== 'agent';
  $('resume').disabled = busy || s.control_mode === 'agent';
  $('handoff').disabled = busy || (!s.connected && s.control_mode === 'handoff');
  if (!s.connected) {
    clearFrame(s.control_mode === 'handoff' ? '控制权已释放，现在可在外部客户端接管。' : '等待连接设备');
  }
}

async function poll() {
  const started = performance.now();
  const epoch = viewEpoch;
  try {
    const s = await (await api('status')).json();
    if (epoch !== viewEpoch) return;
    showState(s);
    if (s.connected && !document.hidden) {
      const response = await api('frame');
      const blob = await response.blob();
      if (epoch !== viewEpoch) return;
      const next = URL.createObjectURL(blob);
      const previous = objectURL;
      objectURL = next;
      $('screen').src = next;
      $('screen').hidden = false;
      $('empty').hidden = true;
      if (previous) URL.revokeObjectURL(previous);
      lastFrame = Date.now();
      $('freshness').textContent = '实时画面 · ' + new Date().toLocaleTimeString();
    }
  } catch (e) {
    $('status').textContent = '连接中断';
    clearFrame(e.message);
    for (const id of ['pause', 'resume', 'handoff']) $(id).disabled = true;
  } finally {
    if (!dead) setTimeout(poll, Math.max(document.hidden ? 2000 : 500, 500 - (performance.now() - started)));
  }
}

for (const command of ['pause', 'resume', 'handoff']) {
  $(command).onclick = async () => {
    busy = true;
    viewEpoch++;
    for (const id of ['pause', 'resume', 'handoff']) $(id).disabled = true;
    $('message').textContent = command === 'pause' ? '正在阻止后续输入，等待在途动作收尾…' : '正在切换控制权…';
    try {
      const s = await (await api('control/' + command, { method: 'POST' })).json();
      const messages = {
        pause: 'Agent 已暂停，画面继续更新。',
        resume: s.connected ? '已允许 Agent 继续操作，需要重新观察后才能输入。' : '已允许 Agent 重新连接。',
        handoff: '已断开设备连接并释放控制锁。',
      };
      $('message').textContent = s.release_unconfirmed?.length
        ? '连接已断开，但部分键鼠释放未能确认，请检查目标主机。'
        : messages[command];
      viewEpoch++;
      busy = false;
      showState(s);
    } catch (e) {
      $('message').textContent = e.message + ' 请核对上方当前状态。';
    } finally {
      busy = false;
    }
  };
}

$('record').onclick = async () => {
  try {
    const res = await (await api('recorder/toggle', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled: !recording }),
    })).json();
    recording = Boolean(res.recording_enabled);
    $('message').textContent = recording
      ? '已开启教学打点录制：在原生控制台人工点击时将自动记录脱敏 OCR 锚点。'
      : `已停止录制，当前缓存 ${res.buffered_events || 0} 条脱敏步骤。`;
  } catch (e) {
    $('message').textContent = e.message;
  }
};

setInterval(() => {
  if (lastFrame && Date.now() - lastFrame > 3000) clearFrame('画面更新中断，等待新画面…');
}, 1000);
window.addEventListener('pagehide', () => {
  dead = true;
  if (objectURL) URL.revokeObjectURL(objectURL);
});
if (token) poll();
else {
  clearFrame('请使用 MCP 返回的完整预览链接。');
  $('status').textContent = '缺少访问凭据';
}
