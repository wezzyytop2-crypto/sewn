// ===== Ellie =====
const API = '';
let currentUser = null;
let currentChat = null;
let token = localStorage.getItem('token');
let socket = null;
let chats = [];
let replyTo = null;

// ===== UTILS =====
const $ = (s) => document.querySelector(s);
const $$ = (s) => document.querySelectorAll(s);

const avatarColors = ['avatar-1','avatar-2','avatar-3','avatar-4','avatar-5','avatar-6','avatar-7','avatar-8'];

function getAvatarColor(id) {
  return avatarColors[(id || 0) % avatarColors.length];
}

function getInitials(name) {
  if (!name) return '?';
  const parts = name.trim().split(/\s+/);
  return parts.length > 1 ? (parts[0][0] + parts[1][0]).toUpperCase() : name.slice(0, 2).toUpperCase();
}

function formatTime(dateStr) {
  const d = new Date(dateStr);
  return d.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
}

function formatDate(dateStr) {
  const d = new Date(dateStr);
  const today = new Date();
  const yesterday = new Date(today);
  yesterday.setDate(yesterday.getDate() - 1);

  if (d.toDateString() === today.toDateString()) return 'Сегодня';
  if (d.toDateString() === yesterday.toDateString()) return 'Вчера';
  return d.toLocaleDateString('ru-RU', { day: 'numeric', month: 'long', year: 'numeric' });
}

function formatChatTime(dateStr) {
  if (!dateStr) return '';
  const d = new Date(dateStr);
  const today = new Date();
  if (d.toDateString() === today.toDateString()) {
    return formatTime(dateStr);
  }
  const diff = (today - d) / (1000 * 60 * 60 * 24);
  if (diff < 7) {
    return d.toLocaleDateString('ru-RU', { weekday: 'short' });
  }
  return d.toLocaleDateString('ru-RU', { day: '2-digit', month: '2-digit' });
}

function formatDuration(seconds) {
  const m = Math.floor(seconds / 60);
  const s = Math.floor(seconds % 60);
  return `${m}:${s.toString().padStart(2, '0')}`;
}

async function api(path, options = {}) {
  const headers = { ...options.headers };
  if (token) headers['Authorization'] = `Bearer ${token}`;
  if (!(options.body instanceof FormData)) {
    headers['Content-Type'] = 'application/json';
  }
  const res = await fetch(API + path, { ...options, headers });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || 'Error');
  return data;
}

// ===== AUTH =====
let isRegister = false;

$('#auth-toggle').onclick = () => {
  isRegister = !isRegister;
  $('#name-group').style.display = isRegister ? 'block' : 'none';
  $('#auth-btn').querySelector('span').textContent = isRegister ? 'Создать аккаунт' : 'Войти';
  $('#auth-subtitle').textContent = isRegister ? 'Создайте аккаунт в Ellie' : 'Войдите, чтобы продолжить';
  $('#auth-toggle').innerHTML = isRegister ? 'Уже есть аккаунт? <strong>Войти</strong>' : 'Нет аккаунта? <strong>Создать</strong>';
  $('#auth-error').textContent = '';
};

$('#auth-form').onsubmit = async (e) => {
  e.preventDefault();
  const username = $('#auth-username').value.trim();
  const password = $('#auth-password').value.trim();
  const display_name = $('#auth-name').value.trim();

  if (!username || !password) return;
  if (isRegister && !display_name) {
    $('#auth-error').textContent = 'Введите имя';
    return;
  }

  try {
    const endpoint = isRegister ? '/api/auth/register' : '/api/auth/login';
    const body = isRegister ? { username, password, display_name } : { username, password };
    const data = await api(endpoint, { method: 'POST', body: JSON.stringify(body) });
    token = data.token;
    localStorage.setItem('token', token);
    currentUser = data.user;
    showApp();
  } catch (err) {
    $('#auth-error').textContent = err.message;
  }
};

// ===== INIT =====
async function init() {
  if (!token) return;
  try {
    const data = await api('/api/auth/me');
    currentUser = data.user;
    showApp();
  } catch {
    localStorage.removeItem('token');
    token = null;
  }
}

function showApp() {
  $('#auth-screen').classList.remove('active');
  $('#app-screen').classList.add('active');
  setupSocket();
  loadChats();
  setupMenu();
  setupInput();

  // Update menu with user info
  const avatarEl = $('#menu-user-avatar');
  avatarEl.className = `menu-user-avatar ${getAvatarColor(currentUser.id)}`;
  avatarEl.textContent = getInitials(currentUser.display_name);
  $('#menu-user-name').textContent = currentUser.display_name;
}

// ===== SOCKET =====
function setupSocket() {
  socket = io({ auth: { token } });

  socket.on('new_message', (msg) => {
    // Update chat list
    updateChatPreview(msg);

    // If current chat, add message
    if (currentChat && msg.chat_id === currentChat.id) {
      appendMessage(msg);
      scrollToBottom();
      socket.emit('message_read', { chat_id: currentChat.id });
    }
  });

  socket.on('typing', (data) => {
    if (currentChat && data.chat_id === currentChat.id && data.user_id !== currentUser.id) {
      $('#chat-header-status').textContent = 'печатает...';
      $('#chat-header-status').classList.add('typing-indicator');
    }
  });

  socket.on('stop_typing', (data) => {
    if (currentChat && data.chat_id === currentChat.id) {
      $('#chat-header-status').textContent = '';
      $('#chat-header-status').classList.remove('typing-indicator');
    }
  });

  socket.on('user_online', (data) => {
    // Could update online indicators
  });

  socket.on('messages_read', (data) => {
    // Could update read status UI
  });
}

// ===== CHATS =====
async function loadChats() {
  try {
    const data = await api('/api/chats');
    chats = data.chats;
    renderChatList();
  } catch (err) {
    console.error('Failed to load chats:', err);
  }
}

function renderChatList(filter = '') {
  const list = $('#chat-list');
  list.innerHTML = '';

  const filtered = filter
    ? chats.filter(c => {
        const name = c.display_name || c.name || '';
        return name.toLowerCase().includes(filter.toLowerCase());
      })
    : chats;

  filtered.forEach(chat => {
    const name = chat.display_name || chat.name || 'Чат';
    const lastMsg = chat.last_message;
    const el = document.createElement('div');
    el.className = `chat-item${currentChat?.id === chat.id ? ' active' : ''}`;
    el.dataset.chatId = chat.id;

    const avatarClass = getAvatarColor(chat.id);
    let previewText = '';
    if (lastMsg) {
      if (lastMsg.type === 'voice') previewText = '🎤 Голосовое сообщение';
      else if (lastMsg.type === 'video_circle') previewText = '📹 Видеосообщение';
      else previewText = lastMsg.content || '';

      if (lastMsg.sender_name) {
        previewText = lastMsg.sender_name.split(' ')[0] + ': ' + previewText;
      }
    }

    el.innerHTML = `
      <div class="chat-item-avatar ${avatarClass}">${getInitials(name)}</div>
      <div class="chat-item-body">
        <div class="chat-item-top">
          <span class="chat-item-name">${escapeHtml(name)}</span>
          <span class="chat-item-time">${lastMsg ? formatChatTime(lastMsg.created_at) : ''}</span>
        </div>
        <div class="chat-item-bottom">
          <span class="chat-item-preview">${escapeHtml(previewText)}</span>
          ${chat.unread_count > 0 ? `<span class="chat-item-badge">${chat.unread_count}</span>` : ''}
        </div>
      </div>
    `;

    el.onclick = () => openChat(chat);
    list.appendChild(el);
  });
}

function updateChatPreview(msg) {
  const idx = chats.findIndex(c => c.id === msg.chat_id);
  if (idx !== -1) {
    chats[idx].last_message = {
      content: msg.content,
      type: msg.type,
      sender_name: msg.sender_name,
      created_at: msg.created_at
    };
    if (currentChat?.id !== msg.chat_id && msg.sender_id !== currentUser.id) {
      chats[idx].unread_count = (chats[idx].unread_count || 0) + 1;
    }
    // Move to top
    const chat = chats.splice(idx, 1)[0];
    chats.unshift(chat);
    renderChatList();
  } else {
    loadChats();
  }
}

// ===== OPEN CHAT =====
async function openChat(chat) {
  currentChat = chat;

  $('#app-screen').classList.add('chat-open');
  $('#empty-state').style.display = 'none';
  $('#chat-header').style.display = 'flex';
  $('#messages-container').style.display = 'flex';
  $('#input-area').style.display = 'block';

  const name = chat.display_name || chat.name || 'Чат';
  const avatarClass = getAvatarColor(chat.id);
  $('#chat-header-avatar').className = `chat-header-avatar ${avatarClass}`;
  $('#chat-header-avatar').textContent = getInitials(name);
  $('#chat-header-name').textContent = name;
  $('#chat-header-status').textContent = '';

  // Mark active in list
  $$('.chat-item').forEach(el => {
    el.classList.toggle('active', parseInt(el.dataset.chatId) === chat.id);
  });

  // Reset unread
  chat.unread_count = 0;
  renderChatList();

  // Load messages
  await loadMessages(chat.id);

  socket.emit('join_chat', chat.id);
  socket.emit('message_read', { chat_id: chat.id });

  $('#message-input').focus();
}

async function loadMessages(chatId) {
  try {
    const data = await api(`/api/messages/${chatId}`);
    renderMessages(data.messages);
    scrollToBottom(false);
  } catch (err) {
    console.error('Failed to load messages:', err);
  }
}

function renderMessages(messages) {
  const list = $('#messages-list');
  list.innerHTML = '';

  let lastDate = '';
  messages.forEach((msg, i) => {
    const msgDate = new Date(msg.created_at).toDateString();
    if (msgDate !== lastDate) {
      lastDate = msgDate;
      const sep = document.createElement('div');
      sep.className = 'date-separator';
      sep.innerHTML = `<span>${formatDate(msg.created_at)}</span>`;
      list.appendChild(sep);
    }

    const isLast = i === messages.length - 1 || messages[i + 1]?.sender_id !== msg.sender_id ||
      new Date(messages[i + 1]?.created_at).toDateString() !== msgDate;

    const el = createMessageElement(msg, isLast);
    list.appendChild(el);
  });
}

function appendMessage(msg) {
  const list = $('#messages-list');
  const lastDateEl = list.querySelector('.date-separator:last-of-type span');
  const msgDate = formatDate(msg.created_at);

  if (!lastDateEl || lastDateEl.textContent !== msgDate) {
    const sep = document.createElement('div');
    sep.className = 'date-separator';
    sep.innerHTML = `<span>${msgDate}</span>`;
    list.appendChild(sep);
  }

  const el = createMessageElement(msg, true);
  list.appendChild(el);
}

function createMessageElement(msg, isTail) {
  const isOutgoing = msg.sender_id === currentUser.id;
  const div = document.createElement('div');
  div.className = `message ${isOutgoing ? 'outgoing' : 'incoming'}${isTail ? ' message-tail' : ''}`;
  div.dataset.messageId = msg.id;

  let content = '';

  // Forwarded
  if (msg.forwarded_from) {
    content += `<div class="message-forwarded">Переслано от ${escapeHtml(msg.forwarded_from)}</div>`;
  }

  // Sender name for groups/imported
  if (!isOutgoing && msg.sender_name && (currentChat?.type === 'group' || currentChat?.type === 'imported')) {
    content += `<div class="message-sender">${escapeHtml(msg.sender_name)}</div>`;
  }

  if (msg.type === 'voice') {
    content += createVoiceMessage(msg);
  } else if (msg.type === 'video_circle') {
    content += createVideoCircleMessage(msg);
  } else {
    content += `<span class="message-text">${escapeHtml(msg.content || '')}</span>`;
  }

  content += `<span class="message-meta"><span class="message-time">${formatTime(msg.created_at)}</span></span>`;

  div.innerHTML = `<div class="message-bubble">${content}</div>`;

  // Context menu for reply
  div.addEventListener('contextmenu', (e) => {
    e.preventDefault();
    setReplyTo(msg);
  });

  // Double tap for mobile
  let lastTap = 0;
  div.addEventListener('touchend', () => {
    const now = Date.now();
    if (now - lastTap < 300) {
      setReplyTo(msg);
    }
    lastTap = now;
  });

  return div;
}

function createVoiceMessage(msg) {
  const duration = msg.media_duration || 0;
  const bars = generateWaveformBars(40);
  const barsHtml = bars.map((h, i) => `<div class="voice-bar" style="height:${h}px" data-idx="${i}"></div>`).join('');

  return `
    <div class="voice-message" data-url="${msg.media_url}" data-duration="${duration}">
      <button class="voice-play-btn" onclick="playVoice(this)">
        <svg viewBox="0 0 24 24" width="22" height="22"><path fill="currentColor" d="M8 5v14l11-7z"/></svg>
      </button>
      <div class="voice-body">
        <div class="voice-waveform-container" onclick="seekVoice(event, this)">
          ${barsHtml}
        </div>
        <div class="voice-duration">${formatDuration(duration)}</div>
      </div>
    </div>
  `;
}

function createVideoCircleMessage(msg) {
  const duration = msg.media_duration || 0;
  return `
    <div class="video-circle-message">
      <div class="video-circle-border"></div>
      <div class="video-circle-wrap" onclick="playVideoCircle(this)">
        <video src="${msg.media_url}" preload="metadata" loop playsinline></video>
        <div class="video-circle-overlay">
          <div class="video-circle-play">
            <svg viewBox="0 0 24 24" width="28" height="28"><path fill="currentColor" d="M8 5v14l11-7z"/></svg>
          </div>
        </div>
      </div>
      <div class="video-circle-duration">${formatDuration(duration)}</div>
    </div>
  `;
}

function generateWaveformBars(count) {
  const bars = [];
  for (let i = 0; i < count; i++) {
    bars.push(Math.floor(Math.random() * 20) + 4);
  }
  return bars;
}

// ===== VOICE PLAYBACK =====
let currentAudio = null;
let currentVoiceEl = null;

window.playVoice = function(btn) {
  const voiceMsg = btn.closest('.voice-message');
  const url = voiceMsg.dataset.url;
  const bars = voiceMsg.querySelectorAll('.voice-bar');
  const durationEl = voiceMsg.querySelector('.voice-duration');
  const totalDuration = parseFloat(voiceMsg.dataset.duration);

  if (currentAudio && currentVoiceEl === voiceMsg) {
    if (currentAudio.paused) {
      currentAudio.play();
      btn.innerHTML = '<svg viewBox="0 0 24 24" width="22" height="22"><path fill="currentColor" d="M6 19h4V5H6v14zm8-14v14h4V5h-4z"/></svg>';
    } else {
      currentAudio.pause();
      btn.innerHTML = '<svg viewBox="0 0 24 24" width="22" height="22"><path fill="currentColor" d="M8 5v14l11-7z"/></svg>';
    }
    return;
  }

  if (currentAudio) {
    currentAudio.pause();
    if (currentVoiceEl) {
      const prevBtn = currentVoiceEl.querySelector('.voice-play-btn');
      prevBtn.innerHTML = '<svg viewBox="0 0 24 24" width="22" height="22"><path fill="currentColor" d="M8 5v14l11-7z"/></svg>';
      currentVoiceEl.querySelectorAll('.voice-bar').forEach(b => b.classList.remove('played'));
    }
  }

  currentAudio = new Audio(url);
  currentVoiceEl = voiceMsg;

  currentAudio.play();
  btn.innerHTML = '<svg viewBox="0 0 24 24" width="22" height="22"><path fill="currentColor" d="M6 19h4V5H6v14zm8-14v14h4V5h-4z"/></svg>';

  currentAudio.ontimeupdate = () => {
    const progress = currentAudio.currentTime / (totalDuration || currentAudio.duration || 1);
    const playedCount = Math.floor(progress * bars.length);
    bars.forEach((b, i) => b.classList.toggle('played', i < playedCount));
    durationEl.textContent = formatDuration(currentAudio.currentTime);
  };

  currentAudio.onended = () => {
    btn.innerHTML = '<svg viewBox="0 0 24 24" width="22" height="22"><path fill="currentColor" d="M8 5v14l11-7z"/></svg>';
    bars.forEach(b => b.classList.remove('played'));
    durationEl.textContent = formatDuration(totalDuration);
    currentAudio = null;
    currentVoiceEl = null;
  };
};

window.seekVoice = function(e, container) {
  if (!currentAudio || !currentVoiceEl) return;
  const voiceMsg = container.closest('.voice-message');
  if (voiceMsg !== currentVoiceEl) return;

  const rect = container.getBoundingClientRect();
  const x = e.clientX - rect.left;
  const progress = x / rect.width;
  currentAudio.currentTime = progress * currentAudio.duration;
};

// ===== VIDEO CIRCLE PLAYBACK =====
window.playVideoCircle = function(wrap) {
  const video = wrap.querySelector('video');
  if (video.paused) {
    // Pause any other playing circles
    document.querySelectorAll('.video-circle-wrap.playing').forEach(w => {
      if (w !== wrap) {
        w.querySelector('video').pause();
        w.classList.remove('playing');
      }
    });
    video.play();
    wrap.classList.add('playing');
  } else {
    video.pause();
    wrap.classList.remove('playing');
  }
};

// ===== INPUT =====
function setupInput() {
  const input = $('#message-input');
  const sendBtn = $('#send-btn');
  const voiceBtn = $('#voice-btn');
  const videoBtn = $('#video-btn');

  input.addEventListener('input', () => {
    const hasText = input.textContent.trim().length > 0;
    sendBtn.style.display = hasText ? 'flex' : 'none';
    voiceBtn.style.display = hasText ? 'none' : 'flex';
    videoBtn.style.display = hasText ? 'none' : 'flex';

    if (currentChat && hasText) {
      socket.emit('typing', { chat_id: currentChat.id });
    }
  });

  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      sendMessage();
    }
  });

  sendBtn.onclick = sendMessage;

  // Voice recording
  $('#voice-btn').onclick = startVoiceRecording;
  $('#voice-cancel').onclick = cancelVoiceRecording;
  $('#voice-send').onclick = sendVoiceRecording;

  // Video circle
  $('#video-btn').onclick = openCircleRecording;
  $('#circle-cancel').onclick = cancelCircleRecording;
  $('#circle-record-btn').onclick = toggleCircleRecording;
  $('#circle-send').onclick = sendCircleRecording;

  // Reply
  $('#reply-close').onclick = () => {
    replyTo = null;
    $('#reply-preview').style.display = 'none';
  };

  // Back button (mobile)
  $('#back-btn').onclick = () => {
    currentChat = null;
    $('#app-screen').classList.remove('chat-open');
    $('#chat-header').style.display = 'none';
    $('#messages-container').style.display = 'none';
    $('#input-area').style.display = 'none';
    $('#empty-state').style.display = 'flex';
    $$('.chat-item').forEach(el => el.classList.remove('active'));
  };

  // Search
  $('#search-input').addEventListener('input', (e) => {
    renderChatList(e.target.value);
  });
}

function setReplyTo(msg) {
  replyTo = msg;
  $('#reply-preview').style.display = 'flex';
  $('#reply-preview-name').textContent = msg.sender_name || msg.sender_display_name || '';
  let text = msg.content || '';
  if (msg.type === 'voice') text = 'Голосовое сообщение';
  if (msg.type === 'video_circle') text = 'Видеосообщение';
  $('#reply-preview-text').textContent = text;
  $('#message-input').focus();
}

async function sendMessage() {
  const input = $('#message-input');
  const content = input.textContent.trim();
  if (!content || !currentChat) return;

  input.textContent = '';
  input.dispatchEvent(new Event('input'));

  try {
    await api('/api/messages/send', {
      method: 'POST',
      body: JSON.stringify({
        chat_id: currentChat.id,
        content,
        type: 'text',
        reply_to: replyTo?.id || null
      })
    });
    replyTo = null;
    $('#reply-preview').style.display = 'none';
    socket.emit('stop_typing', { chat_id: currentChat.id });
  } catch (err) {
    console.error('Send failed:', err);
    input.textContent = content;
  }
}

// ===== VOICE RECORDING =====
let voiceRecorder = null;
let voiceChunks = [];
let voiceStream = null;
let voiceTimer = null;
let voiceStartTime = 0;
let voiceAnalyser = null;

async function startVoiceRecording() {
  if (!currentChat) return;
  try {
    voiceStream = await navigator.mediaDevices.getUserMedia({ audio: true });
    voiceRecorder = new MediaRecorder(voiceStream, { mimeType: 'audio/webm;codecs=opus' });
    voiceChunks = [];

    const audioCtx = new AudioContext();
    const source = audioCtx.createMediaStreamSource(voiceStream);
    voiceAnalyser = audioCtx.createAnalyser();
    voiceAnalyser.fftSize = 256;
    source.connect(voiceAnalyser);

    voiceRecorder.ondataavailable = (e) => {
      if (e.data.size > 0) voiceChunks.push(e.data);
    };

    voiceRecorder.start(100);
    voiceStartTime = Date.now();

    $('#voice-recording').style.display = 'flex';
    updateVoiceTimer();
    drawVoiceWaveform();
  } catch (err) {
    console.error('Mic access denied:', err);
  }
}

function updateVoiceTimer() {
  voiceTimer = setInterval(() => {
    const elapsed = (Date.now() - voiceStartTime) / 1000;
    $('#voice-time').textContent = formatDuration(elapsed);
  }, 200);
}

function drawVoiceWaveform() {
  if (!voiceAnalyser) return;
  const waveform = $('#voice-waveform');
  const dataArray = new Uint8Array(voiceAnalyser.frequencyBinCount);

  function draw() {
    if (!voiceRecorder || voiceRecorder.state !== 'recording') return;
    requestAnimationFrame(draw);
    voiceAnalyser.getByteFrequencyData(dataArray);

    const avg = dataArray.reduce((a, b) => a + b, 0) / dataArray.length;
    const bar = document.createElement('div');
    bar.className = 'bar';
    bar.style.height = Math.max(4, avg / 4) + 'px';
    waveform.appendChild(bar);

    if (waveform.children.length > 80) {
      waveform.removeChild(waveform.firstChild);
    }
    waveform.scrollLeft = waveform.scrollWidth;
  }
  draw();
}

function cancelVoiceRecording() {
  if (voiceRecorder && voiceRecorder.state !== 'inactive') {
    voiceRecorder.stop();
  }
  cleanupVoice();
}

function cleanupVoice() {
  clearInterval(voiceTimer);
  if (voiceStream) voiceStream.getTracks().forEach(t => t.stop());
  voiceStream = null;
  voiceRecorder = null;
  voiceAnalyser = null;
  $('#voice-recording').style.display = 'none';
  $('#voice-waveform').innerHTML = '';
}

async function sendVoiceRecording() {
  if (!voiceRecorder || !currentChat) return;

  const duration = (Date.now() - voiceStartTime) / 1000;

  voiceRecorder.stop();
  await new Promise(r => setTimeout(r, 200));

  const blob = new Blob(voiceChunks, { type: 'audio/webm' });
  const formData = new FormData();
  formData.append('media', blob, 'voice.webm');
  formData.append('chat_id', currentChat.id);
  formData.append('duration', duration.toString());

  cleanupVoice();

  try {
    await api('/api/messages/upload/voices', { method: 'POST', body: formData });
  } catch (err) {
    console.error('Voice upload failed:', err);
  }
}

// ===== CIRCLE VIDEO RECORDING =====
let circleRecorder = null;
let circleChunks = [];
let circleStream = null;
let circleTimer = null;
let circleStartTime = 0;
let circleIsRecording = false;
let circleRaf = null;

async function openCircleRecording() {
  if (!currentChat) return;
  try {
    circleStream = await navigator.mediaDevices.getUserMedia({
      video: { width: 480, height: 480, facingMode: 'user' },
      audio: true
    });
    const preview = $('#circle-preview');
    preview.srcObject = circleStream;
    $('#circle-recording').style.display = 'flex';
    $('#circle-send').style.display = 'none';
    $('#circle-record-btn').classList.remove('recording');
    circleIsRecording = false;
  } catch (err) {
    console.error('Camera access denied:', err);
  }
}

function toggleCircleRecording() {
  if (!circleIsRecording) {
    startCircleRecording();
  } else {
    stopCircleRecording();
  }
}

function startCircleRecording() {
  circleChunks = [];
  const mimeType = MediaRecorder.isTypeSupported('video/webm;codecs=vp9,opus')
    ? 'video/webm;codecs=vp9,opus'
    : 'video/webm';
  circleRecorder = new MediaRecorder(circleStream, { mimeType });

  circleRecorder.ondataavailable = (e) => {
    if (e.data.size > 0) circleChunks.push(e.data);
  };

  circleRecorder.start(100);
  circleStartTime = Date.now();
  circleIsRecording = true;
  $('#circle-record-btn').classList.add('recording');
  updateCircleTimer();
  drawCircleProgress();
}

function updateCircleTimer() {
  circleTimer = setInterval(() => {
    const elapsed = (Date.now() - circleStartTime) / 1000;
    $('#circle-time').textContent = formatDuration(elapsed);
    // Max 60 seconds
    if (elapsed >= 60) {
      stopCircleRecording();
    }
  }, 200);
}

function drawCircleProgress() {
  const canvas = $('#circle-progress-ring');
  const ctx = canvas.getContext('2d');
  const maxDuration = 60;

  function draw() {
    if (!circleIsRecording) return;
    circleRaf = requestAnimationFrame(draw);

    const elapsed = (Date.now() - circleStartTime) / 1000;
    const progress = elapsed / maxDuration;

    ctx.clearRect(0, 0, 260, 260);
    ctx.beginPath();
    ctx.arc(130, 130, 128, -Math.PI / 2, -Math.PI / 2 + progress * 2 * Math.PI);
    ctx.strokeStyle = '#2AABEE';
    ctx.lineWidth = 4;
    ctx.lineCap = 'round';
    ctx.stroke();
  }
  draw();
}

function stopCircleRecording() {
  if (circleRecorder && circleRecorder.state !== 'inactive') {
    circleRecorder.stop();
  }
  clearInterval(circleTimer);
  cancelAnimationFrame(circleRaf);
  circleIsRecording = false;
  $('#circle-record-btn').classList.remove('recording');
  $('#circle-send').style.display = 'flex';
}

function cancelCircleRecording() {
  if (circleRecorder && circleRecorder.state !== 'inactive') {
    circleRecorder.stop();
  }
  cleanupCircle();
}

function cleanupCircle() {
  clearInterval(circleTimer);
  cancelAnimationFrame(circleRaf);
  if (circleStream) circleStream.getTracks().forEach(t => t.stop());
  circleStream = null;
  circleRecorder = null;
  circleIsRecording = false;
  $('#circle-recording').style.display = 'none';
  const preview = $('#circle-preview');
  preview.srcObject = null;
}

async function sendCircleRecording() {
  if (!circleChunks.length || !currentChat) return;

  const duration = (Date.now() - circleStartTime) / 1000;
  const blob = new Blob(circleChunks, { type: 'video/webm' });
  const formData = new FormData();
  formData.append('media', blob, 'circle.webm');
  formData.append('chat_id', currentChat.id);
  formData.append('duration', duration.toString());

  cleanupCircle();

  try {
    await api('/api/messages/upload/videos', { method: 'POST', body: formData });
  } catch (err) {
    console.error('Video upload failed:', err);
  }
}

// ===== MENU =====
function setupMenu() {
  $('#menu-btn').onclick = () => {
    $('#sidebar-menu').classList.add('open');
  };

  $('#sidebar-menu-overlay').onclick = () => {
    $('#sidebar-menu').classList.remove('open');
  };

  $('#menu-new-chat').onclick = () => {
    $('#sidebar-menu').classList.remove('open');
    openNewChatModal();
  };

  $('#menu-import').onclick = () => {
    $('#sidebar-menu').classList.remove('open');
    openImportModal();
  };

  $('#menu-settings').onclick = () => {
    $('#sidebar-menu').classList.remove('open');
    openProfileSettings();
  };

  $('#menu-logout').onclick = async () => {
    try { await api('/api/auth/logout', { method: 'POST' }); } catch {}
    localStorage.removeItem('token');
    token = null;
    currentUser = null;
    if (socket) socket.disconnect();
    $('#app-screen').classList.remove('active');
    $('#auth-screen').classList.add('active');
    $('#sidebar-menu').classList.remove('open');
  };
}

// ===== PROFILE SETTINGS =====
function openProfileSettings() {
  const modal = $('#profile-modal');
  modal.style.display = 'flex';

  // Populate current data
  const avatarDisplay = $('#profile-avatar-display');
  if (currentUser.avatar) {
    avatarDisplay.innerHTML = `<img src="${currentUser.avatar}" alt="">`;
    avatarDisplay.className = 'profile-avatar-display has-image';
  } else {
    avatarDisplay.textContent = getInitials(currentUser.display_name);
    avatarDisplay.className = `profile-avatar-display ${getAvatarColor(currentUser.id)}`;
  }

  $('#profile-username').textContent = '@' + currentUser.username;
  $('#profile-name').value = currentUser.display_name || '';
  $('#profile-current-pw').value = '';
  $('#profile-new-pw').value = '';
  $('#profile-status').textContent = '';
  $('#profile-status').style.color = '';

  // Avatar click → file input
  $('#profile-avatar-wrapper').onclick = () => {
    $('#profile-avatar-input').click();
  };

  // Avatar preview
  $('#profile-avatar-input').onchange = (e) => {
    const file = e.target.files[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = (ev) => {
      avatarDisplay.innerHTML = `<img src="${ev.target.result}" alt="">`;
      avatarDisplay.className = 'profile-avatar-display has-image';
    };
    reader.readAsDataURL(file);
  };

  // Close
  $('#profile-close').onclick = () => {
    modal.style.display = 'none';
  };
  modal.querySelector('.modal-overlay').onclick = () => {
    modal.style.display = 'none';
  };

  // Save
  $('#profile-save-btn').onclick = saveProfile;
}

async function saveProfile() {
  const status = $('#profile-status');
  const btn = $('#profile-save-btn');
  const formData = new FormData();

  const name = $('#profile-name').value.trim();
  const currentPw = $('#profile-current-pw').value;
  const newPw = $('#profile-new-pw').value;
  const avatarFile = $('#profile-avatar-input').files[0];

  if (name && name !== currentUser.display_name) {
    formData.append('display_name', name);
  }
  if (avatarFile) {
    formData.append('avatar', avatarFile);
  }
  if (currentPw && newPw) {
    formData.append('current_password', currentPw);
    formData.append('new_password', newPw);
  }

  // Check if anything to update
  let hasUpdates = false;
  for (const _ of formData.entries()) { hasUpdates = true; break; }
  if (!hasUpdates) {
    status.textContent = 'Нечего сохранять';
    status.style.color = '#999';
    return;
  }

  btn.disabled = true;
  status.textContent = 'Сохранение...';
  status.style.color = '';

  try {
    const data = await api('/api/auth/profile', { method: 'POST', body: formData });
    currentUser = { ...currentUser, ...data.user };

    // Update menu avatar & name
    const avatarEl = $('#menu-user-avatar');
    if (currentUser.avatar) {
      avatarEl.style.backgroundImage = `url(${currentUser.avatar})`;
      avatarEl.style.backgroundSize = 'cover';
      avatarEl.textContent = '';
    } else {
      avatarEl.className = `menu-user-avatar ${getAvatarColor(currentUser.id)}`;
      avatarEl.textContent = getInitials(currentUser.display_name);
    }
    $('#menu-user-name').textContent = currentUser.display_name;

    status.textContent = 'Сохранено!';
    status.style.color = '#27ae60';
    $('#profile-current-pw').value = '';
    $('#profile-new-pw').value = '';
    $('#profile-avatar-input').value = '';

    setTimeout(() => {
      $('#profile-modal').style.display = 'none';
    }, 800);
  } catch (err) {
    status.textContent = err.message;
    status.style.color = '#e53935';
  } finally {
    btn.disabled = false;
  }
}

// ===== NEW CHAT MODAL =====
async function openNewChatModal() {
  $('#new-chat-modal').style.display = 'flex';
  const searchInput = $('#user-search');
  searchInput.value = '';
  searchInput.focus();

  async function searchUsers() {
    try {
      const data = await api(`/api/auth/users?search=${encodeURIComponent(searchInput.value)}`);
      renderUserList(data.users);
    } catch (err) {
      console.error(err);
    }
  }

  searchInput.oninput = searchUsers;
  searchUsers();

  $('#new-chat-close').onclick = () => {
    $('#new-chat-modal').style.display = 'none';
  };
}

function renderUserList(users) {
  const list = $('#user-list');
  list.innerHTML = '';

  users.filter(u => u.id !== currentUser.id).forEach(user => {
    const el = document.createElement('div');
    el.className = 'user-item';
    const avatarClass = getAvatarColor(user.id);
    el.innerHTML = `
      <div class="user-item-avatar ${avatarClass}">${getInitials(user.display_name)}</div>
      <div>
        <div class="user-item-name">${escapeHtml(user.display_name)}</div>
        <div class="user-item-username">@${escapeHtml(user.username)}</div>
      </div>
    `;
    el.onclick = async () => {
      try {
        const data = await api('/api/chats', {
          method: 'POST',
          body: JSON.stringify({ user_id: user.id })
        });
        $('#new-chat-modal').style.display = 'none';
        await loadChats();
        const chat = chats.find(c => c.id === data.chat_id);
        if (chat) openChat(chat);
      } catch (err) {
        console.error(err);
      }
    };
    list.appendChild(el);
  });
}

// ===== IMPORT MODAL =====
async function openImportModal() {
  $('#import-modal').style.display = 'flex';
  $('#import-json').value = '';
  $('#import-media').value = '';
  $('#import-status').textContent = '';

  const jsonLabel = $('#import-json').closest('.file-label');
  const mediaLabel = $('#import-media').closest('.file-label');
  jsonLabel.classList.remove('has-files');
  mediaLabel.classList.remove('has-files');
  jsonLabel.querySelector('span').textContent = 'Выберите result.json';
  mediaLabel.querySelector('span').textContent = 'Медиафайлы (голосовые, кружки)';

  // Load users for target select
  const select = $('#import-target-user');
  select.innerHTML = '<option value="">Только просмотр (архив)</option>';
  try {
    const data = await api('/api/auth/users');
    data.users.forEach(u => {
      const opt = document.createElement('option');
      opt.value = u.id;
      opt.textContent = u.display_name + ' (@' + u.username + ')';
      select.appendChild(opt);
    });
  } catch (err) {
    console.error(err);
  }

  $('#import-json').onchange = (e) => {
    if (e.target.files.length) {
      jsonLabel.classList.add('has-files');
      jsonLabel.querySelector('span').textContent = e.target.files[0].name;
    }
  };

  $('#import-media').onchange = (e) => {
    if (e.target.files.length) {
      mediaLabel.classList.add('has-files');
      mediaLabel.querySelector('span').textContent = `${e.target.files.length} файлов выбрано`;
    }
  };

  $('#import-close').onclick = () => {
    $('#import-modal').style.display = 'none';
  };

  $('#import-btn').onclick = runImport;
}

async function runImport() {
  const jsonFile = $('#import-json').files[0];
  if (!jsonFile) {
    $('#import-status').textContent = 'Выберите JSON файл';
    return;
  }

  const status = $('#import-status');
  status.textContent = 'Импортирование...';
  $('#import-btn').disabled = true;

  const formData = new FormData();
  formData.append('json_file', jsonFile);

  const targetUserId = $('#import-target-user').value;
  if (targetUserId) {
    formData.append('target_user_id', targetUserId);
  }

  const mediaFiles = $('#import-media').files;
  for (let i = 0; i < mediaFiles.length; i++) {
    formData.append('media_files', mediaFiles[i]);
  }

  try {
    const data = await api('/api/import/telegram', { method: 'POST', body: formData });
    status.textContent = `Импортировано ${data.imported_count} сообщений из "${data.chat_name}"`;
    status.style.color = 'var(--tg-text-green)';
    await loadChats();

    setTimeout(() => {
      $('#import-modal').style.display = 'none';
      const chat = chats.find(c => c.id === data.chat_id);
      if (chat) openChat(chat);
    }, 1500);
  } catch (err) {
    status.textContent = 'Ошибка: ' + err.message;
    status.style.color = '#e53935';
  } finally {
    $('#import-btn').disabled = false;
  }
}

// ===== SCROLL =====
function scrollToBottom(smooth = true) {
  const container = $('#messages-container');
  if (!container) return;
  setTimeout(() => {
    container.scrollTo({
      top: container.scrollHeight,
      behavior: smooth ? 'smooth' : 'auto'
    });
  }, 50);
}

// ===== ESCAPE HTML =====
function escapeHtml(text) {
  if (!text) return '';
  const map = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#039;' };
  return text.replace(/[&<>"']/g, m => map[m]);
}

// ===== MOBILE KEYBOARD FIX =====
if (window.visualViewport) {
  window.visualViewport.addEventListener('resize', () => {
    const vp = window.visualViewport;
    const diff = window.innerHeight - vp.height;
    document.documentElement.style.setProperty('--keyboard-height', diff + 'px');
    const inputArea = $('#input-area');
    if (inputArea) {
      inputArea.style.transform = `translateY(-${diff}px)`;
    }
    // Scroll messages to bottom when keyboard opens
    if (diff > 50) {
      scrollToBottom(false);
    }
  });

  window.visualViewport.addEventListener('scroll', () => {
    const inputArea = $('#input-area');
    if (inputArea) {
      inputArea.style.transform = `translateY(${window.visualViewport.offsetTop}px)`;
    }
  });
}

// ===== INIT =====
init();
