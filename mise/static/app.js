/* 備膳智腦（Mise）— 香港餐飲智能營運中樞前端控制器（分店獨立登入與創辦人隔離） */

const state = {
  user: null,
  authMode: "owner",
  portalSlug: null,
  portalInfo: null,
  demoDirectory: null,

  view: "agent",
  opsTab: "inventory",
  approvalFilter: "pending",
  activeSlug: null,
  founderData: null,
  workspace: null,
  playbooks: [],
  selectedRunId: null,
  shiftComposer: {
    open: false,
    date: "",
    role: "樓面侍應",
    daypart: "晚市",
    start_time: "16:30",
    end_time: "23:00",
    staff_member_id: "",
    notes: "",
  },
  onboardModalOpen: false,
  closingModalViaHistory: false,
  rosterMobileDay: "",
  rosterMobileMode: "day", // "day" | "matrix" (used on mobile <= 768px)
  selectedRunOverride: null,
  health: null,
  staffEditor: {
    open: false,
    mode: "create", // "create" | "edit"
    id: null,
    name: "",
    role: "樓面侍應",
    hourly_rate: 75,
    max_weekly_hours: 40,
    phone: "",
  },
  allRuns: {
    items: [],
    total: 0,
    page: 1,
    pageSize: 15,
    filter: "all", // "all" | "playbook" | "chat"
    query: "",
    requestSeq: 0,
    loading: false,
  },
  drawerOpen: false,
  closingDrawerViaHistory: false,
  mobileQuickSheetOpen: false,
  agentBusy: false,
  pendingChatTurn: null,
  voice: {
    active: false,
    mode: null, // "speech" | "recorder"
    lang: "zh-HK", // "zh-HK" | "zh-CN" | "en-US"
    targetInputId: null,
    baseText: "",
    recognition: null,
    mediaRecorder: null,
    chunks: [],
    stream: null,
  },
};

const $ = (id) => document.getElementById(id);

const LABELS = {
  autonomy: {
    advisory: "顧問模式",
    copilot: "副駕駛模式",
    autopilot_bounded: "限額託管",
  },
  health: {
    healthy: "健康",
    attention: "需關注",
    critical: "成本預警",
  },
  approvalStatus: {
    pending: "待批核",
    executed: "已執行",
    approved: "已批准",
    rejected: "已駁回",
  },
  domain: {
    inventory: "供應商庫存",
    analytics: "營業與毛利",
    scheduling: "更表與人工",
    guests: "口碑與客群",
    policy: "風控護欄",
    platform: "平台管理",
    operations: "日常營運",
  },
  policyDecision: {
    allow: "自動放行",
    require_approval: "送審攔截",
    deny: "已拒絕",
    error: "執行異常",
  },
  quadrant: {
    Star: "明星菜",
    Plowhorse: "人氣薄利菜",
    Puzzle: "高利潛力菜",
    Dog: "滯銷菜式",
  },
  shiftStatus: {
    scheduled: "已編更",
    covered: "已補位",
    callout: "員工請假",
    open_gap: "待補欠人",
  },
  reviewStatus: {
    unanswered: "未回覆",
    pending: "審批中",
    published: "已公開回覆",
  },
  poStatus: {
    submitted: "已發送供應商",
    delivered: "已驗收送達",
    cancelled: "已取消",
  },
  resStatus: {
    confirmed: "已確認",
    seated: "已入座",
    cancelled: "已取消",
  },
  pos: {
    eats365_mock: "Eats365 POS",
    ichef_mock: "iCHEF POS",
    gpos_mock: "GPOS 餐飲系統",
    dimpos_mock: "DimPOS 餐飲系統",
  },
  provider: {
    demo: "零密鑰香港演示引擎",
    anthropic: "Claude",
    openai: "OpenAI",
    gemini: "Gemini",
    deepseek: "DeepSeek",
    qwen: "通義千問",
  },
  playbookName: {
    morning_prep_brief: "開市備貨與更表簡報",
    nightly_closeout_pnl: "收市埋數與核心成本覆盤",
    weekly_menu_engineering: "每週餐牌毛利矩陣優化",
    guest_reputation_sweep: "OpenRice / Google 口碑巡檢",
  },
};

function labelOf(group, key, fallback = null) {
  return LABELS[group]?.[key] || fallback || key || "—";
}

function fmtMoney(v) {
  const n = Number(v || 0);
  return "HK$" + n.toLocaleString("zh-HK", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function fmtMoneyInt(v) {
  const n = Number(v || 0);
  return "HK$" + Math.round(n).toLocaleString("zh-HK");
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function renderMarkdownLite(md) {
  const lines = String(md || "").split("\n");
  let html = "";
  let inList = false;
  const formatInline = (s) =>
    escapeHtml(s)
      .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
      .replace(/_(.+?)_/g, "<em>$1</em>")
      .replace(/`(.+?)`/g, "<code>$1</code>");

  for (const raw of lines) {
    const line = raw.trim();
    if (!line) {
      if (inList) {
        html += "</ul>";
        inList = false;
      }
      continue;
    }
    if (line.startsWith("### ")) {
      if (inList) {
        html += "</ul>";
        inList = false;
      }
      html += `<h3>${formatInline(line.slice(4))}</h3>`;
    } else if (line.startsWith("- ")) {
      if (!inList) {
        html += "<ul>";
        inList = true;
      }
      html += `<li>${formatInline(line.slice(2))}</li>`;
    } else {
      if (inList) {
        html += "</ul>";
        inList = false;
      }
      html += `<p>${formatInline(line)}</p>`;
    }
  }
  if (inList) html += "</ul>";
  return html;
}

let toastTimer = null;
function showToast(msg) {
  const el = $("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.add("hidden"), 3800);
}

async function api(path, options = {}) {
  const resp = await fetch(path, {
    credentials: "same-origin",
    cache: "no-store",
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    const err = new Error(data.detail || `請求失敗（${resp.status}）`);
    err.status = resp.status;
    throw err;
  }
  return data;
}

/* --------------------------------------------------------------------------
 * 路由解析與入口控制
 * -------------------------------------------------------------------------- */

function parseRoute() {
  const path = window.location.pathname.replace(/\/+$/, "") || "/";
  if (path === "/founder/login") return { screen: "auth", authMode: "founder", slug: null };
  if (path === "/founder") return { screen: "founder", authMode: "founder", slug: null };
  const ownerLoginMatch = path.match(/^\/r\/([^/]+)\/login$/);
  if (ownerLoginMatch) return { screen: "auth", authMode: "owner", slug: ownerLoginMatch[1] };
  const ownerAppMatch = path.match(/^\/r\/([^/]+)$/);
  if (ownerAppMatch) return { screen: "owner", authMode: "owner", slug: ownerAppMatch[1] };
  if (path === "/login") return { screen: "auth", authMode: "owner", slug: null };
  return { screen: "root", authMode: "owner", slug: null };
}

function navigateTo(path, replace = false) {
  if (window.location.pathname !== path) {
    if (replace) window.history.replaceState({}, "", path);
    else window.history.pushState({}, "", path);
  }
}

function hideOnboardModalDom() {
  state.onboardModalOpen = false;
  const modal = $("onboard-modal");
  if (modal) modal.classList.add("hidden");
  document.body.classList.remove("modal-open");
}

function openOnboardModal() {
  if (state.onboardModalOpen) return;
  state.onboardModalOpen = true;
  const modal = $("onboard-modal");
  if (modal) {
    modal.classList.remove("hidden");
    modal.scrollTop = 0;
    const card = modal.querySelector(".modal-card");
    if (card) card.scrollTop = 0;
  }
  document.body.classList.add("modal-open");
  if (window.history.state?.modal !== "onboard") {
    const nextState = { ...(window.history.state || {}), modal: "onboard" };
    window.history.pushState(nextState, "", window.location.pathname + window.location.search);
  }
}

function closeOnboardModal() {
  const hadHistoryEntry = window.history.state?.modal === "onboard";
  hideOnboardModalDom();
  if (hadHistoryEntry) {
    state.closingModalViaHistory = true;
    window.history.back();
  }
}

/* --------------------------------------------------------------------------
 * 手機滑出導覽抽屜、快捷劇本面板與語音輸入控制器
 * -------------------------------------------------------------------------- */

function hideMobileDrawerDom() {
  state.drawerOpen = false;
  document.body.classList.remove("drawer-open");
  $("mobile-drawer-backdrop")?.classList.add("hidden");
  $("btn-mobile-menu")?.setAttribute("aria-expanded", "false");
}

function openMobileDrawer() {
  if (state.drawerOpen) return;
  setMobileQuickSheet(false);
  state.drawerOpen = true;
  $("mobile-drawer-backdrop")?.classList.remove("hidden");
  document.body.classList.add("drawer-open");
  $("btn-mobile-menu")?.setAttribute("aria-expanded", "true");
  if (window.history.state?.drawer !== "nav") {
    const nextState = { ...(window.history.state || {}), drawer: "nav" };
    window.history.pushState(nextState, "", window.location.pathname + window.location.search);
  }
}

function closeMobileDrawer() {
  const hadHistoryEntry = window.history.state?.drawer === "nav";
  hideMobileDrawerDom();
  if (hadHistoryEntry) {
    state.closingDrawerViaHistory = true;
    window.history.back();
  }
}

function setMobileQuickSheet(open) {
  state.mobileQuickSheetOpen = Boolean(open);
  const sheet = $("mobile-quick-sheet");
  const btn = $("btn-mobile-quick-sheet");
  if (sheet) sheet.classList.toggle("hidden", !state.mobileQuickSheetOpen);
  if (btn) {
    btn.classList.toggle("active", state.mobileQuickSheetOpen);
    btn.setAttribute("aria-expanded", state.mobileQuickSheetOpen ? "true" : "false");
  }
}

function resizeMobileChatInput() {
  const el = $("mobile-chat-input");
  if (!el) return;
  el.style.height = "auto";
  el.style.height = `${Math.min(el.scrollHeight, 118)}px`;
  syncMobileSendButton();
}

function syncMobileSendButton() {
  const sendBtn = $("btn-mobile-send");
  const input = $("mobile-chat-input");
  if (!sendBtn || !input) return;
  sendBtn.disabled = state.agentBusy || !input.value.trim();
}

const VOICE_LANGS = [
  { code: "zh-HK", short: "粵", label: "粵語" },
  { code: "zh-CN", short: "普", label: "普通話" },
  { code: "en-US", short: "EN", label: "English" },
];

function getVoiceLangInfo(code = state.voice.lang) {
  return VOICE_LANGS.find((l) => l.code === code) || VOICE_LANGS[0];
}

function cycleVoiceLang() {
  const idx = VOICE_LANGS.findIndex((l) => l.code === state.voice.lang);
  const next = VOICE_LANGS[(idx + 1) % VOICE_LANGS.length];
  state.voice.lang = next.code;
  updateVoiceUi();
  showToast(`語音識別語言已切換為「${next.label}」。`);
  if (state.voice.active) {
    const targetId = state.voice.targetInputId || "mobile-chat-input";
    stopVoiceInput({ silent: true });
    toggleVoiceInput(targetId);
  }
}

function updateVoiceUi() {
  const langInfo = getVoiceLangInfo();
  const langBtn = $("btn-mobile-voice-lang");
  if (langBtn) {
    langBtn.textContent = langInfo.short;
    langBtn.title = `語音語言：${langInfo.label}（點擊切換）`;
  }
  const mobileMic = $("btn-mobile-voice");
  const desktopMic = $("btn-desktop-voice");
  const desktopLabel = $("desktop-voice-label");
  const voiceBar = $("mobile-voice-bar");
  const voiceStatus = $("mobile-voice-status");

  const mobileActive = state.voice.active && state.voice.targetInputId === "mobile-chat-input";
  const desktopActive = state.voice.active && state.voice.targetInputId === "agent-prompt-input";

  if (mobileMic) mobileMic.classList.toggle("is-recording", mobileActive);
  if (desktopMic) desktopMic.classList.toggle("is-recording", desktopActive);
  if (desktopLabel) desktopLabel.textContent = desktopActive ? "聆聽中…" : "語音";
  if (voiceBar) voiceBar.classList.toggle("hidden", !mobileActive);
  if (voiceStatus) {
    voiceStatus.textContent =
      state.voice.mode === "recorder"
        ? `正在錄音（${langInfo.label}）…完成後點擊停止`
        : `正在聆聽（${langInfo.label}）…`;
  }
}

function applyVoiceTranscript(targetInputId, baseText, spokenText) {
  const input = $(targetInputId);
  if (!input) return;
  const cleanBase = String(baseText || "").trim();
  const cleanSpoken = String(spokenText || "").trim();
  if (!cleanSpoken) return;
  const joiner = cleanBase && /[a-zA-Z0-9]$/.test(cleanBase) && /^[a-zA-Z0-9]/.test(cleanSpoken) ? " " : "";
  input.value = cleanBase ? `${cleanBase}${joiner}${cleanSpoken}` : cleanSpoken;
  if (targetInputId === "mobile-chat-input") {
    resizeMobileChatInput();
  }
}

function stopVoiceInput({ silent = false } = {}) {
  if (state.voice.recognition) {
    try {
      state.voice.recognition.onresult = null;
      state.voice.recognition.onerror = null;
      state.voice.recognition.onend = null;
      state.voice.recognition.stop();
    } catch {
      // ignore
    }
    state.voice.recognition = null;
  }
  if (state.voice.mediaRecorder && state.voice.mediaRecorder.state !== "inactive") {
    try {
      if (silent) {
        state.voice.mediaRecorder.onstop = null;
      }
      state.voice.mediaRecorder.stop();
    } catch {
      // ignore
    }
  }
  if (silent && state.voice.stream) {
    state.voice.stream.getTracks().forEach((t) => t.stop());
    state.voice.stream = null;
    state.voice.mediaRecorder = null;
    state.voice.chunks = [];
  }
  state.voice.active = false;
  state.voice.mode = null;
  state.voice.targetInputId = null;
  updateVoiceUi();
}

function blobToBase64(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onloadend = () => {
      const res = String(reader.result || "");
      const idx = res.indexOf(",");
      resolve(idx >= 0 ? res.slice(idx + 1) : res);
    };
    reader.onerror = () => reject(new Error("音訊讀取失敗"));
    reader.readAsDataURL(blob);
  });
}

async function startFallbackAudioRecording(targetInputId) {
  if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
    showToast("此瀏覽器暫不支援內置語音識別，您可直接使用手機鍵盤的咪高峰語音輸入。");
    return;
  }
  if (!state.health?.voice_transcription_available) {
    showToast("此瀏覽器暫不支援 Web Speech 語音識別，您可直接點擊手機鍵盤咪高峰講廣東話。");
    return;
  }
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    const preferredTypes = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg"];
    const mimeType = preferredTypes.find((t) => MediaRecorder.isTypeSupported?.(t)) || "";
    const recorder = mimeType ? new MediaRecorder(stream, { mimeType }) : new MediaRecorder(stream);
    const chunks = [];
    const baseText = $(targetInputId)?.value || "";
    const lang = state.voice.lang;

    state.voice.active = true;
    state.voice.mode = "recorder";
    state.voice.targetInputId = targetInputId;
    state.voice.baseText = baseText;
    state.voice.stream = stream;
    state.voice.mediaRecorder = recorder;
    state.voice.chunks = chunks;
    updateVoiceUi();

    recorder.ondataavailable = (ev) => {
      if (ev.data && ev.data.size > 0) chunks.push(ev.data);
    };
    recorder.onstop = async () => {
      stream.getTracks().forEach((t) => t.stop());
      state.voice.stream = null;
      state.voice.mediaRecorder = null;
      state.voice.active = false;
      state.voice.mode = null;
      state.voice.targetInputId = null;
      updateVoiceUi();

      if (!chunks.length || !state.activeSlug) return;
      const finalMime = recorder.mimeType || mimeType || "audio/webm";
      const blob = new Blob(chunks, { type: finalMime });
      showToast("正在轉錄語音指令…");
      try {
        const audioBase64 = await blobToBase64(blob);
        const res = await api(`/api/tenants/${state.activeSlug}/agent/transcribe`, {
          method: "POST",
          body: JSON.stringify({ audio_base64: audioBase64, mime_type: finalMime, language: lang }),
        });
        if (res.transcript) {
          applyVoiceTranscript(targetInputId, baseText, res.transcript);
          $(targetInputId)?.focus();
          showToast("語音轉錄完成，可直接確認並發送。");
        } else {
          showToast("未能辨識語音內容，請再試一次。");
        }
      } catch (err) {
        showToast(`語音轉錄失敗：${err.message}`);
      }
    };
    recorder.start();
  } catch (err) {
    stopVoiceInput({ silent: true });
    showToast(err?.name === "NotAllowedError" ? "請允許瀏覽器存取咪高峰權限以使用語音輸入。" : `無法開啟咪高峰：${err.message}`);
  }
}

async function toggleVoiceInput(targetInputId) {
  if (state.voice.active) {
    if (state.voice.mode === "recorder" && state.voice.mediaRecorder?.state === "recording") {
      // Trigger onstop transcription
      stopVoiceInput({ silent: false });
      return;
    }
    const sameTarget = state.voice.targetInputId === targetInputId;
    stopVoiceInput({ silent: true });
    if (sameTarget) return;
  }

  const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SpeechRec) {
    await startFallbackAudioRecording(targetInputId);
    return;
  }

  const input = $(targetInputId);
  const baseText = input ? input.value : "";
  const recognition = new SpeechRec();
  recognition.lang = state.voice.lang;
  recognition.interimResults = true;
  recognition.continuous = false;
  recognition.maxAlternatives = 1;

  state.voice.active = true;
  state.voice.mode = "speech";
  state.voice.targetInputId = targetInputId;
  state.voice.baseText = baseText;
  state.voice.recognition = recognition;
  updateVoiceUi();

  recognition.onresult = (event) => {
    let combined = "";
    for (let i = 0; i < event.results.length; i += 1) {
      combined += event.results[i][0]?.transcript || "";
    }
    applyVoiceTranscript(targetInputId, baseText, combined);
  };

  recognition.onerror = (event) => {
    const code = event?.error || "";
    stopVoiceInput({ silent: true });
    if (code === "not-allowed" || code === "service-not-allowed") {
      showToast("請允許瀏覽器存取咪高峰權限以使用語音輸入。");
    } else if (code === "no-speech") {
      showToast("未偵測到語音，請再按咪高峰說話。");
    } else if (code !== "aborted") {
      showToast(`語音識別暫時無法使用（${code || "錯誤"}），請重試或使用鍵盤語音。`);
    }
  };

  recognition.onend = () => {
    if (state.voice.recognition === recognition) {
      state.voice.active = false;
      state.voice.mode = null;
      state.voice.targetInputId = null;
      state.voice.recognition = null;
      updateVoiceUi();
      $(targetInputId)?.focus();
    }
  };

  try {
    recognition.start();
  } catch (err) {
    stopVoiceInput({ silent: true });
    showToast(`無法啟動語音識別：${err.message}`);
  }
}

/* --------------------------------------------------------------------------
 * 啟動與認證流程
 * -------------------------------------------------------------------------- */

async function init() {
  bindEvents();
  updateVoiceUi();
  if (window.history.state?.modal === "onboard" || window.history.state?.drawer === "nav") {
    const cleaned = { ...(window.history.state || {}) };
    delete cleaned.modal;
    delete cleaned.drawer;
    window.history.replaceState(cleaned, "", window.location.pathname + window.location.search);
  }
  window.addEventListener("popstate", () => {
    if (state.closingModalViaHistory) {
      state.closingModalViaHistory = false;
      hideOnboardModalDom();
      return;
    }
    if (state.closingDrawerViaHistory) {
      state.closingDrawerViaHistory = false;
      hideMobileDrawerDom();
      return;
    }
    if (state.onboardModalOpen) {
      hideOnboardModalDom();
      return;
    }
    if (state.drawerOpen) {
      hideMobileDrawerDom();
      return;
    }
    hideOnboardModalDom();
    hideMobileDrawerDom();
    bootstrapForCurrentRoute();
  });
  window.addEventListener("pageshow", () => {
    if (window.history.state?.modal !== "onboard") {
      hideOnboardModalDom();
    }
    if (window.history.state?.drawer !== "nav") {
      hideMobileDrawerDom();
    }
  });
  await bootstrapForCurrentRoute();
}

async function bootstrapForCurrentRoute() {
  hideOnboardModalDom();
  const route = parseRoute();
  try {
    const me = await api("/api/auth/me");
    state.user = me.authenticated ? me.user : null;

    if (route.screen === "auth") {
      if (state.user) {
        if (route.authMode === "founder" && state.user.role === "founder") {
          navigateTo("/founder", true);
          await enterAuthenticatedApp();
          return;
        }
        if (route.authMode === "owner" && state.user.role === "owner" && (!route.slug || route.slug === state.user.tenant_slug)) {
          navigateTo(`/r/${state.user.tenant_slug}`, true);
          await enterAuthenticatedApp();
          return;
        }
      }
      await showAuthScreen(route.authMode, route.slug);
      return;
    }

    if (!state.user) {
      if (route.screen === "founder") {
        navigateTo("/founder/login", true);
        await showAuthScreen("founder", null);
      } else if (route.screen === "owner" && route.slug) {
        navigateTo(`/r/${route.slug}/login`, true);
        await showAuthScreen("owner", route.slug);
      } else {
        navigateTo("/login", true);
        await showAuthScreen("owner", null);
      }
      return;
    }

    if (state.user.role === "owner") {
      const targetPath = `/r/${state.user.tenant_slug}`;
      if (route.screen === "founder" || (route.screen === "owner" && route.slug !== state.user.tenant_slug)) {
        showToast("已自動返回您的專屬餐廳看板——老闆只可查閱本人所屬餐廳。");
      }
      navigateTo(targetPath, true);
      await enterAuthenticatedApp();
      return;
    }

    if (route.screen === "owner" && route.slug) {
      await enterAuthenticatedApp(route.slug);
    } else {
      navigateTo("/founder", true);
      await enterAuthenticatedApp(null);
    }
  } catch (err) {
    showToast(`初始化異常：${err.message}`);
  }
}

async function showAuthScreen(mode, slug) {
  state.authMode = mode;
  state.portalSlug = slug;
  state.portalInfo = null;

  $("app-shell").classList.add("hidden");
  $("auth-screen").classList.remove("hidden");
  $("auth-error").classList.add("hidden");

  if (slug) {
    try {
      state.portalInfo = await api(`/api/auth/portal/${encodeURIComponent(slug)}`);
    } catch {
      state.portalSlug = null;
      state.portalInfo = null;
      $("auth-error").textContent = `找不到餐廳入口「${slug}」。`;
      $("auth-error").classList.remove("hidden");
    }
  }

  renderAuthScreen();
  await loadDemoDirectory();
}

function renderAuthScreen() {
  const isFounder = state.authMode === "founder";
  const isBrandedRestaurant = Boolean(state.portalInfo);

  $("auth-portal-tabs").classList.toggle("hidden", isBrandedRestaurant);
  $("tab-owner-login").classList.toggle("active", !isFounder);
  $("tab-founder-login").classList.toggle("active", isFounder);

  if (isBrandedRestaurant) {
    $("auth-portal-kicker").textContent = "餐廳獨立私密登入入口";
    $("auth-title").textContent = `${state.portalInfo.name} · 老闆登入`;
    $("auth-subtitle").textContent = "請使用本餐廳老闆帳號登入，進入專屬營運看板、開市簡報與審批隊列。";
    $("auth-restaurant-banner").classList.remove("hidden");
    $("auth-restaurant-name").textContent = state.portalInfo.name;
    $("auth-restaurant-meta").textContent = `${state.portalInfo.concept} · ${state.portalInfo.city}`;
    $("login-email").placeholder = "請輸入您的餐廳老闆電郵";
    $("btn-login-submit").textContent = `登入「${state.portalInfo.name}」`;
    $("auth-alt-portal-link").href = "/founder/login";
    $("auth-alt-portal-link").textContent = "前往創辦人控制台登入 →";
  } else if (isFounder) {
    $("auth-portal-kicker").textContent = "一人公司總控平台";
    $("auth-title").textContent = "創辦人控制台登入";
    $("auth-subtitle").textContent = "僅限平台創辦人登入，用於管理 10–25 間香港獨立餐廳客戶、算力成本及全線巡檢。";
    $("auth-restaurant-banner").classList.add("hidden");
    $("login-email").placeholder = "founder@beishan.hk";
    $("btn-login-submit").textContent = "進入創辦人控制台";
    $("auth-alt-portal-link").href = "/login";
    $("auth-alt-portal-link").textContent = "← 返回餐廳老闆登入";
  } else {
    $("auth-portal-kicker").textContent = "香港餐飲智能營運中樞";
    $("auth-title").textContent = "餐廳老闆專屬登入";
    $("auth-subtitle").textContent = "使用餐廳老闆帳號登入，只可查閱及管理您本人餐廳的營運數據與審批隊列。";
    $("auth-restaurant-banner").classList.add("hidden");
    $("login-email").placeholder = "owner@restaurant.hk";
    $("btn-login-submit").textContent = "登入我的餐廳看板";
    $("auth-alt-portal-link").href = "/founder/login";
    $("auth-alt-portal-link").textContent = "前往創辦人控制台登入 →";
  }
}

async function loadDemoDirectory() {
  if (state.demoDirectory) {
    $("demo-directory-card").classList.remove("hidden");
    return;
  }
  try {
    state.demoDirectory = await api("/api/auth/demo-directory");
    $("demo-directory-card").classList.remove("hidden");
    $("demo-founder-email").textContent = `${state.demoDirectory.founder.email} · 密碼: ${state.demoDirectory.founder.password}`;

    const founderPortalLink = document.querySelector('#demo-directory-card a[href="/founder/login"]');
    if (founderPortalLink && !founderPortalLink.dataset.bound) {
      founderPortalLink.dataset.bound = "1";
      founderPortalLink.addEventListener("click", async (e) => {
        e.preventDefault();
        navigateTo("/founder/login");
        await showAuthScreen("founder", null);
      });
    }

    const listEl = $("demo-restaurants-list");
    listEl.innerHTML = (state.demoDirectory.restaurants || [])
      .map(
        (r) => `
        <div class="demo-account-row">
          <div>
            <strong>${escapeHtml(r.name)}</strong>
            <div class="mono muted-text" style="font-size:11px;">${escapeHtml(r.owner_name)} · ${escapeHtml(r.owner_email)}</div>
          </div>
          <div class="demo-row-actions">
            <a href="${escapeHtml(r.login_url)}" class="text-link" data-owner-portal="${escapeHtml(r.slug)}">登入頁</a>
            <button type="button" class="btn btn-secondary btn-sm" data-fill-owner="${escapeHtml(r.slug)}" data-fill-email="${escapeHtml(r.owner_email)}">填入</button>
          </div>
        </div>`
      )
      .join("");

    listEl.querySelectorAll("[data-fill-owner]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const slug = btn.dataset.fillOwner;
        const email = btn.dataset.fillEmail;
        if (state.portalSlug !== slug || state.authMode !== "owner") {
          navigateTo(`/r/${slug}/login`);
          await showAuthScreen("owner", slug);
        }
        $("login-email").value = email;
        $("login-password").value = state.demoDirectory.default_owner_password;
      });
    });

    listEl.querySelectorAll("[data-owner-portal]").forEach((link) => {
      link.addEventListener("click", async (e) => {
        e.preventDefault();
        const slug = link.dataset.ownerPortal;
        navigateTo(`/r/${slug}/login`);
        await showAuthScreen("owner", slug);
      });
    });
  } catch {
    $("demo-directory-card").classList.add("hidden");
  }
}

function resetWorkspaceUiState({ clearDom = false } = {}) {
  // Stop active voice recording & close mobile drawer / quick sheet
  stopVoiceInput({ silent: true });
  hideMobileDrawerDom();
  setMobileQuickSheet(false);

  // Collapse <details> panels (e.g. 近期執行記錄 & any expanded tool traces)
  const recentPanel = $("recent-runs-panel");
  if (recentPanel) {
    recentPanel.open = false;
    recentPanel.removeAttribute("open");
  }
  document.querySelectorAll("#app-shell details[open]").forEach((d) => {
    d.open = false;
    d.removeAttribute("open");
  });

  // Reset modal & banners
  hideOnboardModalDom();
  const onboardForm = $("onboard-form");
  if (onboardForm) onboardForm.reset();
  const fleetBanner = $("fleet-banner");
  if (fleetBanner) {
    fleetBanner.textContent = "";
    fleetBanner.classList.add("hidden");
  }
  const policyMsg = $("policy-save-msg");
  if (policyMsg) policyMsg.textContent = "";

  // Reset unsent prompt, mobile chat input & runs search inputs
  const promptInput = $("agent-prompt-input");
  if (promptInput) promptInput.value = "";
  const mobileChatInput = $("mobile-chat-input");
  if (mobileChatInput) {
    mobileChatInput.value = "";
    mobileChatInput.style.height = "auto";
  }
  const runsSearchInput = $("all-runs-search-input");
  if (runsSearchInput) runsSearchInput.value = "";
  $("btn-runs-search-clear")?.classList.add("hidden");

  // Reset ephemeral JS UI states
  state.opsTab = "inventory";
  state.approvalFilter = "pending";
  state.selectedRunId = null;
  state.selectedRunOverride = null;
  state.pendingChatTurn = null;
  state.agentBusy = false;
  state.rosterMobileDay = "";
  state.rosterMobileMode = "day";
  state.shiftComposer = {
    open: false,
    date: "",
    role: "樓面侍應",
    daypart: "晚市",
    start_time: "16:30",
    end_time: "23:00",
    staff_member_id: "",
    notes: "",
  };
  state.staffEditor = {
    open: false,
    mode: "create",
    id: null,
    name: "",
    role: "樓面侍應",
    hourly_rate: 75,
    max_weekly_hours: 40,
    phone: "",
  };
  state.allRuns = {
    items: [],
    total: 0,
    page: 1,
    pageSize: 15,
    filter: "all",
    query: "",
    requestSeq: (state.allRuns?.requestSeq || 0) + 1,
    loading: false,
  };
  syncMobileSendButton();

  // Sync tab & filter pill active classes back to clean defaults
  document.querySelectorAll(".subtab-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.opsTab === "inventory");
  });
  document.querySelectorAll(".ops-pane").forEach((p) => {
    p.classList.toggle("hidden", p.id !== "ops-inventory");
  });
  document.querySelectorAll("[data-approval-filter]").forEach((b) => {
    b.classList.toggle("active", b.dataset.approvalFilter === "pending");
  });
  document.querySelectorAll(".runs-filter").forEach((b) => {
    b.classList.toggle("active", b.dataset.runsFilter === "all");
  });

  // Clear previously rendered tenant content on logout so zero stale data lingers
  if (clearDom) {
    document.body.classList.remove("mobile-chat-active", "mobile-ops-active");
    [
      "mobile-chat-thread",
      "mobile-playbook-cards",
      "mobile-quick-chips",
      "active-run-output",
      "active-run-override",
      "active-run-actions",
      "active-run-trace",
      "sidebar-approvals-list",
      "recent-runs-list",
      "all-runs-list",
      "approvals-list",
      "ops-inventory",
      "ops-analytics",
      "ops-scheduling",
      "ops-guests",
      "audit-log-list",
      "founder-kpi-strip",
      "founder-tenants-tbody",
    ].forEach((id) => {
      const el = $(id);
      if (el) el.innerHTML = "";
    });
    $("active-run-override")?.classList.add("hidden");
    $("active-run-actions")?.classList.add("hidden");
    $("active-run-trace")?.classList.add("hidden");
    $("all-runs-pagination")?.classList.add("hidden");
  }

  window.scrollTo({ top: 0, behavior: "auto" });
}

async function enterAuthenticatedApp(inspectSlug = null) {
  resetWorkspaceUiState();
  $("auth-screen").classList.add("hidden");
  $("app-shell").classList.remove("hidden");

  const isFounder = state.user.role === "founder";

  $("sidebar-role-subtitle").textContent = isFounder ? "創辦人總控台" : "餐廳專屬工作台";
  $("signed-in-name").textContent = state.user.full_name;
  $("signed-in-email").textContent = `${state.user.email}（${isFounder ? "創辦人" : "老闆"}）`;

  $("owner-identity-card").classList.toggle("hidden", isFounder);
  $("founder-switcher-box").classList.toggle("hidden", !isFounder);
  $("founder-nav-group").classList.toggle("hidden", !isFounder);
  $("btn-open-onboard").classList.toggle("hidden", !isFounder);
  $("pol-budget").disabled = !isFounder;

  const [health, pbData] = await Promise.all([api("/api/health"), api("/api/playbooks")]);
  state.health = health;
  state.playbooks = pbData.playbooks || [];
  renderPlaybookButtons();

  const resolvedModel = health.llm_models?.[health.resolved_llm_provider];
  $("runtime-status-text").textContent =
    health.resolved_llm_provider === "demo"
      ? `引擎：${labelOf("provider", "demo")}`
      : `實戰模型：${labelOf("provider", health.resolved_llm_provider)}${resolvedModel ? ` (${resolvedModel})` : ""}`;
  $("runtime-backend-text").textContent = isFounder
    ? `${health.database_backend.toUpperCase()} · ${health.tenant_count}/25 合作餐廳`
    : `${health.database_backend.toUpperCase()} · 獨立私密資料`;

  if (isFounder) {
    await refreshFounder();
    if (inspectSlug) {
      state.activeSlug = inspectSlug;
      $("tenant-select").value = inspectSlug;
      await loadWorkspace(inspectSlug);
      switchView("agent");
    } else {
      if (state.founderData?.tenants?.length) {
        state.activeSlug = state.founderData.tenants[0].slug;
        $("tenant-select").value = state.activeSlug;
      }
      switchView("founder");
    }
  } else {
    state.founderData = null;
    state.activeSlug = state.user.tenant_slug;
    $("founder-inspect-banner").classList.add("hidden");
    await loadWorkspace(state.activeSlug);
    switchView("agent");
  }
}

/* --------------------------------------------------------------------------
 * 資料載入
 * -------------------------------------------------------------------------- */

async function refreshFounder() {
  if (state.user?.role !== "founder") return;
  state.founderData = await api("/api/founder/overview");
  renderTenantSelector();
  renderFounderView();
}

async function loadWorkspace(slug) {
  state.activeSlug = slug;
  state.workspace = await api(`/api/tenants/${slug}/workspace`);
  const runs = state.workspace.runs || [];
  state.selectedRunId = runs.length > 0 ? runs[0].id : null;
  state.selectedRunOverride = null;
  renderAllOwnerViews();
}

/* --------------------------------------------------------------------------
 * 視圖切換與事件綁定
 * -------------------------------------------------------------------------- */

function updateMobileChrome() {
  const viewName = state.view;
  const tenant = state.workspace?.tenant;
  const pendingCount = (state.workspace?.approvals || []).filter((a) => a.status === "pending").length;
  const modeLabel = tenant ? labelOf("autonomy", tenant.autonomy_mode) : "";

  document.body.classList.toggle("mobile-chat-active", viewName === "agent");
  document.body.classList.toggle("mobile-ops-active", viewName === "operations");

  const titleEl = $("mobile-topbar-title");
  const subEl = $("mobile-topbar-sub");
  if (titleEl && subEl) {
    if (viewName === "founder") {
      titleEl.textContent = "創辦人總控台";
      subEl.textContent = "10–25 間香港合作餐廳";
    } else if (viewName === "agent") {
      titleEl.textContent = tenant ? tenant.name : "備膳智腦";
      subEl.textContent = modeLabel ? `備膳智腦 · ${modeLabel}` : "AI 營運助手";
    } else {
      const viewTitles = {
        approvals: "老闆審批隊列",
        operations: "四大業務中心",
        runs: "全部執行記錄",
        policy: "風控護欄與審計",
      };
      titleEl.textContent = viewTitles[viewName] || "備膳智腦";
      subEl.textContent = tenant ? tenant.name : "";
    }
  }

  $("mobile-menu-dot")?.classList.toggle("hidden", pendingCount === 0);

  const aprBtn = $("btn-mobile-approvals-shortcut");
  if (aprBtn) {
    aprBtn.textContent = `待批 ${pendingCount}`;
    aprBtn.classList.toggle("hidden", !(viewName === "agent" && pendingCount > 0));
  }

  const backChatBtn = $("btn-mobile-back-chat");
  if (backChatBtn) {
    backChatBtn.classList.toggle("hidden", viewName === "agent" || !state.workspace);
  }
}

function switchView(viewName) {
  if (viewName === "founder" && state.user?.role !== "founder") return;
  hideOnboardModalDom();
  if (state.drawerOpen) closeMobileDrawer();
  setMobileQuickSheet(false);
  state.view = viewName;
  document.querySelectorAll(".nav-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.view === viewName);
  });
  document.querySelectorAll(".view-panel").forEach((p) => p.classList.add("hidden"));
  $(`view-${viewName}`).classList.remove("hidden");

  const isFounderView = viewName === "founder";
  const isFounderInspecting = state.user?.role === "founder" && !isFounderView;

  $("owner-kpi-strip").classList.toggle("hidden", isFounderView);
  $("btn-quick-morning").classList.toggle("hidden", isFounderView);
  $("founder-inspect-banner").classList.toggle("hidden", !isFounderInspecting);

  if (isFounderInspecting && state.workspace) {
    $("inspect-tenant-name").textContent = `${state.workspace.tenant.name}（老闆：${state.workspace.tenant.owner_name}）`;
  }

  if (isFounderView) {
    navigateTo("/founder", true);
    $("page-title").textContent = "創辦人控制台";
    $("page-subtitle").textContent = "一人公司 SaaS 總控台 · 服務 10–25 間香港獨立餐廳老闆 · 支援無縫擴展至 PostgreSQL 及分佈式排程";
    refreshFounder();
  } else if (state.workspace) {
    navigateTo(`/r/${state.workspace.tenant.slug}`, true);
    renderHeader();
  }

  updateMobileChrome();

  if (viewName === "agent" && window.innerWidth <= 768) {
    requestAnimationFrame(() => scrollMobileChatToBottom(false));
  } else {
    window.scrollTo({ top: 0, behavior: "auto" });
  }
}

function openOperationsTab(tabName) {
  state.opsTab = tabName;
  document.querySelectorAll(".subtab-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.opsTab === tabName);
  });
  document.querySelectorAll(".ops-pane").forEach((p) => p.classList.add("hidden"));
  const pane = $(`ops-${tabName}`);
  if (pane) pane.classList.remove("hidden");
  switchView("operations");
}

function focusFrontPageAgent() {
  switchView("agent");
  const isMobile = window.innerWidth <= 768;
  const input = $(isMobile ? "mobile-chat-input" : "agent-prompt-input");
  if (input) {
    if (!isMobile) input.scrollIntoView({ behavior: "smooth", block: "center" });
    input.focus();
  }
}

function bindEvents() {
  $("tab-owner-login").addEventListener("click", () => {
    navigateTo("/login");
    showAuthScreen("owner", null);
  });
  $("tab-founder-login").addEventListener("click", () => {
    navigateTo("/founder/login");
    showAuthScreen("founder", null);
  });
  $("auth-alt-portal-link").addEventListener("click", async (e) => {
    e.preventDefault();
    const target = new URL(e.currentTarget.href).pathname;
    navigateTo(target);
    await bootstrapForCurrentRoute();
  });
  $("link-switch-portal").addEventListener("click", async (e) => {
    e.preventDefault();
    navigateTo("/login");
    await showAuthScreen("owner", null);
  });

  $("btn-fill-founder").addEventListener("click", async () => {
    if (!state.demoDirectory) return;
    if (state.authMode !== "founder" || state.portalSlug !== null) {
      navigateTo("/founder/login");
      await showAuthScreen("founder", null);
    }
    $("login-email").value = state.demoDirectory.founder.email;
    $("login-password").value = state.demoDirectory.founder.password;
  });

  $("login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = $("btn-login-submit");
    const errBox = $("auth-error");
    errBox.classList.add("hidden");
    btn.disabled = true;
    try {
      const payload = {
        email: $("login-email").value.trim(),
        password: $("login-password").value,
        expected_role: state.authMode,
        expected_tenant_slug: state.portalSlug || null,
      };
      const res = await api("/api/auth/login", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      state.user = res.user;
      $("login-password").value = "";
      navigateTo(res.redirect_to, true);
      await enterAuthenticatedApp();
      showToast(`歡迎回來，${res.user.full_name}。`);
    } catch (err) {
      errBox.textContent = err.message;
      errBox.classList.remove("hidden");
    } finally {
      btn.disabled = false;
    }
  });

  $("btn-logout").addEventListener("click", async () => {
    const prevRole = state.user?.role;
    const prevSlug = state.user?.tenant_slug;
    try {
      await api("/api/auth/logout", { method: "POST" });
    } catch {
      // ignore
    }
    state.user = null;
    state.workspace = null;
    state.founderData = null;
    state.activeSlug = null;
    resetWorkspaceUiState({ clearDom: true });
    const nextPath = prevRole === "founder" ? "/founder/login" : prevSlug ? `/r/${prevSlug}/login` : "/login";
    navigateTo(nextPath, true);
    await bootstrapForCurrentRoute();
    showToast("已安全登出。");
  });

  $("btn-back-to-founder").addEventListener("click", () => switchView("founder"));

  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const target = btn.dataset.view;
      if (target !== "founder" && state.user?.role === "founder" && !state.workspace && state.activeSlug) {
        await loadWorkspace(state.activeSlug);
      }
      if (target === "runs") {
        await openAllRunsView();
      } else {
        switchView(target);
      }
    });
  });

  // Mobile Top Bar & Slide-Out Hamburger Drawer controls
  $("btn-mobile-menu")?.addEventListener("click", () => {
    if (state.drawerOpen) closeMobileDrawer();
    else openMobileDrawer();
  });
  $("btn-mobile-drawer-close")?.addEventListener("click", closeMobileDrawer);
  $("mobile-drawer-backdrop")?.addEventListener("click", closeMobileDrawer);
  $("btn-mobile-approvals-shortcut")?.addEventListener("click", () => switchView("approvals"));
  $("btn-mobile-back-chat")?.addEventListener("click", () => switchView("agent"));

  // Mobile Collapsible ⚡ Playbooks & Quick-Schedule Sheet
  $("btn-mobile-quick-sheet")?.addEventListener("click", () => {
    setMobileQuickSheet(!state.mobileQuickSheetOpen);
  });
  $("btn-close-quick-sheet")?.addEventListener("click", () => setMobileQuickSheet(false));

  // Voice Input Controls (Mobile + Desktop)
  $("btn-mobile-voice-lang")?.addEventListener("click", cycleVoiceLang);
  $("btn-mobile-voice")?.addEventListener("click", () => toggleVoiceInput("mobile-chat-input"));
  $("btn-mobile-voice-stop")?.addEventListener("click", () => {
    if (state.voice.mode === "recorder") stopVoiceInput({ silent: false });
    else stopVoiceInput({ silent: true });
  });
  $("btn-desktop-voice")?.addEventListener("click", () => toggleVoiceInput("agent-prompt-input"));

  // Mobile Floating Composer Card
  $("mobile-chat-input")?.addEventListener("input", resizeMobileChatInput);
  $("mobile-chat-input")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing && window.innerWidth > 768) {
      e.preventDefault();
      $("mobile-chat-form")?.requestSubmit();
    }
  });
  $("mobile-chat-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = $("mobile-chat-input");
    const prompt = (input?.value || "").trim();
    if (!prompt) return;
    if (state.voice.active) stopVoiceInput({ silent: true });
    if (input) {
      input.value = "";
      input.style.height = "auto";
    }
    syncMobileSendButton();
    await submitAgentPrompt(prompt);
  });

  $("tenant-select").addEventListener("change", async (e) => {
    if (state.user?.role !== "founder") return;
    resetWorkspaceUiState();
    await loadWorkspace(e.target.value);
    switchView("agent");
  });

  $("btn-quick-morning").addEventListener("click", () => triggerPlaybook("morning_prep_brief"));
  $("btn-jump-approvals").addEventListener("click", () => switchView("approvals"));
  $("btn-view-all-runs")?.addEventListener("click", () => openAllRunsView());
  $("btn-runs-back-agent")?.addEventListener("click", () => switchView("agent"));
  $("btn-runs-prev")?.addEventListener("click", () => {
    if (state.allRuns.page > 1) loadAllRuns(state.allRuns.page - 1);
  });
  $("btn-runs-next")?.addEventListener("click", () => {
    const totalPages = Math.max(1, Math.ceil((state.allRuns.total || 0) / state.allRuns.pageSize));
    if (state.allRuns.page < totalPages) loadAllRuns(state.allRuns.page + 1);
  });
  document.querySelectorAll(".runs-filter").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.allRuns.filter = btn.dataset.runsFilter;
      document.querySelectorAll(".runs-filter").forEach((b) => b.classList.toggle("active", b === btn));
      loadAllRuns(1);
    });
  });

  let runsSearchTimer = null;
  const triggerRunsSearch = (immediate = false) => {
    const val = ($("all-runs-search-input")?.value || "").trim();
    const clearBtn = $("btn-runs-search-clear");
    if (clearBtn) clearBtn.classList.toggle("hidden", !val);
    clearTimeout(runsSearchTimer);
    if (immediate) {
      state.allRuns.query = val;
      loadAllRuns(1);
    } else {
      runsSearchTimer = setTimeout(() => {
        if (state.allRuns.query !== val) {
          state.allRuns.query = val;
          loadAllRuns(1);
        }
      }, 260);
    }
  };
  $("all-runs-search-form")?.addEventListener("submit", (e) => {
    e.preventDefault();
    triggerRunsSearch(true);
  });
  $("all-runs-search-input")?.addEventListener("input", () => triggerRunsSearch(false));
  $("all-runs-search-input")?.addEventListener("search", () => triggerRunsSearch(true));
  $("btn-runs-search-clear")?.addEventListener("click", () => {
    const input = $("all-runs-search-input");
    if (input) {
      input.value = "";
      input.focus();
    }
    triggerRunsSearch(true);
  });

  $("agent-chat-form").addEventListener("click", (e) => {
    const chip = e.target.closest(".chip-btn");
    if (!chip) return;
    const input = $("agent-prompt-input");
    const form = $("agent-chat-form");
    if (!input) return;
    input.value = chip.dataset.prompt || "";
    if (form && !$("btn-send-prompt")?.disabled) {
      form.requestSubmit();
    } else {
      input.focus();
    }
  });

  $("agent-chat-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = $("agent-prompt-input");
    const prompt = (input?.value || "").trim();
    if (!prompt) return;
    if (state.voice.active) stopVoiceInput({ silent: true });
    if (input) input.value = "";
    await submitAgentPrompt(prompt);
  });

  document.querySelectorAll("[data-approval-filter]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.approvalFilter = btn.dataset.approvalFilter;
      document.querySelectorAll("[data-approval-filter]").forEach((b) => b.classList.toggle("active", b === btn));
      renderApprovals();
    });
  });

  document.querySelectorAll(".subtab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.opsTab = btn.dataset.opsTab;
      document.querySelectorAll(".subtab-btn").forEach((b) => b.classList.toggle("active", b === btn));
      document.querySelectorAll(".ops-pane").forEach((p) => p.classList.add("hidden"));
      $(`ops-${state.opsTab}`).classList.remove("hidden");
    });
  });

  $("policy-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!state.activeSlug) return;
    const payload = {
      autonomy_mode: $("pol-autonomy").value,
      auto_approve_po_limit: Number($("pol-po-limit").value),
      target_food_cost_pct: Number($("pol-food-target").value),
      target_labor_cost_pct: Number($("pol-labor-target").value),
      target_prime_cost_pct: Number($("pol-prime-target").value),
      llm_provider: $("pol-provider").value,
      require_approval_for_guest_comms: $("pol-guest-approval").checked,
      require_approval_for_overtime: $("pol-ot-approval").checked,
    };
    if (state.user?.role === "founder") {
      payload.monthly_llm_budget_usd = Number($("pol-budget").value);
    }
    try {
      await api(`/api/tenants/${state.activeSlug}/policy`, {
        method: "PATCH",
        body: JSON.stringify(payload),
      });
      $("policy-save-msg").textContent = "風控護欄已更新並即時生效。";
      setTimeout(() => ($("policy-save-msg").textContent = ""), 3000);
      await Promise.all([loadWorkspace(state.activeSlug), refreshFounder()]);
      showToast("餐廳風控護欄儲存成功。");
    } catch (err) {
      showToast(`儲存失敗：${err.message}`);
    }
  });

  $("btn-open-onboard").addEventListener("click", openOnboardModal);
  $("btn-founder-onboard").addEventListener("click", openOnboardModal);
  $("btn-close-modal").addEventListener("click", closeOnboardModal);
  $("btn-cancel-modal").addEventListener("click", closeOnboardModal);
  $("onboard-modal").addEventListener("click", (e) => {
    if (e.target === $("onboard-modal")) closeOnboardModal();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if (state.onboardModalOpen) closeOnboardModal();
      else if (state.drawerOpen) closeMobileDrawer();
      else if (state.mobileQuickSheetOpen) setMobileQuickSheet(false);
    }
  });

  $("onboard-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const rawPw = $("ob-password").value.trim();
    const payload = {
      name: $("ob-name").value.trim(),
      concept: $("ob-concept").value.trim(),
      owner_name: $("ob-owner").value.trim(),
      owner_email: $("ob-email").value.trim(),
      owner_password: rawPw || null,
      city: $("ob-city").value.trim(),
      pos_provider: $("ob-pos").value,
      seats: Number($("ob-seats").value),
      autonomy_mode: $("ob-autonomy").value,
      monthly_plan_mrr_usd: Number($("ob-mrr").value),
      seed_demo_data: $("ob-seed").checked,
    };
    try {
      const res = await api("/api/founder/tenants", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      closeOnboardModal();
      $("onboard-form").reset();
      state.demoDirectory = null;
      await refreshFounder();
      const loginInfo = res.owner_login;
      const banner = $("fleet-banner");
      banner.innerHTML = `已開通餐廳「<strong>${escapeHtml(res.tenant.name)}</strong>」 · 老闆專屬登入頁：<code>${escapeHtml(loginInfo.login_url)}</code> · 電郵：<code>${escapeHtml(loginInfo.email)}</code> · 初始密碼：<code>${escapeHtml(loginInfo.initial_password)}</code>`;
      banner.classList.remove("hidden");
      showToast(`已開通「${res.tenant.name}」並建立獨立老闆帳號。`);
    } catch (err) {
      showToast(`開通失敗：${err.message}`);
    }
  });

  $("btn-fleet-morning").addEventListener("click", async () => {
    const btn = $("btn-fleet-morning");
    btn.disabled = true;
    btn.textContent = "正在全線巡檢…";
    try {
      const res = await api("/api/founder/fleet-playbook", {
        method: "POST",
        body: JSON.stringify({ playbook_id: "morning_prep_brief" }),
      });
      const totalApprovals = res.results.reduce((acc, r) => acc + (r.approvals_created || 0), 0);
      const banner = $("fleet-banner");
      banner.textContent = `已完成全線 ${res.tenants_processed} 間餐廳的開市備貨與更表簡報，共新生成 ${totalApprovals} 項老闆待批核事項。`;
      banner.classList.remove("hidden");
      await refreshFounder();
      showToast(`全線開市簡報完成（${res.tenants_processed} 間餐廳）。`);
    } catch (err) {
      showToast(`執行失敗：${err.message}`);
    } finally {
      btn.disabled = false;
      btn.textContent = "全線餐廳一鍵開市簡報";
    }
  });
}

async function submitAgentPrompt(rawPrompt) {
  const prompt = String(rawPrompt || "").trim();
  if (!prompt || !state.activeSlug || state.agentBusy) return;
  setMobileQuickSheet(false);
  state.agentBusy = true;
  state.pendingChatTurn = {
    prompt,
    isPlaybook: false,
    timeLabel: new Date().toTimeString().slice(0, 5),
  };
  const desktopBtn = $("btn-send-prompt");
  if (desktopBtn) {
    desktopBtn.disabled = true;
    desktopBtn.textContent = "推理執行中…";
  }
  syncMobileSendButton();
  renderMobileChat({ scrollToBottom: true });

  try {
    const res = await api(`/api/tenants/${state.activeSlug}/agent/chat`, {
      method: "POST",
      body: JSON.stringify({ prompt }),
    });
    if (Array.isArray(res.run?.updated_shift_dates) && res.run.updated_shift_dates.length > 0) {
      state.rosterMobileDay = res.run.updated_shift_dates[0];
    }
    state.pendingChatTurn = null;
    await loadWorkspace(state.activeSlug);
    await refreshFounder();
    state.selectedRunId = res.run.id;
    renderActiveRun();
    renderRecentRuns();
    renderMobileChat({ scrollToBottom: true });
    const pendingGuarded = Number(res.run?.approvals_pending_count || res.run?.approvals_created || 0);
    const updatedDates = Array.isArray(res.run?.updated_shift_dates) ? res.run.updated_shift_dates : [];
    if (pendingGuarded > 0) {
      showToast(`觸發風控護欄（${pendingGuarded} 項），請直接確認「授權覆寫並立即執行」或駁回。`);
      if (window.innerWidth > 768) {
        $("active-run-override")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }
    } else if (updatedDates.length > 0) {
      showToast(`更表已即時更新（${updatedDates.join("、")}），工時與看板已同步。`);
    } else {
      showToast("執行完成，更表及各業務看板已同步更新。");
    }
  } catch (err) {
    state.pendingChatTurn = null;
    renderMobileChat({ scrollToBottom: false });
    showToast(`執行失敗：${err.message}`);
  } finally {
    state.agentBusy = false;
    if (desktopBtn) {
      desktopBtn.disabled = false;
      desktopBtn.textContent = "發送指令";
    }
    syncMobileSendButton();
  }
}

async function triggerPlaybook(playbookId) {
  if (!state.activeSlug || state.agentBusy) return;
  setMobileQuickSheet(false);
  state.agentBusy = true;
  const pbName = labelOf("playbookName", playbookId);
  state.pendingChatTurn = {
    prompt: `執行定時劇本：${pbName}`,
    isPlaybook: true,
    timeLabel: new Date().toTimeString().slice(0, 5),
  };
  const pbButtons = document.querySelectorAll(".playbook-btn, .mobile-pb-card, .mobile-starter-card");
  pbButtons.forEach((b) => (b.disabled = true));
  syncMobileSendButton();
  if (state.view !== "agent") switchView("agent");
  renderMobileChat({ scrollToBottom: true });
  showToast(`正在執行「${pbName}」…`);
  try {
    const res = await api(`/api/tenants/${state.activeSlug}/agent/playbook`, {
      method: "POST",
      body: JSON.stringify({ playbook_id: playbookId }),
    });
    if (Array.isArray(res.run?.updated_shift_dates) && res.run.updated_shift_dates.length > 0) {
      state.rosterMobileDay = res.run.updated_shift_dates[0];
    }
    state.pendingChatTurn = null;
    await loadWorkspace(state.activeSlug);
    await refreshFounder();
    state.selectedRunId = res.run.id;
    switchView("agent");
    renderActiveRun();
    renderRecentRuns();
    renderMobileChat({ scrollToBottom: true });
    const pendingGuarded = Number(res.run?.approvals_pending_count || res.run?.approvals_created || 0);
    showToast(
      pendingGuarded > 0
        ? `劇本完成，觸發 ${pendingGuarded} 項護欄攔截，請直接確認授權覆寫。`
        : "劇本完成，更表及各業務看板已同步更新。"
    );
  } catch (err) {
    state.pendingChatTurn = null;
    renderMobileChat({ scrollToBottom: false });
    showToast(`劇本執行失敗：${err.message}`);
  } finally {
    state.agentBusy = false;
    pbButtons.forEach((b) => (b.disabled = false));
    syncMobileSendButton();
  }
}

/* --------------------------------------------------------------------------
 * 頁面渲染器
 * -------------------------------------------------------------------------- */

function renderTenantSelector() {
  const select = $("tenant-select");
  const tenants = state.founderData?.tenants || [];
  const current = state.activeSlug;
  select.innerHTML = tenants
    .map((t) => `<option value="${escapeHtml(t.slug)}">${escapeHtml(t.name)}（${escapeHtml(t.city)}）</option>`)
    .join("");
  if (current) select.value = current;
  $("nav-fleet-count").textContent = String(tenants.length);
}

function renderPlaybookButtons() {
  const container = $("playbook-buttons");
  container.innerHTML = state.playbooks
    .map(
      (pb) => `
      <button type="button" class="playbook-btn" data-pb="${escapeHtml(pb.id)}">
        <div class="playbook-title">
          <span>${escapeHtml(pb.name)}</span>
          <span class="playbook-cron">${escapeHtml(pb.schedule_cron)}</span>
        </div>
        <div class="playbook-desc">${escapeHtml(pb.description)}</div>
      </button>
    `
    )
    .join("");
  container.querySelectorAll(".playbook-btn").forEach((btn) => {
    btn.addEventListener("click", () => triggerPlaybook(btn.dataset.pb));
  });
  renderMobileQuickSheet();
}

function renderHeader() {
  const t = state.workspace.tenant;
  const modeLabel = labelOf("autonomy", t.autonomy_mode);
  const posLabel = labelOf("pos", t.pos_provider);
  $("page-title").textContent = t.name;
  $("page-subtitle").textContent = `${t.concept} · 老闆：${t.owner_name} · ${t.seats}座 · ${posLabel} · ${modeLabel}（採購免批 ≤ ${fmtMoneyInt(t.auto_approve_po_limit)}）`;
  $("tenant-meta-line").textContent = `${t.concept} · ${modeLabel}`;
  $("owner-restaurant-name").textContent = t.name;
  $("owner-restaurant-meta").textContent = `${t.concept} · ${t.city}`;
  $("active-policy-badge").textContent = `${modeLabel} · 免批 ≤ ${fmtMoneyInt(t.auto_approve_po_limit)}`;
  updateMobileChrome();
}

function getDynamicScheduleChipDefs() {
  const staff = state.workspace?.scheduling?.staff || [];
  if (!staff.length) {
    return [
      { label: "新增明日午市待補班次", prompt: "新增明日午市樓面侍應待補班次 11:00-15:00" },
      { label: "查閱本週 7 日更表", prompt: "查看本週 7 日更表及所有待補空缺" },
    ];
  }
  const byName = (n) => staff.find((m) => m.name === n);
  const chow = byName("周浩然");
  const chan = byName("陳嘉儀");
  const wong = byName("王偉文");
  if (chow && chan && wong) {
    return [
      { label: "安排周浩然明日午市樓面", prompt: "幫我安排周浩然明日午市做樓面侍應 11:00-15:00" },
      { label: "將明日晚市樓面改由陳嘉儀當值", prompt: "將明日晚市樓面侍應改由陳嘉儀當值" },
      { label: "安排王偉文明日晚市炒鍋（OT審批）", prompt: "幫我安排王偉文明日晚市做炒鍋師傅 16:30-23:00" },
    ];
  }
  const chips = [];
  const sorted = [...staff].sort((a, b) => a.hours_scheduled_this_week - b.hours_scheduled_this_week);
  const first = sorted[0];
  const second = sorted[1] || first;
  const nearOt = [...staff].sort((a, b) => b.hours_scheduled_this_week - a.hours_scheduled_this_week)[0];
  chips.push({
    label: `安排${first.name}明日午市${first.role}`,
    prompt: `幫我安排${first.name}明日午市做${first.role} 11:00-15:00`,
  });
  if (second) {
    chips.push({
      label: `將明日晚市${second.role}改由${second.name}當值`,
      prompt: `將明日晚市${second.role}改由${second.name}當值`,
    });
  }
  if (nearOt && nearOt.id !== first.id) {
    chips.push({
      label: `安排${nearOt.name}明日晚市${nearOt.role}`,
      prompt: `幫我安排${nearOt.name}明日晚市做${nearOt.role} 16:30-23:00`,
    });
  }
  return chips;
}

function renderDynamicScheduleChips() {
  const wrap = $("schedule-prompt-chips");
  if (!wrap || !state.workspace?.scheduling) return;
  const chips = getDynamicScheduleChipDefs();
  wrap.innerHTML = chips
    .map(
      (c) =>
        `<button type="button" class="chip-btn chip-btn-schedule" data-prompt="${escapeHtml(c.prompt)}">${escapeHtml(c.label)}</button>`
    )
    .join("");
  renderMobileQuickSheet();
}

function renderMobileQuickSheet() {
  const pbWrap = $("mobile-playbook-cards");
  if (pbWrap) {
    pbWrap.innerHTML = (state.playbooks || [])
      .map(
        (pb) => `
        <button type="button" class="mobile-pb-card" data-mobile-pb="${escapeHtml(pb.id)}">
          <div class="mobile-pb-card-top">
            <span class="mobile-pb-card-name">${escapeHtml(pb.name)}</span>
            <span class="mobile-pb-card-cron mono">${escapeHtml(pb.schedule_cron)}</span>
          </div>
          <div class="mobile-pb-card-desc">${escapeHtml(pb.description)}</div>
        </button>`
      )
      .join("");
    pbWrap.querySelectorAll("[data-mobile-pb]").forEach((btn) => {
      btn.addEventListener("click", () => triggerPlaybook(btn.dataset.mobilePb));
    });
  }

  const chipWrap = $("mobile-quick-chips");
  if (chipWrap) {
    const opsChips = [
      { label: "核心成本覆盤", prompt: "覆盤近7日營業額及核心成本率，找出食材和人工利潤漏洞並檢查報損。", schedule: false },
      { label: "起草叫貨採購單", prompt: "檢查低於安全線的庫存並向最高優先級供應商起草叫貨採購單。", schedule: false },
      { label: "智能更表補位", prompt: "排查晚市請假及欠人更期，優先按零加班 OT 原則安排員工補位。", schedule: false },
    ];
    const schedChips = getDynamicScheduleChipDefs().map((c) => ({ ...c, schedule: true }));
    chipWrap.innerHTML = [...schedChips, ...opsChips]
      .map(
        (c) =>
          `<button type="button" class="mobile-quick-chip ${c.schedule ? "is-schedule" : ""}" data-mobile-prompt="${escapeHtml(c.prompt)}">${escapeHtml(c.label)}</button>`
      )
      .join("");
    chipWrap.querySelectorAll("[data-mobile-prompt]").forEach((btn) => {
      btn.addEventListener("click", () => submitAgentPrompt(btn.dataset.mobilePrompt));
    });
  }
}

function scrollMobileChatToBottom(smooth = true) {
  const thread = $("mobile-chat-thread");
  if (!thread) return;
  thread.scrollTo({
    top: thread.scrollHeight,
    behavior: smooth ? "smooth" : "auto",
  });
}

function resolveRunApprovals(run) {
  const allWorkspaceApprovals = state.workspace?.approvals || [];
  const wsApprovalById = new Map(allWorkspaceApprovals.map((a) => [a.id, a]));
  const linked = [];
  const seen = new Set();
  for (const stub of run.pending_approvals || []) {
    if (!stub?.id || seen.has(stub.id)) continue;
    seen.add(stub.id);
    const live = wsApprovalById.get(stub.id);
    linked.push(
      live || {
        id: stub.id,
        title: stub.title,
        summary: "",
        policy_reason: stub.policy_reason,
        estimated_dollar_impact: stub.estimated_dollar_impact || 0,
        domain: stub.domain || "operations",
        status: "pending",
      }
    );
  }
  for (const a of allWorkspaceApprovals) {
    if (a.run_id === run.id && !seen.has(a.id)) {
      seen.add(a.id);
      linked.push(a);
    }
  }
  return linked;
}

function buildOverrideCardsHtml(approvals, canDecide) {
  if (!approvals.length) return "";
  return approvals
    .map((a) => {
      const isPending = a.status === "pending";
      const isExecuted = a.status === "executed" || a.status === "approved";
      const badgeText = isPending
        ? "護欄攔截 · 需要老闆授權覆寫"
        : isExecuted
          ? "已授權覆寫並執行"
          : "已駁回";
      const cardStateCls = isPending ? "is-pending" : isExecuted ? "is-executed" : "is-rejected";
      const actionRow = isPending
        ? canDecide
          ? `<div class="override-card-actions">
               <button type="button" class="btn btn-approve btn-sm" data-inline-approve="${escapeHtml(a.id)}">✓ 授權覆寫並立即執行</button>
               <button type="button" class="btn btn-reject btn-sm" data-inline-reject="${escapeHtml(a.id)}">✕ 取消／駁回</button>
             </div>`
          : `<div class="muted-text" style="font-size:12px;">創辦人只讀巡檢 · 須由餐廳老闆本人登入後授權覆寫</div>`
        : `<div class="muted-text" style="font-size:12px;">${
            isExecuted
              ? `已由 ${escapeHtml(a.decision_by || "老闆")} 授權執行，更表與看板已即時更新。`
              : `已由 ${escapeHtml(a.decision_by || "老闆")} 駁回${a.decision_note ? `（${escapeHtml(a.decision_note)}）` : ""}。`
          }</div>`;

      return `
        <div class="override-card ${cardStateCls}">
          <div class="override-card-head">
            <span class="tag ${isPending ? "warn" : isExecuted ? "ok" : "rejected"}">${badgeText}</span>
            ${a.estimated_dollar_impact > 0 ? `<span class="mono muted-text" style="font-size:12px;">預估影響 ${fmtMoney(a.estimated_dollar_impact)}</span>` : ""}
          </div>
          <div class="override-card-title">${escapeHtml(a.title)}</div>
          ${a.summary ? `<div class="muted-text" style="font-size:12.5px;">${escapeHtml(a.summary)}</div>` : ""}
          <div class="override-card-reason"><strong>攔截原因：</strong>${escapeHtml(a.policy_reason)}</div>
          ${actionRow}
        </div>`;
    })
    .join("");
}

function renderMobileChat({ scrollToBottom = false } = {}) {
  const thread = $("mobile-chat-thread");
  if (!thread || !state.workspace) return;

  const isFounder = state.user?.role === "founder";
  const canDecide = state.user?.role === "owner" && state.user?.tenant_slug === state.activeSlug;
  const tenant = state.workspace.tenant;
  const recentRuns = (state.workspace.runs || []).slice(0, 12).reverse();

  // If user selected an older run from 全部執行記錄, append it cleanly so it's visible on phone
  const displayRuns = [...recentRuns];
  if (
    state.selectedRunOverride &&
    state.selectedRunOverride.id === state.selectedRunId &&
    !displayRuns.some((r) => r.id === state.selectedRunOverride.id)
  ) {
    displayRuns.push(state.selectedRunOverride);
  }

  if (!displayRuns.length && !state.pendingChatTurn) {
    const starterCards = (state.playbooks || [])
      .slice(0, 4)
      .map(
        (pb) => `
        <button type="button" class="mobile-starter-card" data-starter-pb="${escapeHtml(pb.id)}">
          <div class="mobile-starter-card-title">${escapeHtml(pb.name)}</div>
          <div class="mobile-starter-card-desc">${escapeHtml(pb.description)}</div>
        </button>`
      )
      .join("");
    thread.innerHTML = `
      <div class="mobile-welcome">
        <div class="mobile-welcome-emblem" aria-hidden="true">✦</div>
        <h2 class="mobile-welcome-title">今日想點樣安排「${escapeHtml(tenant.name)}」？</h2>
        <p class="mobile-welcome-sub">用廣東話打字或按右下角咪高峰講話即可編更、叫貨、覆盤核心成本及管理 OpenRice 口碑。</p>
        <div class="mobile-starter-grid">${starterCards}</div>
      </div>
    `;
    thread.querySelectorAll("[data-starter-pb]").forEach((btn) => {
      btn.addEventListener("click", () => triggerPlaybook(btn.dataset.starterPb));
    });
    return;
  }

  const domainLabels = {
    scheduling: "查看每週更表 →",
    inventory: "查看庫存／採購單 →",
    analytics: "查看餐牌毛利 →",
    guests: "查看食評口碑 →",
  };

  let html = `
    <div class="mobile-history-link-row">
      <button type="button" id="btn-mobile-thread-all-runs" class="mobile-history-pill">查看全部執行記錄與搜尋 →</button>
    </div>
  `;

  for (const run of displayRuns) {
    const isPlaybook = Boolean(run.playbook_name);
    const userLabel = isPlaybook ? labelOf("playbookName", run.playbook_name) : run.user_prompt;
    const timeStr = run.created_at ? run.created_at.slice(5, 16).replace("T", " ") : "剛剛";
    const linkedApprovals = resolveRunApprovals(run);
    const activePending = linkedApprovals.filter((a) => a.status === "pending");
    const overrideHtml = buildOverrideCardsHtml(linkedApprovals, canDecide);

    const touched = Array.isArray(run.domains_touched) && run.domains_touched.length ? run.domains_touched : ["scheduling", "inventory"];
    const pills = [];
    if (activePending.length > 0) {
      pills.push(
        `<button type="button" class="chat-verify-pill is-alert" data-chat-jump-view="approvals">待老闆批核 (${activePending.length})</button>`
      );
    }
    for (const dom of touched.slice(0, 2)) {
      if (domainLabels[dom]) {
        pills.push(
          `<button type="button" class="chat-verify-pill" data-chat-jump-ops="${escapeHtml(dom)}">${domainLabels[dom]}</button>`
        );
      }
    }

    let founderTraceHtml = "";
    if (isFounder && Array.isArray(run.steps) && run.steps.length) {
      const toolSteps = run.steps.filter((s) => s.step_type !== "response");
      if (toolSteps.length) {
        founderTraceHtml = `
          <details class="chat-founder-trace">
            <summary>創辦人工具調用軌跡（${toolSteps.length} 步 · ${run.latency_ms}ms · ${escapeHtml(labelOf("provider", run.provider_used))}）</summary>
            <div style="margin-top:8px; display:flex; flex-direction:column; gap:6px;">
              ${toolSteps
                .map(
                  (s) => `
                  <div style="padding:6px 8px; background:var(--bg-canvas); border-radius:6px; border:1px solid var(--border-hairline);">
                    <div style="display:flex; justify-content:space-between; gap:6px; font-weight:600;">
                      <span>#${s.step_index} ${escapeHtml(s.tool_name || s.step_type)}</span>
                      <span class="tag ${escapeHtml(s.policy_decision || "")}">${escapeHtml(labelOf("policyDecision", s.policy_decision, "完成"))}</span>
                    </div>
                  </div>`
                )
                .join("")}
            </div>
          </details>`;
      }
    }

    html += `
      <article class="chat-turn" data-mobile-run-id="${escapeHtml(run.id)}">
        <div class="chat-turn-user-wrap">
          <div class="chat-turn-user">
            ${isPlaybook ? `<div class="chat-user-kicker">⚡ 定時劇本</div>` : ""}
            <div>${escapeHtml(userLabel)}</div>
          </div>
        </div>
        <div class="chat-turn-ai">
          <div class="chat-ai-header">
            <span class="chat-ai-identity"><span class="mobile-spark" aria-hidden="true">✦</span><span>備膳智腦</span></span>
            <span class="chat-ai-time mono">${escapeHtml(timeStr)}</span>
          </div>
          <div class="chat-ai-prose">${renderMarkdownLite(run.final_response)}</div>
          ${overrideHtml ? `<div class="override-banner-stack" style="margin-top:6px;">${overrideHtml}</div>` : ""}
          ${pills.length ? `<div class="chat-ai-actions">${pills.join("")}</div>` : ""}
          ${founderTraceHtml}
        </div>
      </article>
    `;
  }

  if (state.pendingChatTurn) {
    html += `
      <article class="chat-turn is-pending-turn">
        <div class="chat-turn-user-wrap">
          <div class="chat-turn-user">
            ${state.pendingChatTurn.isPlaybook ? `<div class="chat-user-kicker">⚡ 定時劇本</div>` : ""}
            <div>${escapeHtml(state.pendingChatTurn.prompt)}</div>
          </div>
        </div>
        <div class="chat-turn-ai">
          <div class="chat-ai-header">
            <span class="chat-ai-identity"><span class="mobile-spark" aria-hidden="true">✦</span><span>備膳智腦</span></span>
            <span class="chat-ai-time mono">${escapeHtml(state.pendingChatTurn.timeLabel)}</span>
          </div>
          <div class="chat-thinking">
            <span class="chat-thinking-spark" aria-hidden="true">✦</span>
            <span>正在查閱餐廳數據、校驗護欄並執行…</span>
          </div>
        </div>
      </article>
    `;
  }

  thread.innerHTML = html;

  $("btn-mobile-thread-all-runs")?.addEventListener("click", () => openAllRunsView());
  thread.querySelectorAll("[data-chat-jump-view]").forEach((btn) => {
    btn.addEventListener("click", () => switchView(btn.dataset.chatJumpView));
  });
  thread.querySelectorAll("[data-chat-jump-ops]").forEach((btn) => {
    btn.addEventListener("click", () => openOperationsTab(btn.dataset.chatJumpOps));
  });
  if (canDecide) {
    thread.querySelectorAll("[data-inline-approve]").forEach((btn) => {
      btn.addEventListener("click", () => {
        btn.disabled = true;
        btn.textContent = "授權執行中…";
        decideApproval(btn.dataset.inlineApprove, "approve", { skipPrompt: true });
      });
    });
    thread.querySelectorAll("[data-inline-reject]").forEach((btn) => {
      btn.addEventListener("click", () => {
        decideApproval(btn.dataset.inlineReject, "reject", { skipPrompt: false });
      });
    });
  }

  if (scrollToBottom) {
    requestAnimationFrame(() => scrollMobileChatToBottom(true));
  }
}

function renderAllOwnerViews() {
  if (!state.workspace) return;
  if (state.view !== "founder") renderHeader();
  renderDynamicScheduleChips();
  renderOwnerKpis();
  renderActiveRun();
  renderRecentRuns();
  renderMobileChat({ scrollToBottom: true });
  renderApprovals();
  renderOperationsHub();
  renderPolicyAndAudit();
  updateMobileChrome();
}

function renderOwnerKpis() {
  const w = state.workspace;
  const t = w.tenant;
  const pnl = w.sales_pnl.summary || {};
  const recent7 = (w.sales_pnl.daily_breakdown || []).slice(-7);
  const sales7 = recent7.reduce((s, d) => s + d.gross_sales, 0);
  const covers7 = recent7.reduce((s, d) => s + d.covers, 0);

  const prime = Number(pnl.prime_cost_pct || 0);
  const primeEl = $("kpi-prime");
  primeEl.textContent = `${prime.toFixed(1)}%`;
  primeEl.className = `kpi-value mono ${prime <= t.target_prime_cost_pct ? "ok" : prime > t.target_prime_cost_pct + 2.5 ? "danger" : "warn"}`;

  $("kpi-sales").textContent = fmtMoneyInt(sales7);
  $("kpi-covers").textContent = `接待 ${covers7} 人次 · 人均 ${fmtMoney(pnl.avg_check || 0)}`;
  $("kpi-prime-target").textContent = `紅線 ≤ ${t.target_prime_cost_pct}%（食材 ${pnl.food_cost_pct}% + 人工 ${pnl.labor_cost_pct}%）`;

  const lowCount = w.inventory.below_reorder_count;
  $("kpi-stock").textContent = `${lowCount} 項`;
  $("kpi-stock").className = `kpi-value mono ${lowCount > 2 ? "warn" : "ok"}`;
  $("kpi-expiring").textContent = `${w.inventory.expiring_soon_count} 項食材 72h 臨期`;

  const gaps = w.scheduling.open_gaps_count;
  $("kpi-shifts").textContent = `${gaps} 更`;
  $("kpi-shifts").className = `kpi-value mono ${gaps > 0 ? "danger" : "ok"}`;
  $("kpi-reviews").textContent = `評分 ${w.reviews.average_rating}★ · ${w.reviews.unanswered_count} 則未回`;

  const pendingCount = (w.approvals || []).filter((a) => a.status === "pending").length;
  $("kpi-approvals").textContent = `${pendingCount} 項`;
  $("kpi-approvals").className = `kpi-value mono ${pendingCount > 0 ? "warn" : "ok"}`;
  $("kpi-budget").textContent = `本月 AI 算力 ${fmtMoney(t.monthly_llm_spend_usd)} / ${fmtMoneyInt(t.monthly_llm_budget_usd)}`;

  const badge = $("nav-pending-badge");
  badge.textContent = String(pendingCount);
  badge.classList.toggle("hidden", pendingCount === 0);
  updateMobileChrome();
}

function renderActiveRun() {
  const isFounder = state.user?.role === "founder";
  const canDecide = state.user?.role === "owner" && state.user?.tenant_slug === state.activeSlug;
  const runs = state.workspace.runs || [];
  const run =
    runs.find((r) => r.id === state.selectedRunId) ||
    (state.selectedRunOverride && state.selectedRunOverride.id === state.selectedRunId ? state.selectedRunOverride : null) ||
    runs[0];
  const headingEl = $("briefing-heading");
  const overrideEl = $("active-run-override");
  const actionsEl = $("active-run-actions");
  const traceEl = $("active-run-trace");

  if (headingEl) {
    headingEl.textContent = isFounder ? "最新營運簡報與工具調用軌跡" : "最新營運簡報";
  }

  if (!run) {
    $("run-telemetry-meta").textContent = "待命";
    $("active-run-output").innerHTML = isFounder
      ? '<p class="muted-text">點擊上方營運劇本或輸入指令，備膳智腦將自動查閱 POS、庫存、更表與食評資料，並按餐廳護欄輸出簡報與工具調用軌跡。</p>'
      : '<p class="muted-text">點擊上方營運劇本或輸入指令，備膳智腦將自動查閱 POS、庫存、更表與食評資料，並按餐廳護欄輸出營運簡報。</p>';
    if (overrideEl) {
      overrideEl.innerHTML = "";
      overrideEl.classList.add("hidden");
    }
    if (actionsEl) {
      actionsEl.innerHTML = "";
      actionsEl.classList.add("hidden");
    }
    traceEl.innerHTML = "";
    traceEl.classList.add("hidden");
    return;
  }

  $("run-telemetry-meta").textContent = isFounder
    ? `${labelOf("provider", run.provider_used)} (${run.model_used}) · ${run.steps_count} 步 · ${run.latency_ms}ms · ${fmtMoney(run.estimated_cost_usd)}`
    : `${run.created_at ? run.created_at.slice(0, 16).replace("T", " ") : "剛剛完成"}`;
  $("active-run-output").innerHTML = renderMarkdownLite(run.final_response);

  // Resolve approvals triggered by this run against live workspace approval status
  const allWorkspaceApprovals = state.workspace.approvals || [];
  const wsApprovalById = new Map(allWorkspaceApprovals.map((a) => [a.id, a]));
  const runLinkedApprovals = [];
  const seenAprIds = new Set();
  for (const stub of run.pending_approvals || []) {
    if (!stub?.id || seenAprIds.has(stub.id)) continue;
    seenAprIds.add(stub.id);
    const live = wsApprovalById.get(stub.id);
    runLinkedApprovals.push(
      live || {
        id: stub.id,
        title: stub.title,
        summary: "",
        policy_reason: stub.policy_reason,
        estimated_dollar_impact: stub.estimated_dollar_impact || 0,
        domain: stub.domain || "operations",
        status: "pending",
      }
    );
  }
  for (const a of allWorkspaceApprovals) {
    if (a.run_id === run.id && !seenAprIds.has(a.id)) {
      seenAprIds.add(a.id);
      runLinkedApprovals.push(a);
    }
  }
  const activePendingForRun = runLinkedApprovals.filter((a) => a.status === "pending");

  if (overrideEl) {
    if (!runLinkedApprovals.length) {
      overrideEl.innerHTML = "";
      overrideEl.classList.add("hidden");
    } else {
      overrideEl.innerHTML = runLinkedApprovals
        .map((a) => {
          const isPending = a.status === "pending";
          const isExecuted = a.status === "executed" || a.status === "approved";
          const badgeText = isPending
            ? "護欄攔截 · 需要老闆授權覆寫"
            : isExecuted
              ? "已授權覆寫並執行"
              : "已駁回";
          const cardStateCls = isPending ? "is-pending" : isExecuted ? "is-executed" : "is-rejected";
          const actionRow = isPending
            ? canDecide
              ? `<div class="override-card-actions">
                   <button type="button" class="btn btn-approve btn-sm" data-inline-approve="${escapeHtml(a.id)}">✓ 授權覆寫並立即執行</button>
                   <button type="button" class="btn btn-reject btn-sm" data-inline-reject="${escapeHtml(a.id)}">✕ 取消／駁回</button>
                 </div>`
              : `<div class="muted-text" style="font-size:12px;">創辦人只讀巡檢 · 須由餐廳老闆本人登入後授權覆寫</div>`
            : `<div class="muted-text" style="font-size:12px;">${
                isExecuted
                  ? `已由 ${escapeHtml(a.decision_by || "老闆")} 授權執行，更表與看板已即時更新。`
                  : `已由 ${escapeHtml(a.decision_by || "老闆")} 駁回${a.decision_note ? `（${escapeHtml(a.decision_note)}）` : ""}。`
              }</div>`;

          return `
            <div class="override-card ${cardStateCls}">
              <div class="override-card-head">
                <span class="tag ${isPending ? "warn" : isExecuted ? "ok" : "rejected"}">${badgeText}</span>
                ${a.estimated_dollar_impact > 0 ? `<span class="mono muted-text" style="font-size:12px;">預估影響 ${fmtMoney(a.estimated_dollar_impact)}</span>` : ""}
              </div>
              <div class="override-card-title">${escapeHtml(a.title)}</div>
              ${a.summary ? `<div class="muted-text" style="font-size:12.5px;">${escapeHtml(a.summary)}</div>` : ""}
              <div class="override-card-reason"><strong>攔截原因：</strong>${escapeHtml(a.policy_reason)}</div>
              ${actionRow}
            </div>`;
        })
        .join("");
      overrideEl.classList.remove("hidden");
      if (canDecide) {
        overrideEl.querySelectorAll("[data-inline-approve]").forEach((btn) => {
          btn.addEventListener("click", () => {
            btn.disabled = true;
            btn.textContent = "授權執行中…";
            decideApproval(btn.dataset.inlineApprove, "approve", { skipPrompt: true });
          });
        });
        overrideEl.querySelectorAll("[data-inline-reject]").forEach((btn) => {
          btn.addEventListener("click", () => {
            decideApproval(btn.dataset.inlineReject, "reject", { skipPrompt: false });
          });
        });
      }
    }
  }

  if (actionsEl) {
    const pendingForJump = activePendingForRun.length;
    const buttons = [];
    if (pendingForJump > 0) {
      buttons.push(
        `<button type="button" class="btn btn-sm btn-approval-jump" data-jump-view="approvals">前往「待老闆批核」隊列 (${pendingForJump})</button>`
      );
    }
    buttons.push(
      `<button type="button" class="btn btn-secondary btn-sm" data-jump-ops="scheduling">查看每週更表 →</button>`,
      `<button type="button" class="btn btn-secondary btn-sm" data-jump-ops="inventory">查看庫存／採購單 →</button>`,
      `<button type="button" class="btn btn-secondary btn-sm" data-jump-ops="analytics">查看餐牌毛利 →</button>`,
      `<button type="button" class="btn btn-secondary btn-sm" data-jump-ops="guests">查看食評口碑 →</button>`
    );
    actionsEl.innerHTML = `<span class="briefing-actions-label">快速核對更新：</span>${buttons.join("")}`;
    actionsEl.classList.remove("hidden");
    actionsEl.querySelectorAll("[data-jump-view]").forEach((btn) => {
      btn.addEventListener("click", () => switchView(btn.dataset.jumpView));
    });
    actionsEl.querySelectorAll("[data-jump-ops]").forEach((btn) => {
      btn.addEventListener("click", () => openOperationsTab(btn.dataset.jumpOps));
    });
  }

  if (!isFounder) {
    traceEl.innerHTML = "";
    traceEl.classList.add("hidden");
    return;
  }

  const traceHtml = (run.steps || [])
    .filter((s) => s.step_type !== "response")
    .map(
      (s) => `
      <details class="trace-item">
        <summary class="trace-summary">
          <div>
            <span class="mono">#${s.step_index}</span>
            <strong>${escapeHtml(s.tool_name || s.step_type)}</strong>
            <span class="muted-text">（${escapeHtml(labelOf("domain", s.tool_domain, "引擎"))}）</span>
          </div>
          <div>
            <span class="tag ${escapeHtml(s.policy_decision || "")}">${escapeHtml(labelOf("policyDecision", s.policy_decision, "完成"))}</span>
            <span class="mono muted-text">${s.duration_ms}ms</span>
          </div>
        </summary>
        <pre class="trace-payload">${escapeHtml(JSON.stringify({ 參數: s.arguments, 返回結果: s.result }, null, 2))}</pre>
      </details>
    `
    )
    .join("");
  traceEl.innerHTML = traceHtml;
  traceEl.classList.toggle("hidden", !traceHtml);
}

function renderRecentRuns() {
  const runs = state.workspace.runs || [];
  const viewAllBtn = $("btn-view-all-runs");
  if (viewAllBtn) {
    viewAllBtn.textContent = "查看全部執行記錄 →";
  }
  const el = $("recent-runs-list");
  if (!runs.length) {
    el.innerHTML = '<div class="runs-empty">本餐廳暫無執行記錄，運行劇本或指令後將記錄於此。</div>';
    return;
  }
  const activeId = state.selectedRunId || runs[0].id;
  el.innerHTML = runs
    .slice(0, 12)
    .map((r) => {
      const isPlaybook = Boolean(r.playbook_name);
      const title = isPlaybook ? labelOf("playbookName", r.playbook_name) : r.user_prompt;
      const isActive = r.id === activeId;
      const timeStr = r.created_at ? r.created_at.slice(11, 16) : "";
      return `
      <button type="button" class="run-item ${isActive ? "active" : ""}" data-run-id="${escapeHtml(r.id)}">
        <div class="run-item-top">
          <span class="run-kind ${isPlaybook ? "playbook" : "chat"}">${isPlaybook ? "劇本" : "指令"}</span>
          <span class="run-item-title">${escapeHtml(title)}</span>
          <span class="run-item-time mono">${escapeHtml(timeStr)}</span>
        </div>
        ${
          r.approvals_created > 0
            ? `<div class="run-item-meta"><span>送審 ${r.approvals_created} 項</span></div>`
            : ""
        }
      </button>
    `;
    })
    .join("");
  el.querySelectorAll(".run-item").forEach((item) => {
    item.addEventListener("click", () => {
      state.selectedRunId = item.dataset.runId;
      state.selectedRunOverride = null;
      renderActiveRun();
      renderRecentRuns();
      if (window.innerWidth <= 1080) {
        $("active-run-container")?.scrollIntoView({ behavior: "smooth", block: "start" });
      }
    });
  });
}

function highlightKeyword(text, query) {
  const safeText = escapeHtml(text || "");
  const q = String(query || "").trim();
  if (!q) return safeText;
  const escapedQuery = escapeHtml(q).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  if (!escapedQuery) return safeText;
  return safeText.replace(new RegExp(`(${escapedQuery})`, "gi"), '<mark class="search-hit">$1</mark>');
}

async function openAllRunsView() {
  state.allRuns.filter = "all";
  state.allRuns.query = "";
  state.allRuns.page = 1;
  const searchInput = $("all-runs-search-input");
  if (searchInput) searchInput.value = "";
  $("btn-runs-search-clear")?.classList.add("hidden");
  document.querySelectorAll(".runs-filter").forEach((b) => {
    b.classList.toggle("active", b.dataset.runsFilter === "all");
  });
  switchView("runs");
  await loadAllRuns(1);
}

async function loadAllRuns(page = 1) {
  if (!state.activeSlug) return;
  const targetPage = Math.max(1, Number(page) || 1);
  const pageSize = state.allRuns.pageSize || 15;
  const reqSeq = ++state.allRuns.requestSeq;
  state.allRuns.loading = true;
  const listEl = $("all-runs-list");
  if (listEl) {
    listEl.innerHTML = '<div class="runs-empty">正在載入執行記錄…</div>';
  }
  try {
    const offset = (targetPage - 1) * pageSize;
    const filter = state.allRuns.filter;
    const query = (state.allRuns.query || "").trim();
    const qs = new URLSearchParams({ limit: String(pageSize), offset: String(offset) });
    if (filter === "playbook" || filter === "chat") qs.set("trigger_type", filter);
    if (query) qs.set("q", query);
    const res = await api(`/api/tenants/${state.activeSlug}/runs?${qs.toString()}`);
    if (reqSeq !== state.allRuns.requestSeq) return;
    state.allRuns.total = Number(res.total || 0);
    state.allRuns.page = targetPage;
    state.allRuns.items = res.runs || [];
    renderAllRunsView();
    if (targetPage > 1) {
      $("view-runs")?.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  } catch (err) {
    if (reqSeq !== state.allRuns.requestSeq) return;
    if (listEl) {
      listEl.innerHTML = `<div class="runs-empty">載入失敗：${escapeHtml(err.message)}</div>`;
    }
    showToast(`無法載入執行記錄：${err.message}`);
  } finally {
    if (reqSeq === state.allRuns.requestSeq) {
      state.allRuns.loading = false;
    }
  }
}

function renderAllRunsView() {
  const items = state.allRuns.items || [];
  const total = state.allRuns.total || 0;
  const pageSize = state.allRuns.pageSize || 15;
  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  const page = Math.min(state.allRuns.page || 1, totalPages);
  const query = (state.allRuns.query || "").trim();
  const clearBtn = $("btn-runs-search-clear");
  if (clearBtn) clearBtn.classList.toggle("hidden", !query);

  const subtitle = $("all-runs-subtitle");
  if (subtitle) {
    subtitle.textContent = query
      ? `正在搜尋關鍵字「${query}」；每頁顯示 15 筆歷史執行記錄，點擊任一項目即可返回首頁查閱完整簡報。`
      : "每頁顯示 15 筆歷史執行記錄；點擊任一項目即可返回首頁查閱完整簡報。";
  }
  const el = $("all-runs-list");
  if (!el) return;
  if (!items.length) {
    el.innerHTML = query
      ? `<div class="runs-empty">找不到包含「${escapeHtml(query)}」的執行記錄，請嘗試其他關鍵字或點擊「清除」。</div>`
      : '<div class="runs-empty">此篩選條件下暫無執行記錄。</div>';
  } else {
    el.innerHTML = items
      .map((r) => {
        const isPlaybook = Boolean(r.playbook_name);
        const title = isPlaybook ? labelOf("playbookName", r.playbook_name) : r.user_prompt;
        const dtStr = r.created_at ? r.created_at.slice(5, 16).replace("T", " ") : "";
        const fullPreview = (r.final_response || "").replace(/[#*`]/g, "").replace(/\s+/g, " ").trim();
        let preview = fullPreview.slice(0, 120);
        if (query && fullPreview) {
          const hitIdx = fullPreview.toLowerCase().indexOf(query.toLowerCase());
          if (hitIdx > 50) {
            const start = Math.max(0, hitIdx - 36);
            preview = "…" + fullPreview.slice(start, start + 120);
          }
        }
        const isActive = r.id === state.selectedRunId;
        return `
        <button type="button" class="run-item all-run-card ${isActive ? "active" : ""}" data-all-run-id="${escapeHtml(r.id)}">
          <div class="run-item-top">
            <span class="run-kind ${isPlaybook ? "playbook" : "chat"}">${isPlaybook ? "劇本" : "指令"}</span>
            <span class="run-item-title">${highlightKeyword(title, query)}</span>
            <span class="run-item-time mono">${escapeHtml(dtStr)}</span>
          </div>
          ${preview ? `<div class="all-run-preview">${highlightKeyword(preview, query)}${fullPreview.length > 120 ? "…" : ""}</div>` : ""}
          ${
            r.approvals_created > 0
              ? `<div class="run-item-meta"><span class="tag warn">送審 ${r.approvals_created} 項</span></div>`
              : ""
          }
        </button>`;
      })
      .join("");

    el.querySelectorAll("[data-all-run-id]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const chosen = items.find((x) => x.id === btn.dataset.allRunId);
        if (!chosen) return;
        state.selectedRunId = chosen.id;
        state.selectedRunOverride = chosen;
        switchView("agent");
        renderActiveRun();
        renderRecentRuns();
        renderMobileChat({ scrollToBottom: false });
        if (window.innerWidth <= 768) {
          requestAnimationFrame(() => {
            const turn = document.querySelector(`[data-mobile-run-id="${CSS.escape(chosen.id)}"]`);
            if (turn) turn.scrollIntoView({ behavior: "smooth", block: "start" });
            else scrollMobileChatToBottom(true);
          });
        } else {
          $("active-run-container")?.scrollIntoView({ behavior: "smooth", block: "start" });
        }
      });
    });
  }

  const pagWrap = $("all-runs-pagination");
  const prevBtn = $("btn-runs-prev");
  const nextBtn = $("btn-runs-next");
  const indicator = $("runs-page-indicator");
  if (pagWrap) {
    pagWrap.classList.toggle("hidden", totalPages <= 1);
  }
  if (indicator) {
    indicator.textContent = `第 ${page} / ${totalPages} 頁`;
  }
  if (prevBtn) prevBtn.disabled = page <= 1;
  if (nextBtn) nextBtn.disabled = page >= totalPages;
}

function renderApprovals() {
  const all = state.workspace.approvals || [];
  const pending = all.filter((a) => a.status === "pending");

  const sideEl = $("sidebar-approvals-list");
  if (!pending.length) {
    sideEl.innerHTML = '<p class="muted-text">現時並無待批核事項，餐廳運作平穩。</p>';
  } else {
    sideEl.innerHTML = pending
      .slice(0, 4)
      .map(
        (a) => `
        <div class="mini-item" data-jump-approval="${escapeHtml(a.id)}">
          <div class="mini-title">${escapeHtml(a.title)}</div>
          <div class="mini-meta">
            <span>${escapeHtml(labelOf("domain", a.domain))}</span>
            <span class="tag pending">待批核</span>
          </div>
        </div>
      `
      )
      .join("");
    sideEl.querySelectorAll(".mini-item").forEach((el) => {
      el.addEventListener("click", () => switchView("approvals"));
    });
  }

  const list = state.approvalFilter === "pending" ? pending : all;
  const container = $("approvals-list");
  if (!list.length) {
    container.innerHTML = '<p class="muted-text">此篩選條件下暫無審批單。執行營運劇本即可查閱護欄攔截的高風險項目。</p>';
    return;
  }

  const canDecide = state.user?.role === "owner" && state.user?.tenant_slug === state.activeSlug;

  container.innerHTML = list
    .map(
      (a) => `
      <article class="approval-card">
        <div class="approval-top">
          <div>
            <div class="approval-title">${escapeHtml(a.title)}</div>
            <div class="muted-text">${escapeHtml(a.summary)}</div>
          </div>
          <div style="display:flex; gap:6px; align-items:center;">
            <span class="tag">${escapeHtml(labelOf("domain", a.domain))}</span>
            <span class="tag ${escapeHtml(a.status)}">${escapeHtml(labelOf("approvalStatus", a.status))}</span>
          </div>
        </div>
        <div class="approval-reason"><strong>風控攔截原因：</strong> ${escapeHtml(a.policy_reason)}</div>
        <div class="approval-actions">
          <div class="mono muted-text">工具：${escapeHtml(a.tool_name)} · 涉及金額：${fmtMoney(a.estimated_dollar_impact)}</div>
          ${
            a.status === "pending"
              ? canDecide
                ? `<div style="display:flex; gap:8px;">
                     <button class="btn btn-reject btn-sm" data-reject="${escapeHtml(a.id)}">駁回</button>
                     <button class="btn btn-approve btn-sm" data-approve="${escapeHtml(a.id)}">批准並執行</button>
                   </div>`
                : `<div class="muted-text">創辦人只讀巡檢 · 須由餐廳老闆親自批核</div>`
              : `<div class="muted-text">批核人：${escapeHtml(a.decision_by || "老闆")}${a.decision_note ? ` ——「${escapeHtml(a.decision_note)}」` : ""}</div>`
          }
        </div>
      </article>
    `
    )
    .join("");

  if (canDecide) {
    container.querySelectorAll("[data-approve]").forEach((btn) => {
      btn.addEventListener("click", () => decideApproval(btn.dataset.approve, "approve"));
    });
    container.querySelectorAll("[data-reject]").forEach((btn) => {
      btn.addEventListener("click", () => decideApproval(btn.dataset.reject, "reject"));
    });
  }
}

async function decideApproval(approvalId, action, opts = {}) {
  let note = "";
  if (action === "reject" && !opts.skipPrompt) {
    note = window.prompt("請輸入駁回原因（將記入不可篡改審計日誌）：", "暫緩執行，留待下次安排再議") || "";
  }
  const prevRunId = state.selectedRunId;
  const prevRunOverride = state.selectedRunOverride;
  try {
    const res = await api(`/api/tenants/${state.activeSlug}/approvals/${approvalId}/${action}`, {
      method: "POST",
      body: JSON.stringify({ note }),
    });
    const approvedShiftDate = res.approval?.execution_result?.shift_date;
    if (action === "approve" && typeof approvedShiftDate === "string" && approvedShiftDate) {
      state.rosterMobileDay = approvedShiftDate;
    }
    await loadWorkspace(state.activeSlug);
    if (prevRunId) {
      state.selectedRunId = prevRunId;
      state.selectedRunOverride = prevRunOverride;
      renderActiveRun();
      renderRecentRuns();
    }
    await refreshFounder();
    showToast(
      action === "approve"
        ? approvedShiftDate
          ? `已授權覆寫並即時寫入更表（${approvedShiftDate}）！`
          : "已授權批核並執行，更表／庫存／餐牌／口碑已同步更新。"
        : "已駁回並記入審計日誌。"
    );
  } catch (err) {
    showToast(`審批操作失敗：${err.message}`);
    renderActiveRun();
  }
}

function renderOperationsHub() {
  const w = state.workspace;

  const invItems = w.inventory.items || [];
  const invRows = invItems
    .map((it) => {
      const pct = Math.min(100, Math.round((it.on_hand / Math.max(1, it.par_level)) * 100));
      return `
        <tr>
          <td><span class="mono">${escapeHtml(it.sku)}</span> · <strong>${escapeHtml(it.name)}</strong></td>
          <td>${escapeHtml(it.supplier_name)}</td>
          <td>
            <div class="stock-bar-wrap">
              <div class="stock-track"><div class="stock-fill ${it.below_reorder_point ? "low" : ""}" style="width:${pct}%"></div></div>
              <span class="mono">${it.on_hand}/${it.par_level}${escapeHtml(it.unit)}</span>
            </div>
          </td>
          <td class="num">${fmtMoney(it.unit_cost)}</td>
          <td>${it.below_reorder_point ? `<span class="tag danger">建議補 ${it.suggested_reorder_qty}${escapeHtml(it.unit)}</span>` : '<span class="tag ok">充足</span>'}</td>
          <td class="mono">${escapeHtml(it.expires_on || "—")}</td>
        </tr>`;
    })
    .join("");

  const invCards = invItems
    .map((it) => {
      const pct = Math.min(100, Math.round((it.on_hand / Math.max(1, it.par_level)) * 100));
      return `
        <article class="ops-mcard ${it.below_reorder_point ? "is-alert" : ""}">
          <div class="ops-mcard-top">
            <div class="ops-mcard-title">
              <strong>${escapeHtml(it.name)}</strong>
              <span class="mono muted-text">${escapeHtml(it.sku)} · ${escapeHtml(it.supplier_name)}</span>
            </div>
            ${it.below_reorder_point ? `<span class="tag danger">補 ${it.suggested_reorder_qty}${escapeHtml(it.unit)}</span>` : '<span class="tag ok">充足</span>'}
          </div>
          <div class="stock-bar-wrap ops-mcard-bar">
            <div class="stock-track"><div class="stock-fill ${it.below_reorder_point ? "low" : ""}" style="width:${pct}%"></div></div>
            <span class="mono">${it.on_hand}/${it.par_level}${escapeHtml(it.unit)}</span>
          </div>
          <div class="ops-mcard-meta mono">
            <span>單價 ${fmtMoney(it.unit_cost)}</span>
            <span>保質期 ${escapeHtml(it.expires_on || "—")}</span>
          </div>
        </article>`;
    })
    .join("");

  const poList = w.purchase_orders || [];
  const poRows = poList
    .map(
      (po) => `
      <tr>
        <td class="mono">${escapeHtml(po.external_reference || po.id)}</td>
        <td><strong>${escapeHtml(po.supplier_name)}</strong></td>
        <td class="num">${fmtMoney(po.total_cost)}</td>
        <td class="mono">${escapeHtml(po.expected_delivery_date || "—")}</td>
        <td><span class="tag ok">${escapeHtml(labelOf("poStatus", po.status))}</span></td>
        <td class="muted-text">${escapeHtml(po.created_by)}</td>
      </tr>`
    )
    .join("");

  const poCards = poList
    .map(
      (po) => `
      <article class="ops-mcard">
        <div class="ops-mcard-top">
          <div class="ops-mcard-title">
            <strong>${escapeHtml(po.supplier_name)}</strong>
            <span class="mono muted-text">${escapeHtml(po.external_reference || po.id)}</span>
          </div>
          <span class="tag ok">${escapeHtml(labelOf("poStatus", po.status))}</span>
        </div>
        <div class="ops-mcard-meta mono">
          <strong>${fmtMoney(po.total_cost)}</strong>
          <span>送達 ${escapeHtml(po.expected_delivery_date || "—")} · ${escapeHtml(po.created_by)}</span>
        </div>
      </article>`
    )
    .join("");

  $("ops-inventory").innerHTML = `
    <div class="surface-block">
      <div class="block-head">
        <div>
          <h2 class="section-title">實時庫存安全線與臨期鮮貨預警</h2>
          <p class="muted-text">現存總貨值：${fmtMoney(w.inventory.total_inventory_value)} · 近期登記報損：${fmtMoney(w.inventory.recent_waste_cost_usd)}</p>
        </div>
        <button class="btn btn-secondary btn-sm" onclick="triggerPlaybook('morning_prep_brief')">一鍵起草叫貨單</button>
      </div>
      <div class="table-wrap ops-desktop-table"><table class="data-table">
        <thead><tr><th>食材名稱</th><th>香港供應商</th><th>現存 / 安全線</th><th class="num">單價</th><th>狀態</th><th>保質期</th></tr></thead>
        <tbody>${invRows}</tbody>
      </table></div>
      <div class="ops-mobile-cards">${invCards}</div>
    </div>
    <div class="surface-block">
      <h2 class="section-title">已提交供應商採購單（大昌行／果欄／海鮮批發）</h2>
      <div class="table-wrap ops-desktop-table"><table class="data-table">
        <thead><tr><th>採購單編號</th><th>供應商</th><th class="num">採購金額</th><th>預計送達</th><th>狀態</th><th>發起人</th></tr></thead>
        <tbody>${poRows || '<tr><td colspan="6" class="muted-text">暫無已提交採購單。</td></tr>'}</tbody>
      </table></div>
      <div class="ops-mobile-cards">${poCards || '<p class="muted-text">暫無已提交採購單。</p>'}</div>
    </div>
  `;

  const menuItems = w.menu_engineering.items || [];
  const menuRows = menuItems
    .map(
      (m) => `
      <tr>
        <td><strong>${escapeHtml(m.name)}</strong> <span class="muted-text">（${escapeHtml(m.category)}）</span></td>
        <td class="num">${fmtMoney(m.price)}</td>
        <td class="num">${m.food_cost_pct}%</td>
        <td class="num">${fmtMoney(m.contribution_margin)}</td>
        <td class="num">${m.weekly_units_sold}</td>
        <td class="num">${fmtMoneyInt(m.weekly_profit)}</td>
        <td><span class="tag ${escapeHtml(m.quadrant)}">${escapeHtml(labelOf("quadrant", m.quadrant))}</span></td>
      </tr>`
    )
    .join("");

  const menuCards = menuItems
    .map(
      (m) => `
      <article class="ops-mcard">
        <div class="ops-mcard-top">
          <div class="ops-mcard-title">
            <strong>${escapeHtml(m.name)}</strong>
            <span class="muted-text">${escapeHtml(m.category)}</span>
          </div>
          <span class="tag ${escapeHtml(m.quadrant)}">${escapeHtml(labelOf("quadrant", m.quadrant))}</span>
        </div>
        <div class="ops-mcard-grid mono">
          <div><span class="ops-mlabel">售價</span><strong>${fmtMoney(m.price)}</strong></div>
          <div><span class="ops-mlabel">食材率</span><strong>${m.food_cost_pct}%</strong></div>
          <div><span class="ops-mlabel">單份毛利</span><strong>${fmtMoney(m.contribution_margin)}</strong></div>
          <div><span class="ops-mlabel">週銷 / 週毛利</span><strong>${m.weekly_units_sold}份 · ${fmtMoneyInt(m.weekly_profit)}</strong></div>
        </div>
      </article>`
    )
    .join("");

  const dailyList = (w.sales_pnl.daily_breakdown || []).slice(-7).reverse();
  const dailyRows = dailyList
    .map(
      (d) => `
      <tr>
        <td class="mono">${escapeHtml(d.date)}</td>
        <td class="num">${fmtMoney(d.gross_sales)}</td>
        <td class="num">${d.covers}</td>
        <td class="num">${fmtMoney(d.avg_check)}</td>
        <td class="num">${d.food_cost_pct}%</td>
        <td class="num">${d.labor_cost_pct}%</td>
        <td class="num"><strong>${d.prime_cost_pct}%</strong></td>
        <td class="muted-text">${escapeHtml(d.weather_note)}</td>
      </tr>`
    )
    .join("");

  const primeTarget = Number(w.tenant?.target_prime_cost_pct || 58);
  const dailyCards = dailyList
    .map(
      (d) => `
      <article class="ops-mcard">
        <div class="ops-mcard-top">
          <div class="ops-mcard-title">
            <strong class="mono">${escapeHtml(d.date)}</strong>
            <span class="muted-text">${escapeHtml(d.weather_note || "正常營業")}</span>
          </div>
          <span class="tag ${d.prime_cost_pct > primeTarget ? "warn" : "ok"}">核心 ${d.prime_cost_pct}%</span>
        </div>
        <div class="ops-mcard-grid mono">
          <div><span class="ops-mlabel">營業額</span><strong>${fmtMoneyInt(d.gross_sales)}</strong></div>
          <div><span class="ops-mlabel">人次 / 人均</span><strong>${d.covers}位 · ${fmtMoneyInt(d.avg_check)}</strong></div>
          <div><span class="ops-mlabel">食材成本</span><strong>${d.food_cost_pct}%</strong></div>
          <div><span class="ops-mlabel">人工成本</span><strong>${d.labor_cost_pct}%</strong></div>
        </div>
      </article>`
    )
    .join("");

  $("ops-analytics").innerHTML = `
    <div class="surface-block">
      <div class="block-head">
        <div>
          <h2 class="section-title">近7日 POS 營業額與核心成本率</h2>
          <p class="muted-text">${(w.sales_pnl.flags || []).map(escapeHtml).join(" · ")}</p>
        </div>
        <button class="btn btn-secondary btn-sm" onclick="triggerPlaybook('nightly_closeout_pnl')">執行收市埋數覆盤</button>
      </div>
      <div class="table-wrap ops-desktop-table"><table class="data-table">
        <thead><tr><th>營業日期</th><th class="num">營業額</th><th class="num">客人人次</th><th class="num">人均消費</th><th class="num">食材率</th><th class="num">人工率</th><th class="num">核心成本率</th><th>市況備註</th></tr></thead>
        <tbody>${dailyRows}</tbody>
      </table></div>
      <div class="ops-mobile-cards">${dailyCards}</div>
    </div>
    <div class="surface-block">
      <div class="block-head">
        <div>
          <h2 class="section-title">餐牌毛利工程矩陣（銷量 × 貢獻毛利）</h2>
          <p class="muted-text">加權平均單份毛利：${fmtMoney(w.menu_engineering.benchmarks?.weighted_avg_contribution_margin || 0)} · 週度菜式總毛利：${fmtMoneyInt(w.menu_engineering.benchmarks?.total_weekly_menu_profit || 0)}</p>
        </div>
        <button class="btn btn-secondary btn-sm" onclick="triggerPlaybook('weekly_menu_engineering')">優化人氣薄利菜</button>
      </div>
      <div class="table-wrap ops-desktop-table"><table class="data-table">
        <thead><tr><th>菜式名稱</th><th class="num">售價</th><th class="num">食材佔比</th><th class="num">單份毛利</th><th class="num">週銷量</th><th class="num">週貢獻毛利</th><th>矩陣分類</th></tr></thead>
        <tbody>${menuRows}</tbody>
      </table></div>
      <div class="ops-mobile-cards">${menuCards}</div>
    </div>
  `;

  renderSchedulingPane();

  const resList = w.reservations.reservations || [];
  const resRows = resList
    .map(
      (r) => `
      <tr>
        <td class="mono">${escapeHtml(r.slot_time)}</td>
        <td><strong>${escapeHtml(r.guest_name)}</strong> ${r.vip_flag ? '<span class="tag warn">VIP</span>' : ""}</td>
        <td class="num">${r.party_size} 位</td>
        <td class="muted-text">${escapeHtml(r.dietary_notes || "—")}</td>
        <td><span class="tag ok">${escapeHtml(labelOf("resStatus", r.status))}</span></td>
      </tr>`
    )
    .join("");

  const resCards = resList
    .map(
      (r) => `
      <article class="ops-mcard">
        <div class="ops-mcard-top">
          <div class="ops-mcard-title">
            <div style="display:flex; align-items:center; gap:6px; flex-wrap:wrap;">
              <span class="mono" style="font-weight:600;">${escapeHtml(r.slot_time)}</span>
              <strong>${escapeHtml(r.guest_name)}</strong>
              ${r.vip_flag ? '<span class="tag warn">VIP</span>' : ""}
            </div>
            <span class="muted-text">${escapeHtml(r.dietary_notes || "無特別忌口備註")}</span>
          </div>
          <span class="tag ok">${r.party_size} 位 · ${escapeHtml(labelOf("resStatus", r.status))}</span>
        </div>
      </article>`
    )
    .join("");

  const revRows = (w.reviews.reviews || [])
    .map(
      (r) => `
      <div class="approval-card">
        <div class="approval-top">
          <div>
            <strong>${escapeHtml(r.author_name)}</strong> · <span class="mono">${r.rating}★</span> · ${escapeHtml(r.platform)}
            <p class="muted-text" style="margin-top:4px;">「${escapeHtml(r.comment)}」</p>
          </div>
          <span class="tag ${r.reply_status === "published" ? "ok" : "warn"}">${escapeHtml(labelOf("reviewStatus", r.reply_status))}</span>
        </div>
        ${r.reply_text ? `<div class="muted-text"><strong>已發佈餐廳回覆：</strong>${escapeHtml(r.reply_text)}</div>` : ""}
      </div>`
    )
    .join("");

  $("ops-guests").innerHTML = `
    <div class="surface-block">
      <div class="block-head">
        <div>
          <h2 class="section-title">今晚 inline 訂座及 VIP 留檯（${escapeHtml(w.reservations.date)}）</h2>
          <p class="muted-text">已確認 ${w.reservations.confirmed_parties} 檯共 ${w.reservations.total_covers} 位 · 重點 VIP ${w.reservations.vip_count} 檯 · 兩輪翻檯預估入座率 ${w.reservations.estimated_turn_utilization_pct}%</p>
        </div>
      </div>
      <div class="table-wrap ops-desktop-table"><table class="data-table">
        <thead><tr><th>入座時間</th><th>訂座貴賓</th><th class="num">人數</th><th>忌口 / 廂房服務備註</th><th>狀態</th></tr></thead>
        <tbody>${resRows}</tbody>
      </table></div>
      <div class="ops-mobile-cards">${resCards || '<p class="muted-text">今晚暫無訂座記錄。</p>'}</div>
    </div>
    <div class="surface-block">
      <div class="block-head">
        <div>
          <h2 class="section-title">OpenRice 開飯喇 / Google / Instagram 口碑管理（均分 ${w.reviews.average_rating}★）</h2>
          <p class="muted-text">未回覆 ${w.reviews.unanswered_count} 則（當中重點中差評 ${w.reviews.negative_unanswered_count} 則）</p>
        </div>
        <button class="btn btn-secondary btn-sm" onclick="triggerPlaybook('guest_reputation_sweep')">起草優先食評回覆</button>
      </div>
      <div class="approval-grid">${revRows}</div>
    </div>
  `;
}

const DEFAULT_ROLES = ["大廚 / 總廚", "炒鍋師傅", "樓面侍應", "水吧 / 調酒師"];
const DAYPART_PRESETS = {
  午市: { start: "11:00", end: "15:00" },
  晚市: { start: "16:30", end: "23:00" },
  全日: { start: "11:00", end: "22:00" },
};

function renderSchedulingPane() {
  const w = state.workspace;
  if (!w || !w.scheduling) return;
  const sched = w.scheduling;
  const shifts = sched.shifts || [];
  const staff = sched.staff || [];
  const weekDays = sched.week_days || [];
  const canEdit = state.user?.role === "owner" && state.user?.tenant_slug === state.activeSlug;

  // Build ordered list of roles (default 4 + any custom roles)
  const roleSet = new Set(DEFAULT_ROLES);
  shifts.forEach((s) => roleSet.add(s.role));
  staff.forEach((m) => roleSet.add(m.role));
  const roles = Array.from(roleSet);

  // 1) Original list view rows (top section for direct comparison)
  const shiftRows = shifts
    .map(
      (s) => `
      <tr>
        <td class="mono">${escapeHtml(s.shift_date)} · ${escapeHtml(s.daypart)}</td>
        <td><strong>${escapeHtml(s.role)}</strong></td>
        <td class="mono">${escapeHtml(s.start_time)}–${escapeHtml(s.end_time)}（${s.hours}h）</td>
        <td>${escapeHtml(s.staff_name || "待編配")}</td>
        <td><span class="tag ${escapeHtml(s.status)}">${escapeHtml(labelOf("shiftStatus", s.status))}</span></td>
        <td class="num">${fmtMoney(s.estimated_cost)}</td>
        <td class="muted-text">${escapeHtml(s.notes)}</td>
      </tr>`
    )
    .join("");

  // 2) Weekly grid grouping & daily totals
  const byDayRole = new Map();
  const dayStats = new Map();
  weekDays.forEach((d) => dayStats.set(d.date, { count: 0, gaps: 0, cost: 0 }));
  shifts.forEach((s) => {
    const key = `${s.shift_date}::${s.role}`;
    if (!byDayRole.has(key)) byDayRole.set(key, []);
    byDayRole.get(key).push(s);
    const st = dayStats.get(s.shift_date);
    if (st) {
      st.count += 1;
      if (s.status === "open_gap" || s.status === "callout") st.gaps += 1;
      if (s.status === "scheduled" || s.status === "covered") st.cost += Number(s.estimated_cost || 0);
    }
  });

  // Sort staff options with matching role first
  const buildStaffOptions = (role, selectedId) => {
    const sorted = [...staff].sort((a, b) => {
      const aMatch = a.role === role ? 0 : 1;
      const bMatch = b.role === role ? 0 : 1;
      if (aMatch !== bMatch) return aMatch - bMatch;
      return a.hours_scheduled_this_week - b.hours_scheduled_this_week;
    });
    const opts = [`<option value="" ${!selectedId ? "selected" : ""}>— 待補空缺 —</option>`];
    sorted.forEach((m) => {
      const otFlag = m.hours_scheduled_this_week >= 40 ? " · OT" : "";
      const roleNote = m.role === role ? "" : ` [${m.role}]`;
      opts.push(
        `<option value="${escapeHtml(m.id)}" ${m.id === selectedId ? "selected" : ""}>${escapeHtml(m.name)} (${m.hours_scheduled_this_week}h${otFlag})${escapeHtml(roleNote)}</option>`
      );
    });
    return opts.join("");
  };

  // Inline add-shift composer
  const comp = state.shiftComposer;
  const activeDate = comp.date || (weekDays[0]?.date ?? "");
  const composerHtml =
    canEdit && comp.open
      ? `
      <form id="shift-add-form" class="shift-composer">
        <div class="shift-composer-head">
          <strong>新增每週更表班次</strong>
          <button type="button" class="btn btn-secondary btn-sm" id="btn-close-shift-composer">收起</button>
        </div>
        <div class="shift-composer-grid">
          <label>日期
            <select id="sc-date" required>
              ${weekDays
                .map(
                  (d) =>
                    `<option value="${escapeHtml(d.date)}" ${d.date === activeDate ? "selected" : ""}>${escapeHtml(d.weekday)} ${escapeHtml(d.label)}${d.is_today ? "（今日）" : ""}</option>`
                )
                .join("")}
            </select>
          </label>
          <label>崗位
            <select id="sc-role" required>
              ${roles.map((r) => `<option value="${escapeHtml(r)}" ${r === comp.role ? "selected" : ""}>${escapeHtml(r)}</option>`).join("")}
            </select>
          </label>
          <label>餐段
            <select id="sc-daypart">
              ${["午市", "晚市", "全日"]
                .map((dp) => `<option value="${dp}" ${dp === comp.daypart ? "selected" : ""}>${dp}</option>`)
                .join("")}
            </select>
          </label>
          <label>開始時間
            <input id="sc-start" type="time" value="${escapeHtml(comp.start_time)}" required />
          </label>
          <label>結束時間
            <input id="sc-end" type="time" value="${escapeHtml(comp.end_time)}" required />
          </label>
          <label>指派員工（可留空待補）
            <select id="sc-staff">
              ${buildStaffOptions(comp.role, comp.staff_member_id)}
            </select>
          </label>
        </div>
        <div class="shift-composer-foot">
          <input id="sc-notes" type="text" placeholder="備註（例如：週末翻檯加人、頂替病假…）" value="${escapeHtml(comp.notes)}" />
          <button type="submit" class="btn btn-primary btn-sm" id="btn-submit-shift">加入更表</button>
        </div>
      </form>
    `
      : "";

  // Calendar grid headers
  const dayHeadersHtml = weekDays
    .map((d) => {
      const st = dayStats.get(d.date) || { count: 0, gaps: 0, cost: 0 };
      return `
        <th class="roster-day-th ${d.is_today ? "is-today" : ""}">
          <div class="roster-day-top">
            <span class="roster-weekday">${escapeHtml(d.weekday)}</span>
            <span class="mono roster-date">${escapeHtml(d.label)}</span>
            ${d.is_today ? '<span class="roster-today-pill">今日</span>' : ""}
          </div>
          <div class="roster-day-meta mono">
            <span>${st.count} 更${st.gaps > 0 ? ` · <strong class="roster-gap-num">${st.gaps} 缺</strong>` : ""}</span>
            <span>${fmtMoneyInt(st.cost)}</span>
          </div>
        </th>`;
    })
    .join("");

  // Calendar grid rows
  const gridRowsHtml = roles
    .map((role) => {
      const cells = weekDays
        .map((d) => {
          const list = byDayRole.get(`${d.date}::${role}`) || [];
          const cards = list
            .map((s) => {
              const isAlert = s.status === "callout" || s.status === "open_gap";
              const daypartClass = s.daypart === "午市" ? "lunch" : s.daypart === "全日" ? "fullday" : "dinner";
              return `
                <div class="shift-card status-${escapeHtml(s.status)}">
                  <div class="shift-card-top">
                    <span class="shift-dp ${daypartClass}">${escapeHtml(s.daypart)}</span>
                    <span class="mono shift-time">${escapeHtml(s.start_time)}–${escapeHtml(s.end_time)}</span>
                    ${
                      canEdit
                        ? `<button type="button" class="shift-del-btn" data-delete-shift="${escapeHtml(s.shift_id)}" title="刪除此班次">×</button>`
                        : ""
                    }
                  </div>
                  ${
                    canEdit
                      ? `<select class="shift-staff-select ${isAlert ? "is-unassigned" : ""}" data-assign-shift="${escapeHtml(s.shift_id)}" aria-label="指派當值員工">
                           ${buildStaffOptions(s.role, s.staff_member_id || "")}
                         </select>`
                      : `<div class="shift-staff-readonly">${escapeHtml(s.staff_name || "待編配")}</div>`
                  }
                  <div class="shift-card-foot">
                    <span class="tag ${escapeHtml(s.status)}">${escapeHtml(labelOf("shiftStatus", s.status))}</span>
                    <span class="mono muted-text">${s.hours}h · ${fmtMoneyInt(s.estimated_cost)}</span>
                  </div>
                  ${s.notes ? `<div class="shift-note" title="${escapeHtml(s.notes)}">${escapeHtml(s.notes)}</div>` : ""}
                </div>`;
            })
            .join("");

          const addBtn = canEdit
            ? `<button type="button" class="roster-cell-add" data-add-date="${escapeHtml(d.date)}" data-add-role="${escapeHtml(role)}">+ 排班</button>`
            : "";

          return `<td class="roster-cell ${d.is_today ? "is-today" : ""}">${cards}${addBtn}</td>`;
        })
        .join("");

      return `
        <tr>
          <th class="roster-role-th">
            <div class="roster-role-name">${escapeHtml(role)}</div>
            <div class="muted-text" style="font-size:11px;">${staff.filter((m) => m.role === role).length} 名員工</div>
          </th>
          ${cells}
        </tr>`;
    })
    .join("");

  // Staff weekly hours & OT summary strip (with real employee management actions for owners)
  const se = state.staffEditor;
  const roleDatalistOptions = roles.map((r) => `<option value="${escapeHtml(r)}"></option>`).join("");
  const staffEditorHtml =
    canEdit && se.open
      ? `
      <form id="staff-editor-form" class="shift-composer staff-editor-form">
        <div class="shift-composer-head">
          <strong>${se.mode === "edit" ? "編輯員工資料" : "新增餐廳真實員工"}</strong>
          <button type="button" class="btn btn-secondary btn-sm" id="btn-close-staff-editor">收起</button>
        </div>
        <div class="shift-composer-grid">
          <label>員工姓名
            <input id="se-name" type="text" placeholder="例如：阿傑 / Alex Wong" value="${escapeHtml(se.name)}" required />
          </label>
          <label>崗位（可輸入自訂崗位）
            <input id="se-role" type="text" list="roster-roles-datalist" placeholder="例如：樓面侍應、收銀員、壽司師傅" value="${escapeHtml(se.role)}" required />
            <datalist id="roster-roles-datalist">${roleDatalistOptions}</datalist>
          </label>
          <label>時薪（HK$/h）
            <input id="se-rate" type="number" step="1" min="1" max="2000" value="${escapeHtml(se.hourly_rate)}" required />
          </label>
          <label>每週工時上限（h）
            <input id="se-max-hours" type="number" step="0.5" min="1" max="100" value="${escapeHtml(se.max_weekly_hours)}" required />
          </label>
          <label>WhatsApp / 聯絡電話
            <input id="se-phone" type="text" placeholder="+852-9123-4567" value="${escapeHtml(se.phone)}" />
          </label>
        </div>
        <div class="shift-composer-foot">
          <span class="muted-text" style="font-size:12px;">儲存後即可於每週更表下拉選單及首頁 AI 對話排班即時指派此員工。</span>
          <button type="submit" class="btn btn-primary btn-sm" id="btn-submit-staff">${se.mode === "edit" ? "儲存修改" : "加入員工名單"}</button>
        </div>
      </form>
    `
      : "";

  const staffCardsHtml = staff.length
    ? staff
        .map((m) => {
          const pct = Math.min(100, Math.round((m.hours_scheduled_this_week / Math.max(1, m.max_weekly_hours)) * 100));
          const otHours = Math.max(0, +(m.hours_scheduled_this_week - 40).toFixed(1));
          const nearCap = m.hours_scheduled_this_week >= m.max_weekly_hours - 2 && otHours === 0;
          const fillClass = otHours > 0 ? "danger" : nearCap ? "warn" : "ok";
          return `
            <div class="staff-hour-card">
              <div class="staff-hour-top">
                <div>
                  <strong>${escapeHtml(m.name)}</strong>
                  <span class="muted-text" style="font-size:11.5px;"> · ${escapeHtml(m.role)}</span>
                </div>
                ${
                  otHours > 0
                    ? `<span class="tag danger">OT +${otHours}h</span>`
                    : nearCap
                      ? `<span class="tag warn">接近上限</span>`
                      : `<span class="tag ok">正常</span>`
                }
              </div>
              <div class="staff-hour-bar">
                <div class="staff-hour-fill ${fillClass}" style="width:${pct}%"></div>
              </div>
              <div class="staff-hour-meta mono">
                <span>本週 ${m.hours_scheduled_this_week} / ${m.max_weekly_hours}h</span>
                <span>${fmtMoneyInt(m.hourly_rate)}/h</span>
              </div>
              ${
                canEdit
                  ? `<div class="staff-card-actions">
                       <span class="mono muted-text" style="font-size:11px;">${escapeHtml(m.phone || "")}</span>
                       <div style="display:flex; gap:6px;">
                         <button type="button" class="text-link staff-act-btn" data-edit-staff="${escapeHtml(m.id)}">編輯</button>
                         <button type="button" class="text-link staff-act-btn danger-link" data-deactivate-staff="${escapeHtml(m.id)}">停用</button>
                       </div>
                     </div>`
                  : ""
              }
            </div>`;
        })
        .join("")
    : `<div class="mshift-empty">本餐廳尚未登記任何真實員工，點擊上方「+ 新增員工」即可建立團隊並透過更表或 AI 助手安排班次。</div>`;

  // 1b) Mobile cards for original comparison list
  const shiftCardsMobile = shifts
    .map(
      (s) => `
      <article class="ops-mcard ${s.status === "callout" || s.status === "open_gap" ? "is-alert" : ""}">
        <div class="ops-mcard-top">
          <div class="ops-mcard-title">
            <strong>${escapeHtml(s.role)} · ${escapeHtml(s.staff_name || "待編配")}</strong>
            <span class="mono muted-text">${escapeHtml(s.shift_date)} ${escapeHtml(s.daypart)} · ${escapeHtml(s.start_time)}–${escapeHtml(s.end_time)}（${s.hours}h）</span>
          </div>
          <span class="tag ${escapeHtml(s.status)}">${escapeHtml(labelOf("shiftStatus", s.status))}</span>
        </div>
        <div class="ops-mcard-meta">
          <span class="muted-text">${escapeHtml(s.notes || "—")}</span>
          <strong class="mono">${fmtMoney(s.estimated_cost)}</strong>
        </div>
      </article>`
    )
    .join("");

  // 2b) Mobile Day-by-Day Weekly Agenda (default on <= 768px)
  const validMobileDate = weekDays.some((d) => d.date === state.rosterMobileDay)
    ? state.rosterMobileDay
    : weekDays[0]?.date || "";
  state.rosterMobileDay = validMobileDate;
  const activeDayIdx = Math.max(
    0,
    weekDays.findIndex((d) => d.date === validMobileDate)
  );
  const activeDayObj = weekDays[activeDayIdx] || weekDays[0];
  const activeDayStat = (activeDayObj && dayStats.get(activeDayObj.date)) || { count: 0, gaps: 0, cost: 0 };

  const mobileDayPillsHtml = weekDays
    .map((d) => {
      const st = dayStats.get(d.date) || { count: 0, gaps: 0, cost: 0 };
      const isSelected = d.date === validMobileDate;
      return `
        <button type="button" class="roster-day-pill ${isSelected ? "active" : ""} ${d.is_today ? "is-today" : ""}" data-mobile-day="${escapeHtml(d.date)}">
          <span class="rdp-wk">${escapeHtml(d.weekday)}</span>
          <span class="rdp-dt mono">${escapeHtml(d.label)}</span>
          ${
            st.gaps > 0
              ? `<span class="rdp-gap">${st.gaps}缺</span>`
              : `<span class="rdp-cnt">${st.count}更</span>`
          }
        </button>`;
    })
    .join("");

  const mobileRoleGroupsHtml = activeDayObj
    ? roles
        .map((role) => {
          const list = byDayRole.get(`${activeDayObj.date}::${role}`) || [];
          const cardsHtml = list.length
            ? list
                .map((s) => {
                  const isAlert = s.status === "callout" || s.status === "open_gap";
                  const daypartClass = s.daypart === "午市" ? "lunch" : s.daypart === "全日" ? "fullday" : "dinner";
                  return `
                    <div class="mshift-card status-${escapeHtml(s.status)}">
                      <div class="mshift-top">
                        <div class="mshift-time-wrap">
                          <span class="shift-dp ${daypartClass}">${escapeHtml(s.daypart)}</span>
                          <span class="mono mshift-time">${escapeHtml(s.start_time)}–${escapeHtml(s.end_time)}（${s.hours}h）</span>
                        </div>
                        <div class="mshift-right">
                          <span class="tag ${escapeHtml(s.status)}">${escapeHtml(labelOf("shiftStatus", s.status))}</span>
                          ${
                            canEdit
                              ? `<button type="button" class="mshift-del-btn" data-delete-shift="${escapeHtml(s.shift_id)}" aria-label="刪除此班次">×</button>`
                              : ""
                          }
                        </div>
                      </div>
                      ${
                        canEdit
                          ? `<label class="mshift-picker-label">
                               <span>當值員工</span>
                               <select class="mshift-staff-select ${isAlert ? "is-unassigned" : ""}" data-assign-shift="${escapeHtml(s.shift_id)}" aria-label="指派當值員工">
                                 ${buildStaffOptions(s.role, s.staff_member_id || "")}
                               </select>
                             </label>`
                          : `<div class="mshift-readonly">當值：<strong>${escapeHtml(s.staff_name || "待編配")}</strong></div>`
                      }
                      <div class="mshift-foot">
                        <span class="muted-text">${escapeHtml(s.notes || "無額外備註")}</span>
                        <strong class="mono">${fmtMoney(s.estimated_cost)}</strong>
                      </div>
                    </div>`;
                })
                .join("")
            : `<div class="mshift-empty">本日此崗位暫無編更</div>`;

          return `
            <div class="mrole-group">
              <div class="mrole-head">
                <div>
                  <span class="mrole-name">${escapeHtml(role)}</span>
                  <span class="muted-text mrole-sub">${list.length} 更 · ${staff.filter((m) => m.role === role).length} 名員工</span>
                </div>
                ${
                  canEdit
                    ? `<button type="button" class="btn btn-secondary btn-sm roster-cell-add mrole-add-btn" data-add-date="${escapeHtml(activeDayObj.date)}" data-add-role="${escapeHtml(role)}">+ 排班</button>`
                    : ""
                }
              </div>
              <div class="mrole-cards">${cardsHtml}</div>
            </div>`;
        })
        .join("")
    : "";

  const isMobileMatrix = state.rosterMobileMode === "matrix";

  $("ops-scheduling").innerHTML = `
    <!-- 原有設計（頂部保留，方便直接對比） -->
    <div class="surface-block">
      <div class="block-head">
        <div>
          <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
            <h2 class="section-title">近期餐廳更表與請假補位預警</h2>
            <span class="tag">原有清單設計</span>
          </div>
          <p class="muted-text">待補缺口：${sched.open_gaps_count} 更 · 已編更預估人工成本：${fmtMoney(sched.projected_labor_cost_usd)}</p>
        </div>
        <button class="btn btn-secondary btn-sm" onclick="triggerPlaybook('morning_prep_brief')">智能生成補位建議</button>
      </div>
      <div class="table-wrap ops-desktop-table"><table class="data-table">
        <thead><tr><th>日期 / 餐段</th><th>崗位</th><th>更期時段</th><th>當值員工</th><th>狀態</th><th class="num">預估人工</th><th>備註</th></tr></thead>
        <tbody>${shiftRows}</tbody>
      </table></div>
      <div class="ops-mobile-cards ops-mobile-scroll">${shiftCardsMobile || '<p class="muted-text">暫無班次資料。</p>'}</div>
    </div>

    <!-- 新設計：互動式 7 日每週更表（緊接原有頁面下方作對比） -->
    <div class="surface-block weekly-roster-block ${isMobileMatrix ? "mobile-show-matrix" : ""}">
      <div class="block-head">
        <div>
          <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
            <h2 class="section-title">每週互動更表排班矩陣（7 日視圖）</h2>
            <span class="tag ok">新設計對比 · 可即時編排員工</span>
          </div>
          <p class="muted-text">週期：${escapeHtml(sched.window || "")} · 總班次 ${sched.total_shifts} 更 · 待補缺口 ${sched.open_gaps_count} 更 · 預計本週人工 ${fmtMoney(sched.projected_labor_cost_usd)}</p>
        </div>
        <div class="roster-head-actions">
          ${
            canEdit
              ? `<button type="button" class="btn btn-secondary btn-sm" id="btn-goto-agent-scheduling">返回首頁 AI 助手對話編更</button>
                 <button type="button" class="btn btn-primary btn-sm" id="btn-toggle-shift-composer">${comp.open ? "收起新增表單" : "+ 新增班次"}</button>`
              : `<span class="tag warn">創辦人只讀巡檢</span>`
          }
        </div>
      </div>

      ${composerHtml}

      <!-- 手機版視圖切換器（僅於 <= 768px 顯示） -->
      <div class="roster-mobile-modebar" role="tablist" aria-label="手機更表檢視模式">
        <button type="button" class="rmode-btn ${!isMobileMatrix ? "active" : ""}" data-roster-mode="day">按日排班（手機推薦）</button>
        <button type="button" class="rmode-btn ${isMobileMatrix ? "active" : ""}" data-roster-mode="matrix">全週 7 日橫向表</button>
      </div>

      <!-- 手機版：按日互動排班檢視（預設於手機顯示，免橫向拖曳） -->
      <div class="roster-mobile-agenda">
        <div class="roster-day-pills" role="tablist" aria-label="選擇星期日期">
          ${mobileDayPillsHtml}
        </div>
        ${
          activeDayObj
            ? `
          <div class="roster-day-summary">
            <button type="button" class="rday-nav-btn" id="btn-prev-mobile-day" ${activeDayIdx <= 0 ? "disabled" : ""} aria-label="前一日">‹</button>
            <div class="rday-summary-mid">
              <div class="rday-summary-title">
                <strong>${escapeHtml(activeDayObj.weekday)} ${escapeHtml(activeDayObj.label)}</strong>
                ${activeDayObj.is_today ? '<span class="roster-today-pill">今日</span>' : ""}
              </div>
              <div class="rday-summary-meta mono">
                ${activeDayStat.count} 更${activeDayStat.gaps > 0 ? ` · <strong class="roster-gap-num">${activeDayStat.gaps} 缺口</strong>` : " · 齊人"} · ${fmtMoneyInt(activeDayStat.cost)}
              </div>
            </div>
            <button type="button" class="rday-nav-btn" id="btn-next-mobile-day" ${activeDayIdx >= weekDays.length - 1 ? "disabled" : ""} aria-label="後一日">›</button>
          </div>`
            : ""
        }
        <div class="roster-mobile-roles">
          ${mobileRoleGroupsHtml}
        </div>
      </div>

      <!-- 桌面版：完整 7 日 × 崗位橫向矩陣 -->
      <div class="roster-scroll">
        <table class="weekly-roster-table">
          <thead>
            <tr>
              <th class="roster-corner-th">崗位 / 日期</th>
              ${dayHeadersHtml}
            </tr>
          </thead>
          <tbody>
            ${gridRowsHtml}
          </tbody>
        </table>
      </div>

      <div class="staff-hours-section">
        <div class="staff-section-head">
          <div class="eyebrow">真實員工名單與本週工時監察（超過 40h 觸發 1.5× 加班費提示）</div>
          ${
            canEdit
              ? `<button type="button" class="btn btn-secondary btn-sm" id="btn-open-add-staff">${se.open && se.mode === "create" ? "收起新增員工" : "+ 新增員工"}</button>`
              : ""
          }
        </div>
        ${staffEditorHtml}
        <div class="staff-hours-grid">
          ${staffCardsHtml}
        </div>
      </div>
    </div>
  `;

  // Bind mobile day-navigation & view-mode controls (available to both owners and read-only Founder)
  $("ops-scheduling").querySelectorAll("[data-roster-mode]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.rosterMobileMode = btn.dataset.rosterMode;
      renderSchedulingPane();
    });
  });

  $("ops-scheduling").querySelectorAll("[data-mobile-day]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.rosterMobileDay = btn.dataset.mobileDay;
      renderSchedulingPane();
    });
  });

  const prevDayBtn = $("btn-prev-mobile-day");
  if (prevDayBtn && activeDayIdx > 0) {
    prevDayBtn.addEventListener("click", () => {
      state.rosterMobileDay = weekDays[activeDayIdx - 1].date;
      renderSchedulingPane();
    });
  }

  const nextDayBtn = $("btn-next-mobile-day");
  if (nextDayBtn && activeDayIdx < weekDays.length - 1) {
    nextDayBtn.addEventListener("click", () => {
      state.rosterMobileDay = weekDays[activeDayIdx + 1].date;
      renderSchedulingPane();
    });
  }

  if (!canEdit) return;

  const gotoAgentBtn = $("btn-goto-agent-scheduling");
  if (gotoAgentBtn) {
    gotoAgentBtn.addEventListener("click", focusFrontPageAgent);
  }

  // Bind interactive handlers for owner
  const toggleBtn = $("btn-toggle-shift-composer");
  if (toggleBtn) {
    toggleBtn.addEventListener("click", () => {
      state.shiftComposer.open = !state.shiftComposer.open;
      if (state.shiftComposer.open) {
        state.shiftComposer.date = state.rosterMobileDay || state.shiftComposer.date || weekDays[0]?.date || "";
      }
      renderSchedulingPane();
    });
  }

  const closeBtn = $("btn-close-shift-composer");
  if (closeBtn) {
    closeBtn.addEventListener("click", () => {
      state.shiftComposer.open = false;
      renderSchedulingPane();
    });
  }

  $("ops-scheduling").querySelectorAll(".roster-cell-add").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.shiftComposer.open = true;
      state.shiftComposer.date = btn.dataset.addDate;
      state.shiftComposer.role = btn.dataset.addRole;
      state.shiftComposer.staff_member_id = "";
      renderSchedulingPane();
      const form = $("shift-add-form");
      if (form) form.scrollIntoView({ behavior: "smooth", block: "nearest" });
    });
  });

  const daypartEl = $("sc-daypart");
  if (daypartEl) {
    daypartEl.addEventListener("change", (e) => {
      const preset = DAYPART_PRESETS[e.target.value];
      state.shiftComposer.daypart = e.target.value;
      if (preset) {
        state.shiftComposer.start_time = preset.start;
        state.shiftComposer.end_time = preset.end;
        if ($("sc-start")) $("sc-start").value = preset.start;
        if ($("sc-end")) $("sc-end").value = preset.end;
      }
    });
  }

  const roleEl = $("sc-role");
  if (roleEl) {
    roleEl.addEventListener("change", (e) => {
      state.shiftComposer.role = e.target.value;
      if ($("sc-staff")) {
        $("sc-staff").innerHTML = buildStaffOptions(e.target.value, "");
      }
    });
  }

  const addForm = $("shift-add-form");
  if (addForm) {
    addForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = $("btn-submit-shift");
      btn.disabled = true;
      btn.textContent = "儲存中…";
      try {
        const payload = {
          shift_date: $("sc-date").value,
          role: $("sc-role").value,
          daypart: $("sc-daypart").value,
          start_time: $("sc-start").value,
          end_time: $("sc-end").value,
          staff_member_id: $("sc-staff").value || null,
          notes: $("sc-notes").value.trim(),
        };
        const res = await api(`/api/tenants/${state.activeSlug}/shifts`, {
          method: "POST",
          body: JSON.stringify(payload),
        });
        state.workspace.scheduling = res.scheduling;
        state.shiftComposer.open = false;
        state.shiftComposer.notes = "";
        state.shiftComposer.staff_member_id = "";
        renderOwnerKpis();
        renderSchedulingPane();
        showToast("已新增班次並同步更新更表與員工工時。");
      } catch (err) {
        showToast(`新增班次失敗：${err.message}`);
      } finally {
        if ($("btn-submit-shift")) {
          $("btn-submit-shift").disabled = false;
          $("btn-submit-shift").textContent = "加入更表";
        }
      }
    });
  }

  $("ops-scheduling").querySelectorAll("[data-assign-shift]").forEach((sel) => {
    sel.addEventListener("change", async (e) => {
      const shiftId = sel.dataset.assignShift;
      const staffMemberId = e.target.value || null;
      sel.disabled = true;
      try {
        const res = await api(`/api/tenants/${state.activeSlug}/shifts/${shiftId}`, {
          method: "PATCH",
          body: JSON.stringify({ staff_member_id: staffMemberId }),
        });
        state.workspace.scheduling = res.scheduling;
        renderOwnerKpis();
        renderSchedulingPane();
        showToast(staffMemberId ? `已安排「${res.shift.staff_name}」當值並更新本週工時。` : "已取消當值人手，班次轉為待補空缺。");
      } catch (err) {
        showToast(`編更更新失敗：${err.message}`);
        renderSchedulingPane();
      }
    });
  });

  $("ops-scheduling").querySelectorAll("[data-delete-shift]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const shiftId = btn.dataset.deleteShift;
      btn.disabled = true;
      try {
        const res = await api(`/api/tenants/${state.activeSlug}/shifts/${shiftId}`, {
          method: "DELETE",
        });
        state.workspace.scheduling = res.scheduling;
        renderOwnerKpis();
        renderSchedulingPane();
        showToast("已刪除班次並歸還該員工本週工時。");
      } catch (err) {
        showToast(`刪除班次失敗：${err.message}`);
        btn.disabled = false;
      }
    });
  });

  // Real employee management handlers (owner-only)
  const addStaffBtn = $("btn-open-add-staff");
  if (addStaffBtn) {
    addStaffBtn.addEventListener("click", () => {
      const wasCreateOpen = state.staffEditor.open && state.staffEditor.mode === "create";
      state.staffEditor = {
        open: !wasCreateOpen,
        mode: "create",
        id: null,
        name: "",
        role: "樓面侍應",
        hourly_rate: 75,
        max_weekly_hours: 40,
        phone: "",
      };
      renderSchedulingPane();
      if (state.staffEditor.open) {
        $("staff-editor-form")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }
    });
  }

  const closeStaffBtn = $("btn-close-staff-editor");
  if (closeStaffBtn) {
    closeStaffBtn.addEventListener("click", () => {
      state.staffEditor.open = false;
      renderSchedulingPane();
    });
  }

  $("ops-scheduling").querySelectorAll("[data-edit-staff]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const member = staff.find((m) => m.id === btn.dataset.editStaff);
      if (!member) return;
      state.staffEditor = {
        open: true,
        mode: "edit",
        id: member.id,
        name: member.name,
        role: member.role,
        hourly_rate: member.hourly_rate,
        max_weekly_hours: member.max_weekly_hours,
        phone: member.phone || "",
      };
      renderSchedulingPane();
      $("staff-editor-form")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
    });
  });

  $("ops-scheduling").querySelectorAll("[data-deactivate-staff]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const member = staff.find((m) => m.id === btn.dataset.deactivateStaff);
      if (!member) return;
      if (!window.confirm(`確定停用員工「${member.name}」？其未來已排班次將自動轉為待補空缺。`)) return;
      btn.disabled = true;
      try {
        const res = await api(`/api/tenants/${state.activeSlug}/staff/${member.id}`, {
          method: "DELETE",
        });
        state.workspace.scheduling = res.scheduling;
        if (state.staffEditor.id === member.id) state.staffEditor.open = false;
        renderDynamicScheduleChips();
        renderOwnerKpis();
        renderSchedulingPane();
        showToast(`已停用員工「${member.name}」並同步更新更表。`);
      } catch (err) {
        showToast(`停用失敗：${err.message}`);
        btn.disabled = false;
      }
    });
  });

  const staffForm = $("staff-editor-form");
  if (staffForm) {
    staffForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const submitBtn = $("btn-submit-staff");
      submitBtn.disabled = true;
      submitBtn.textContent = "儲存中…";
      try {
        const payload = {
          name: $("se-name").value.trim(),
          role: $("se-role").value.trim(),
          hourly_rate: Number($("se-rate").value),
          max_weekly_hours: Number($("se-max-hours").value),
          phone: $("se-phone").value.trim(),
        };
        const isEdit = state.staffEditor.mode === "edit" && state.staffEditor.id;
        const url = isEdit
          ? `/api/tenants/${state.activeSlug}/staff/${state.staffEditor.id}`
          : `/api/tenants/${state.activeSlug}/staff`;
        const res = await api(url, {
          method: isEdit ? "PATCH" : "POST",
          body: JSON.stringify(payload),
        });
        state.workspace.scheduling = res.scheduling;
        state.staffEditor.open = false;
        renderDynamicScheduleChips();
        renderOwnerKpis();
        renderSchedulingPane();
        showToast(
          isEdit
            ? `已更新員工「${res.staff_member.name}」資料。`
            : `已新增員工「${res.staff_member.name}」（${res.staff_member.role}），現可即時編更或以 AI 對話指派！`
        );
      } catch (err) {
        showToast(`儲存員工失敗：${err.message}`);
      } finally {
        if ($("btn-submit-staff")) {
          $("btn-submit-staff").disabled = false;
          $("btn-submit-staff").textContent = state.staffEditor.mode === "edit" ? "儲存修改" : "加入員工名單";
        }
      }
    });
  }
}

function renderPolicyAndAudit() {
  const t = state.workspace.tenant;
  $("pol-autonomy").value = t.autonomy_mode;
  $("pol-po-limit").value = t.auto_approve_po_limit;
  $("pol-food-target").value = t.target_food_cost_pct;
  $("pol-labor-target").value = t.target_labor_cost_pct;
  $("pol-prime-target").value = t.target_prime_cost_pct;
  $("pol-budget").value = t.monthly_llm_budget_usd;
  $("pol-provider").value = t.llm_provider;
  $("pol-guest-approval").checked = Boolean(t.require_approval_for_guest_comms);
  $("pol-ot-approval").checked = Boolean(t.require_approval_for_overtime);

  const statusEl = $("llm-provider-status");
  if (statusEl && state.health) {
    const configured = state.health.configured_llm_providers || [];
    const models = state.health.llm_models || {};
    if (configured.length) {
      const listTxt = configured
        .map((p) => `${labelOf("provider", p)}${models[p] ? ` (${models[p]})` : ""}`)
        .join("、");
      const warnMissing =
        t.llm_provider !== "auto" && t.llm_provider !== "demo" && !configured.includes(t.llm_provider)
          ? ` ⚠️ 所選「${labelOf("provider", t.llm_provider)}」未設定伺服器 API Key，將暫時回退演示引擎。`
          : "";
      statusEl.textContent = `已配置實戰大模型：${listTxt}。${warnMissing}`;
    } else {
      statusEl.textContent =
        "目前伺服器尚未設定實戰大模型 API Key（正使用演示引擎）。於環境變數設定 ANTHROPIC_API_KEY、OPENAI_API_KEY、GEMINI_API_KEY、DEEPSEEK_API_KEY 或 DASHSCOPE_API_KEY 後即可無縫切換真實大模型執行排班與營運。";
    }
  }

  const audits = state.workspace.audit_logs || [];
  $("audit-log-list").innerHTML = audits
    .slice(0, 12)
    .map(
      (a) => `
      <div class="mini-item" style="cursor:default;">
        <div class="mini-title">${escapeHtml(a.action)}</div>
        <div class="mini-meta">
          <span>${escapeHtml(a.actor)} · ${escapeHtml(labelOf("domain", a.domain))}</span>
          <span class="mono">${escapeHtml((a.created_at || "").slice(11, 19))}Z</span>
        </div>
      </div>`
    )
    .join("");
}

function renderFounderView() {
  const f = state.founderData;
  if (!f) return;
  const s = f.fleet_summary;

  $("founder-kpi-strip").innerHTML = `
    <div class="kpi-cell">
      <div class="eyebrow">合作活躍餐廳</div>
      <div class="kpi-value mono">${s.active_customers} / ${s.target_cohort_cap} 間</div>
      <div class="kpi-meta">一人公司香港種子客群容量</div>
    </div>
    <div class="kpi-cell">
      <div class="eyebrow">月度訂閱收入 (MRR)</div>
      <div class="kpi-value mono ok">${fmtMoneyInt(s.monthly_recurring_revenue_usd)}</div>
      <div class="kpi-meta">均價 ${fmtMoneyInt(s.monthly_recurring_revenue_usd / Math.max(1, s.active_customers))}/店/月</div>
    </div>
    <div class="kpi-cell">
      <div class="eyebrow">月度 AI 算力成本</div>
      <div class="kpi-value mono">${fmtMoney(s.monthly_llm_cogs_usd)}</div>
      <div class="kpi-meta">SaaS 綜合毛利率 ${s.estimated_ai_gross_margin_pct}%</div>
    </div>
    <div class="kpi-cell">
      <div class="eyebrow">全線平均核心成本率</div>
      <div class="kpi-value mono">${s.fleet_avg_prime_cost_pct}%</div>
      <div class="kpi-meta">累計執行智能體 ${s.total_agent_runs} 次</div>
    </div>
    <div class="kpi-cell">
      <div class="eyebrow">全線待老闆批核</div>
      <div class="kpi-value mono ${s.total_pending_approvals > 0 ? "warn" : "ok"}">${s.total_pending_approvals} 項</div>
      <div class="kpi-meta">分佈於各獨立餐廳隊列</div>
    </div>
  `;

  $("founder-tenants-tbody").innerHTML = (f.tenants || [])
    .map(
      (t) => `
      <tr>
        <td>
          <strong>${escapeHtml(t.name)}</strong><br />
          <span class="muted-text">${escapeHtml(t.owner_name)} · ${escapeHtml(t.owner_email)} · ${escapeHtml(t.city)}</span><br />
          <span class="mono muted-text" style="font-size:11px;">專屬入口：${escapeHtml(t.login_url)}</span>
        </td>
        <td><span class="tag ${escapeHtml(t.health_status)}">${escapeHtml(labelOf("health", t.health_status))}</span></td>
        <td class="num">${fmtMoneyInt(t.weekly_sales_usd)}</td>
        <td class="num">${t.prime_cost_pct}% <span class="muted-text">/ ${t.target_prime_cost_pct}%</span></td>
        <td class="num">${t.below_par_skus}</td>
        <td class="num">${t.pending_approvals}</td>
        <td class="num">${fmtMoney(t.monthly_llm_spend_usd)}</td>
        <td class="num">${fmtMoneyInt(t.monthly_plan_mrr_usd)}</td>
        <td><button class="btn btn-secondary btn-sm" data-open-tenant="${escapeHtml(t.slug)}">巡檢</button></td>
      </tr>`
    )
    .join("");

  $("founder-tenants-tbody").querySelectorAll("[data-open-tenant]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const slug = btn.dataset.openTenant;
      resetWorkspaceUiState();
      $("tenant-select").value = slug;
      await loadWorkspace(slug);
      switchView("agent");
    });
  });
}

window.triggerPlaybook = triggerPlaybook;

let deferredInstallPrompt = null;
window.addEventListener("beforeinstallprompt", (e) => {
  e.preventDefault();
  deferredInstallPrompt = e;
  const btn = $("btn-install-pwa");
  if (btn) btn.classList.remove("hidden");
});

window.installPwaApp = async function () {
  if (!deferredInstallPrompt) return;
  deferredInstallPrompt.prompt();
  const { outcome } = await deferredInstallPrompt.userChoice;
  deferredInstallPrompt = null;
  const btn = $("btn-install-pwa");
  if (btn) btn.classList.add("hidden");
  if (outcome === "accepted") showToast("已加入主畫面 App！");
};

if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(() => {});
  });
}

document.addEventListener("DOMContentLoaded", init);
