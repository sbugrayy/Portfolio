/**
 * ChatEngine.js — /chat/stream API iletişimi, typing efekti, state yönetimi
 *
 * sendMessage(query) fonksiyonu sırasıyla:
 *  1. Kullanıcı mesajını store'a ekler, sphereState → 'thinking'
 *  2. POST /chat/stream isteği atar; cevap yazıldıkça parça parça gelir (SSE)
 *  3. İlk parçada sphereState → 'speaking', metin typing efektiyle ekrana yazılır
 *  4. Cevap bitince kaynak kartlarını gösterir
 *  5. 8 saniye sonra idle'a döner
 */

import useStore from '../store/useStore.js';
import {
  API_URL, TYPING_SPEED_MS, TYPING_CATCHUP_STEPS, MIN_THINKING_MS, IDLE_TIMEOUT_MS, MAX_HISTORY_TURNS,
} from '../config.js';
import { translations } from '../i18n/translations.js';

let msgCounter = 0;
const newId = () => `msg-${++msgCounter}-${Date.now()}`;
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/**
 * Kullanıcının sorgusunu gönderir ve tüm state geçişlerini yönetir.
 * @param {string} query
 */
export async function sendMessage(query) {
  const store = useStore.getState();

  // Geçmiş mesajları topla (kullanıcı mesajı eklenmeden önce).
  // Hata mesajları geçmişe girmez; model onları kendi cevabı sanmasın.
  const history = store.messages
    .filter((m) => !m.isError)
    .slice(-(MAX_HISTORY_TURNS * 2))
    .map((m) => ({ role: m.role, content: m.text }));

  store.addMessage({ id: newId(), role: 'user', text: query, displayText: query });
  store.setSphereState('thinking');

  const thinkingDone = wait(MIN_THINKING_MS);
  let typer = null;

  try {
    const res = await fetch(`${API_URL}/chat/stream`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      // lang: arayüz dili — soru dili belirsizse ("ok", "hi") cevap dili buna göre seçilir
      body: JSON.stringify({ query, history, lang: store.language }),
    });
    if (!res.ok) throw Object.assign(new Error(`HTTP ${res.status}`), { status: res.status });

    let result = null;
    for await (const event of readEvents(res.body)) {
      if (event.type === 'error') throw new Error('Cevap yarıda kesildi');
      if (event.type === 'reset') typer?.setText('');
      if (event.type === 'delta' || event.type === 'done') {
        if (!typer) {
          await thinkingDone;
          store.setSphereState('speaking');
          typer = createTyper();
        }
        if (event.type === 'delta') typer.append(event.text);
        else result = event;
      }
    }
    if (!result) throw new Error('Cevap tamamlanmadı');

    typer.setText(result.answer);   // kesin son hâl
    store.setSources(result.sources ?? []);
    await typer.finish();
    setTimeout(() => store.setSphereState('idle'), IDLE_TIMEOUT_MS);
  } catch (err) {
    console.error('Chat isteği başarısız:', err);
    typer?.fail();
    await thinkingDone;
    const t = translations[store.language];
    const text = err.status === 429 ? t.chatRateLimited : t.chatError;
    store.addMessage({ id: newId(), role: 'assistant', text, displayText: text, isError: true });
    store.setSphereState('idle');
  }
}

/** SSE gövdesindeki "data: {...}" satırlarını sırayla çözer. */
async function* readEvents(body) {
  const reader = body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = '';
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    buffer += value;
    const frames = buffer.split('\n\n');
    buffer = frames.pop();
    for (const frame of frames) {
      if (frame.startsWith('data: ')) yield JSON.parse(frame.slice(6));
    }
  }
}

/**
 * Yeni bir asistan mesajı açar ve gelen metni typing efektiyle yazar. Metin yazma hızından çabuk
 * gelirse adım büyür; böylece uzun cevap da birkaç saniyede ekrana yetişir.
 */
function createTyper() {
  const id = newId();
  let target = '';
  let shown = 0;
  let onIdle = null;
  useStore.getState().addMessage({ id, role: 'assistant', text: '', displayText: '' });

  const timer = setInterval(() => {
    if (shown < target.length) {
      shown += Math.max(1, Math.ceil((target.length - shown) / TYPING_CATCHUP_STEPS));
      useStore.getState().updateMessage(id, { displayText: target.slice(0, shown) });
    } else if (onIdle) {
      clearInterval(timer);
      onIdle();
    }
  }, TYPING_SPEED_MS);

  const setText = (text) => {
    // Ekrandaki kısım yeni metinle uyuşmuyorsa baştan yaz
    if (!text.startsWith(target.slice(0, shown))) shown = 0;
    target = text;
    useStore.getState().updateMessage(id, { text, displayText: text.slice(0, shown) });
  };

  return {
    setText,
    append: (text) => setText(target + text),
    finish: () => new Promise((resolve) => { onIdle = resolve; }),
    /** Yarım kalan cevap ekranda kalır ama sonraki soruların geçmişine girmez. */
    fail: () => {
      clearInterval(timer);
      useStore.getState().updateMessage(id, { displayText: target, isError: true });
    },
  };
}
