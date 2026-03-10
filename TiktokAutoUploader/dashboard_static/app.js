const $ = (id) => document.getElementById(id);

const appState = {
  data: null,
  preview: null,
  videoId: "",
  segments: [],
  selectedSegments: new Set(),
  selectedProjectClips: {},
  accountSelections: {
    linkAccounts: new Set(),
    projectAccounts: new Set(),
  },
  bootstrappedForms: false,
};

const THUMB_PLACEHOLDER =
  "data:image/svg+xml;charset=UTF-8," +
  encodeURIComponent(
    "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 640 360'><rect width='640' height='360' fill='#f0e2cf'/><circle cx='520' cy='90' r='52' fill='#e3b686'/><path d='M0 275c84-54 150-81 198-81 63 0 119 33 176 33 54 0 110-25 266-99v232H0z' fill='#d26a43'/><path d='M0 286c108-19 194-29 258-29 118 0 182 34 382 103H0z' fill='#1f8a7e'/></svg>"
  );

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function debounce(fn, wait) {
  let timer = null;
  return (...args) => {
    if (timer) clearTimeout(timer);
    timer = setTimeout(() => fn(...args), wait);
  };
}

function toast(message, isError = false) {
  const el = $("toast");
  el.textContent = message;
  el.classList.remove("hidden");
  el.style.background = isError ? "rgba(183, 54, 45, 0.95)" : "rgba(31, 26, 19, 0.95)";
  clearTimeout(toast._timer);
  toast._timer = setTimeout(() => el.classList.add("hidden"), 3200);
}

async function apiRequest(url, options = {}) {
  const { body, method = "GET" } = options;
  const init = { method, headers: {} };
  if (body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  const res = await fetch(url, init);
  const data = await res.json().catch(() => ({}));
  if (!res.ok || data.ok === false) {
    throw new Error(data.error || `HTTP ${res.status}`);
  }
  return data;
}

function defaultDateTimeLocal(minutes = 30) {
  const date = new Date(Date.now() + minutes * 60000);
  const local = new Date(date.getTime() - date.getTimezoneOffset() * 60000);
  return local.toISOString().slice(0, 16);
}

function formatDateTime(value) {
  if (!value) return "-";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString("pt-BR", {
    day: "2-digit",
    month: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function formatBytes(value) {
  const size = Number(value || 0);
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${Math.round(size / 1024)} KB`;
  return `${(size / (1024 * 1024)).toFixed(1)} MB`;
}

function formatSeconds(value) {
  const total = Math.max(0, Math.round(Number(value || 0)));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

function segmentKey(segment) {
  return `${Math.round(Number(segment.start || 0) * 1000)}:${Math.round(Number(segment.duration || 0) * 1000)}`;
}

function statusLabel(status) {
  return {
    queued: "Na fila",
    pending: "Pendente",
    running: "Rodando",
    processing: "Processando",
    dispatching: "Despachando",
    uploading: "Enviando",
    ready: "Pronto",
    empty: "Sem clips",
    done: "Concluido",
    posted: "Postado",
    scheduled_on_tiktok: "Agendado no TikTok",
    error: "Erro",
    cancelled: "Cancelado",
    logging_in: "Logando",
    login_error: "Erro no login",
    missing_cookie: "Cookie ausente",
  }[status] || status;
}

function statusClass(status) {
  return status || "muted";
}

function setActiveTab(tab) {
  document.querySelectorAll(".tabBtn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tab === tab);
  });
  document.querySelectorAll(".tabPanel").forEach((panel) => {
    panel.classList.toggle("active", panel.dataset.panel === tab);
  });
}

function openModal(title, contentNode) {
  $("modalTitle").textContent = title || "Preview";
  const body = $("modalBody");
  body.innerHTML = "";
  body.appendChild(contentNode);
  $("modal").classList.remove("hidden");
}

function closeModal() {
  $("modal").classList.add("hidden");
  $("modalBody").innerHTML = "";
}

function openClipPreview(title, url) {
  const video = document.createElement("video");
  video.src = url;
  video.controls = true;
  video.autoplay = true;
  video.playsInline = true;
  openModal(title, video);
}

function openYouTubeSegment(title, videoId, start, duration) {
  const iframe = document.createElement("iframe");
  const end = Math.round(Number(start || 0) + Number(duration || 0));
  iframe.src = `https://www.youtube.com/embed/${encodeURIComponent(videoId)}?start=${Math.round(start || 0)}&end=${end}&autoplay=1&rel=0`;
  iframe.allow = "accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture";
  iframe.allowFullscreen = true;
  openModal(title, iframe);
}

function renderSummary(summary) {
  $("sumAccounts").textContent = summary.accounts || 0;
  $("sumProjects").textContent = summary.projects || 0;
  $("sumPending").textContent = summary.pending_uploads || 0;
  $("sumRunning").textContent = summary.running_jobs || 0;
}

function renderPreview(preview) {
  const box = $("previewBox");
  if (!preview) {
    box.classList.add("hidden");
    return;
  }
  box.classList.remove("hidden");
  $("previewTitle").textContent = preview.title || "Sem titulo";
  $("previewSub").textContent = [preview.uploader, preview.duration ? formatSeconds(preview.duration) : ""].filter(Boolean).join(" • ");
  if (preview.thumbnail) $("previewThumb").src = preview.thumbnail;
}

function renderSegments() {
  const root = $("segmentsList");
  if (!appState.segments.length) {
    root.className = "segmentList emptyState";
    root.textContent = "Cole uma URL e clique em \"Ler heatmap\".";
    return;
  }
  root.className = "segmentList";
  root.innerHTML = appState.segments
    .map((segment, index) => {
      const key = segmentKey(segment);
      const selected = appState.selectedSegments.has(key) ? "selected" : "";
      const thumb = appState.preview?.thumbnail || THUMB_PLACEHOLDER;
      const start = Number(segment.start || 0);
      const duration = Number(segment.duration || 0);
      return `
        <article class="segment ${selected}" data-segment-key="${escapeHtml(key)}">
          <img class="segmentThumb" src="${escapeHtml(thumb)}" alt="" />
          <div class="segmentMain">
            <div class="segmentTitle">#${index + 1} • ${formatSeconds(start)} ate ${formatSeconds(start + duration)}</div>
            <div class="segmentMeta">Duracao ${Math.round(duration)}s • score ${(Number(segment.score || 0)).toFixed(2)}</div>
          </div>
          <div class="segmentSide">
            <button class="btn ghost smallBtn" type="button" data-segment-preview="${escapeHtml(key)}">Preview</button>
          </div>
        </article>
      `;
    })
    .join("");
}

function renderAccountSelector(containerId) {
  const container = $(containerId);
  const accounts = appState.data?.accounts || [];
  const selected = appState.accountSelections[containerId] || new Set();
  if (!accounts.length) {
    container.className = "accountGrid compact emptyState";
    container.textContent = "Adicione contas na aba de configuracoes.";
    return;
  }
  container.className = "accountGrid compact";
  container.innerHTML = accounts
    .map(
      (account) => `
        <label class="accountChip">
          <input type="checkbox" data-account-group="${containerId}" value="${escapeHtml(account.id)}" ${selected.has(account.id) ? "checked" : ""} />
          <span>@${escapeHtml(account.name)}</span>
        </label>
      `
    )
    .join("");
}

function readCheckedAccountIds(containerId) {
  return Array.from(appState.accountSelections[containerId] || []);
}

function updateAccountSelection(containerId, accountId, checked) {
  const set = appState.accountSelections[containerId] || new Set();
  if (checked) set.add(accountId);
  else set.delete(accountId);
  appState.accountSelections[containerId] = set;
}

function hydrateDefaultForms(settings) {
  if (!settings || appState.bootstrappedForms) return;
  $("clipRatio").value = settings.ratio;
  $("clipCrop").value = settings.crop;
  $("clipPadding").value = settings.padding;
  $("clipMaxClips").value = settings.max_clips;
  $("clipSubtitle").value = String(Boolean(settings.subtitle));
  $("clipWhisperModel").value = settings.whisper_model;
  $("clipSubtitleFont").value = settings.subtitle_font;
  $("clipSubtitleLocation").value = settings.subtitle_location;
  $("clipSubtitleFontsDir").value = settings.subtitle_fontsdir;

  $("linkStartAt").value = defaultDateTimeLocal(settings.start_delay_minutes || 30);
  $("linkScheduleMode").value = settings.schedule_mode;
  $("linkIntervalHours").value = settings.interval_hours;
  $("linkJitterMinutes").value = settings.jitter_minutes;
  $("linkDeleteAfter").value = String(Boolean(settings.delete_after_upload));

  $("projectStartAt").value = defaultDateTimeLocal(settings.start_delay_minutes || 30);
  $("projectScheduleMode").value = settings.schedule_mode;
  $("projectIntervalHours").value = settings.interval_hours;
  $("projectJitterMinutes").value = settings.jitter_minutes;
  $("projectDeleteAfter").value = String(Boolean(settings.delete_after_upload));

  $("settingsRatio").value = settings.ratio;
  $("settingsCrop").value = settings.crop;
  $("settingsPadding").value = settings.padding;
  $("settingsMaxClips").value = settings.max_clips;
  $("settingsSubtitle").value = String(Boolean(settings.subtitle));
  $("settingsWhisperModel").value = settings.whisper_model;
  $("settingsSubtitleFont").value = settings.subtitle_font;
  $("settingsSubtitleLocation").value = settings.subtitle_location;
  $("settingsSubtitleFontsDir").value = settings.subtitle_fontsdir;
  $("settingsScheduleMode").value = settings.schedule_mode;
  $("settingsIntervalHours").value = settings.interval_hours;
  $("settingsJitterMinutes").value = settings.jitter_minutes;
  $("settingsAccountStaggerMinutes").value = settings.account_stagger_minutes;
  $("settingsWindowStart").value = settings.window_start;
  $("settingsWindowEnd").value = settings.window_end;
  $("settingsStartDelayMinutes").value = settings.start_delay_minutes;
  $("settingsDeleteAfterUpload").value = String(Boolean(settings.delete_after_upload));
  $("settingsVisibilityType").value = settings.visibility_type;
  $("settingsAllowComment").value = settings.allow_comment;
  $("settingsAllowDuet").value = settings.allow_duet;
  $("settingsAllowStitch").value = settings.allow_stitch;
  $("settingsProxy").value = settings.proxy || "";

  appState.bootstrappedForms = true;
}

function renderProjects() {
  const root = $("projectsList");
  const projects = appState.data?.projects || [];
  if (!projects.length) {
    root.className = "projectGrid emptyState";
    root.textContent = "Nenhum projeto criado ainda.";
    return;
  }
  root.className = "projectGrid";
  root.innerHTML = projects
    .map((project) => {
      const checked = appState.selectedProjectClips[project.id] || new Set();
      const clips = project.clips || [];
      const thumb = project.thumbnail || THUMB_PLACEHOLDER;
      const clipsHtml = clips.length
        ? clips
            .map(
              (clip) => `
                <div class="clipRow">
                  <input type="checkbox" data-project-id="${escapeHtml(project.id)}" data-clip-id="${encodeURIComponent(clip.id)}" ${checked.has(clip.id) ? "checked" : ""} />
                  <div class="clipInfo">
                    <div class="clipName">${escapeHtml(clip.name)}</div>
                    <div class="clipMeta">${formatBytes(clip.size)}</div>
                  </div>
                  <div class="clipActions">
                    <button class="btn ghost smallBtn" type="button" data-preview-clip="${escapeHtml(clip.stream_url)}" data-title="${escapeHtml(clip.name)}">Play</button>
                    <a class="btn ghost smallBtn" href="${escapeHtml(clip.download_url)}">Download</a>
                    <button class="btn ghost smallBtn" type="button" data-delete-clip="${encodeURIComponent(clip.id)}" data-project-id="${escapeHtml(project.id)}">Apagar</button>
                  </div>
                </div>
              `
            )
            .join("")
        : `<div class="emptyState">Nenhum clip salvo nesse projeto.</div>`;
      return `
        <article class="projectCard">
          <div class="projectTop">
            <img class="projectThumb" src="${escapeHtml(thumb)}" alt="" />
            <div class="projectBody">
              <div class="projectHeadLine">
                <div>
                  <h3 class="projectTitle">${escapeHtml(project.title)}</h3>
                  <div class="projectMeta">${escapeHtml(project.uploader || "Sem canal")} • ${project.duration ? formatSeconds(project.duration) : "duracao n/d"} • ${project.clip_count || 0} clip(s)</div>
                </div>
                <span class="pill ${statusClass(project.status)}">${statusLabel(project.status)}</span>
              </div>

              <div class="rowActions">
                <button class="btn ghost smallBtn" type="button" data-select-all-project="${escapeHtml(project.id)}">Selecionar todos</button>
                <button class="btn smallBtn" type="button" data-schedule-project="${escapeHtml(project.id)}">Agendar selecionados</button>
                <button class="btn ghost smallBtn" type="button" data-delete-project="${escapeHtml(project.id)}">Apagar projeto</button>
              </div>

              <div class="projectClips">${clipsHtml}</div>
            </div>
          </div>
        </article>
      `;
    })
    .join("");
}

function renderClipJobs() {
  const root = $("clipJobsList");
  const jobs = appState.data?.clip_jobs || [];
  const projectMap = new Map((appState.data?.projects || []).map((project) => [project.id, project]));
  if (!jobs.length) {
    root.className = "jobList emptyState";
    root.textContent = "Nenhum job de criacao por enquanto.";
    return;
  }
  root.className = "jobList";
  root.innerHTML = jobs
    .map((job) => {
      const project = projectMap.get(job.project_id) || {};
      const total = Number(job.total || 0);
      const done = Number(job.done || 0);
      const pct = total > 0 ? Math.round((done / total) * 100) : 0;
      const logs = (job.logs || []).slice(-4).map((log) => `<li>${escapeHtml(log)}</li>`).join("");
      return `
        <article class="jobItem">
          <div class="jobTop">
            <div>
              <div class="jobName">${escapeHtml(project.title || job.project_id || "Projeto")}</div>
              <div class="jobMetaLine">${statusLabel(job.status)} • ${escapeHtml(job.status_text || "")} ${job.stage ? `• ${escapeHtml(job.stage)}` : ""}</div>
              <div class="jobMetaLine">Criado em ${formatDateTime(job.created_at)} ${job.finished_at ? `• fim ${formatDateTime(job.finished_at)}` : ""}</div>
            </div>
            <span class="pill ${statusClass(job.status)}">${statusLabel(job.status)}</span>
          </div>
          <div class="bar"><div style="width:${pct}%"></div></div>
          ${job.error ? `<div class="jobMetaLine">${escapeHtml(job.error)}</div>` : ""}
          ${logs ? `<ul class="jobLogs">${logs}</ul>` : ""}
        </article>
      `;
    })
    .join("");
}

function renderUploadJobs() {
  const root = $("uploadJobsList");
  const jobs = appState.data?.upload_jobs || [];
  if (!jobs.length) {
    root.className = "jobList emptyState";
    root.textContent = "Nenhum upload agendado.";
    return;
  }
  root.className = "jobList";
  root.innerHTML = jobs
    .map((job) => {
      const logs = (job.logs || []).slice(-4).map((log) => `<li>${escapeHtml(log)}</li>`).join("");
      const actions = [];
      if (job.status === "error") {
        actions.push(`<button class="btn ghost smallBtn" type="button" data-retry-upload="${escapeHtml(job.id)}">Reenviar</button>`);
      }
      if (["pending", "error", "cancelled"].includes(job.status)) {
        actions.push(`<button class="btn ghost smallBtn" type="button" data-cancel-upload="${escapeHtml(job.id)}">Cancelar</button>`);
      }
      return `
        <article class="jobItem">
          <div class="jobTop">
            <div>
              <div class="jobName">${escapeHtml(job.display_name || job.title || "Upload")}</div>
              <div class="jobMetaLine">@${escapeHtml(job.account_name || "-")} • ${escapeHtml(job.title || "")}</div>
              <div class="jobMetaLine">Horario alvo ${formatDateTime(job.scheduled_for)} • modo ${escapeHtml(job.schedule_mode || "hybrid")}</div>
              ${job.error ? `<div class="jobMetaLine">${escapeHtml(job.error)}</div>` : ""}
            </div>
            <span class="pill ${statusClass(job.status)}">${statusLabel(job.status)}</span>
          </div>
          ${actions.length ? `<div class="rowActions">${actions.join("")}</div>` : ""}
          ${logs ? `<ul class="jobLogs">${logs}</ul>` : ""}
        </article>
      `;
    })
    .join("");
}

function renderAccounts() {
  const root = $("accountsList");
  const accounts = appState.data?.accounts || [];
  if (!accounts.length) {
    root.className = "stack emptyState";
    root.textContent = "Nenhuma conta cadastrada.";
    return;
  }
  root.className = "stack";
  root.innerHTML = accounts
    .map(
      (account) => `
        <article class="accountItem">
          <div class="accountTop">
            <div>
              <div class="accountName">@${escapeHtml(account.name)}</div>
              <div class="jobMetaLine">Criada em ${formatDateTime(account.created_at)} ${account.last_login_at ? `• ultimo login ${formatDateTime(account.last_login_at)}` : ""}</div>
            </div>
            <div class="rowActions">
              <span class="pill ${statusClass(account.status)}">${statusLabel(account.status)}</span>
              <button class="btn ghost smallBtn" type="button" data-delete-account="${escapeHtml(account.id)}">Remover</button>
            </div>
          </div>
        </article>
      `
    )
    .join("");
}

function renderState(statePayload) {
  appState.data = statePayload;
  renderSummary(statePayload.summary || {});
  const latestClipJob = (statePayload.clip_jobs || [])[0];
  $("clipJobInline").textContent = latestClipJob ? statusLabel(latestClipJob.status) : "Pronto";
  hydrateDefaultForms(statePayload.settings || {});
  renderPreview(appState.preview);
  renderSegments();
  renderAccountSelector("linkAccounts");
  renderAccountSelector("projectAccounts");
  renderProjects();
  renderClipJobs();
  renderUploadJobs();
  renderAccounts();
}

function readClipPayload() {
  return {
    url: $("clipUrl").value.trim(),
    mode: $("clipMode").value,
    ratio: $("clipRatio").value,
    crop: $("clipCrop").value,
    padding: Number($("clipPadding").value || 10),
    max_clips: Number($("clipMaxClips").value || 6),
    subtitle: $("clipSubtitle").value === "true",
    whisper_model: $("clipWhisperModel").value,
    subtitle_font: $("clipSubtitleFont").value.trim(),
    subtitle_location: $("clipSubtitleLocation").value,
    subtitle_fontsdir: $("clipSubtitleFontsDir").value.trim(),
    start: $("clipStart").value.trim(),
    end: $("clipEnd").value.trim(),
    segments: appState.segments.filter((segment) => appState.selectedSegments.has(segmentKey(segment))),
  };
}

async function fetchDashboardState(showErrors = false) {
  try {
    const data = await apiRequest("/api/state");
    renderState(data.state);
  } catch (error) {
    if (showErrors) toast(error.message, true);
  }
}

async function previewSource() {
  const url = $("clipUrl").value.trim();
  if (!url) return;
  try {
    const data = await apiRequest("/api/preview", { method: "POST", body: { url } });
    appState.preview = data.preview || null;
    appState.videoId = data.preview?.id || "";
    renderPreview(appState.preview);
  } catch (error) {
    toast(error.message, true);
  }
}

async function scanHeatmap() {
  const url = $("clipUrl").value.trim();
  if (!url) {
    toast("Cole a URL primeiro", true);
    return;
  }
  $("segmentMeta").textContent = "Lendo...";
  try {
    const data = await apiRequest("/api/scan", { method: "POST", body: { url } });
    appState.segments = data.segments || [];
    appState.selectedSegments = new Set();
    appState.videoId = data.video_id || appState.videoId;
    $("segmentMeta").textContent = `${appState.segments.length} segmentos • duracao ~${formatSeconds(data.duration || 0)}`;
    renderSegments();
  } catch (error) {
    $("segmentMeta").textContent = error.message;
    appState.segments = [];
    appState.selectedSegments = new Set();
    renderSegments();
    toast(error.message, true);
  }
}

async function createClipProject() {
  const payload = readClipPayload();
  if (!payload.url) {
    toast("Cole a URL primeiro", true);
    return;
  }
  try {
    $("clipJobInline").textContent = "Criando...";
    await apiRequest("/api/clip", { method: "POST", body: payload });
    $("clipJobInline").textContent = "Projeto enviado";
    toast("Projeto enviado para processamento");
    setActiveTab("status");
    fetchDashboardState();
  } catch (error) {
    $("clipJobInline").textContent = "Erro";
    toast(error.message, true);
  }
}

async function scheduleLinks() {
  const accountIds = readCheckedAccountIds("linkAccounts");
  const urls = $("linksTextarea").value.trim();
  if (!urls) {
    toast("Cole ao menos um link", true);
    return;
  }
  if (!accountIds.length) {
    toast("Selecione pelo menos uma conta", true);
    return;
  }
  try {
    const data = await apiRequest("/api/schedule", {
      method: "POST",
      body: {
        source_kind: "links",
        urls,
        title: $("linkTitle").value.trim(),
        account_ids: accountIds,
        start_at: $("linkStartAt").value || null,
        interval_hours: Number($("linkIntervalHours").value || 2),
        jitter_minutes: Number($("linkJitterMinutes").value || 0),
        schedule_mode: $("linkScheduleMode").value,
        delete_after_upload: $("linkDeleteAfter").value === "true",
      },
    });
    toast(`${data.created} upload(s) adicionados na fila`);
    $("linksTextarea").value = "";
    setActiveTab("status");
    fetchDashboardState();
  } catch (error) {
    toast(error.message, true);
  }
}

async function scheduleProjectClips(projectId) {
  const accountIds = readCheckedAccountIds("projectAccounts");
  if (!accountIds.length) {
    toast("Selecione pelo menos uma conta", true);
    return;
  }
  const selection = Array.from(appState.selectedProjectClips[projectId] || []);
  if (!selection.length) {
    toast("Selecione pelo menos um clip no projeto", true);
    return;
  }
  try {
    const data = await apiRequest("/api/schedule", {
      method: "POST",
      body: {
        source_kind: "clips",
        project_id: projectId,
        clip_ids: selection,
        title: $("projectTitle").value.trim(),
        account_ids: accountIds,
        start_at: $("projectStartAt").value || null,
        interval_hours: Number($("projectIntervalHours").value || 2),
        jitter_minutes: Number($("projectJitterMinutes").value || 0),
        schedule_mode: $("projectScheduleMode").value,
        delete_after_upload: $("projectDeleteAfter").value === "true",
      },
    });
    toast(`${data.created} upload(s) adicionados na fila`);
    appState.selectedProjectClips[projectId] = new Set();
    setActiveTab("status");
    fetchDashboardState();
  } catch (error) {
    toast(error.message, true);
  }
}

async function saveSettings(event) {
  event.preventDefault();
  try {
    await apiRequest("/api/settings", {
      method: "POST",
      body: {
        ratio: $("settingsRatio").value,
        crop: $("settingsCrop").value,
        padding: Number($("settingsPadding").value || 10),
        max_clips: Number($("settingsMaxClips").value || 6),
        subtitle: $("settingsSubtitle").value === "true",
        whisper_model: $("settingsWhisperModel").value,
        subtitle_font: $("settingsSubtitleFont").value.trim(),
        subtitle_location: $("settingsSubtitleLocation").value,
        subtitle_fontsdir: $("settingsSubtitleFontsDir").value.trim(),
        schedule_mode: $("settingsScheduleMode").value,
        interval_hours: Number($("settingsIntervalHours").value || 2),
        jitter_minutes: Number($("settingsJitterMinutes").value || 0),
        account_stagger_minutes: Number($("settingsAccountStaggerMinutes").value || 0),
        window_start: $("settingsWindowStart").value.trim(),
        window_end: $("settingsWindowEnd").value.trim(),
        start_delay_minutes: Number($("settingsStartDelayMinutes").value || 30),
        delete_after_upload: $("settingsDeleteAfterUpload").value === "true",
        visibility_type: Number($("settingsVisibilityType").value || 0),
        allow_comment: Number($("settingsAllowComment").value || 1),
        allow_duet: Number($("settingsAllowDuet").value || 0),
        allow_stitch: Number($("settingsAllowStitch").value || 0),
        subtitle_fontsdir: $("settingsSubtitleFontsDir").value.trim(),
        proxy: $("settingsProxy").value.trim(),
      },
    });
    toast("Configuracoes salvas");
    fetchDashboardState();
  } catch (error) {
    toast(error.message, true);
  }
}

async function loginAccount() {
  const name = $("accountName").value.trim();
  if (!name) {
    toast("Digite um nome para a conta", true);
    return;
  }
  try {
    await apiRequest("/api/accounts/login", { method: "POST", body: { name } });
    $("accountName").value = "";
    toast("Seu navegador normal foi aberto. Conclua o login e aguarde a captura do cookie.");
    fetchDashboardState();
  } catch (error) {
    toast(error.message, true);
  }
}

async function deleteAccount(accountId) {
  if (!window.confirm("Remover essa conta do painel?")) return;
  try {
    await apiRequest(`/api/accounts/${accountId}`, { method: "DELETE" });
    toast("Conta removida");
    fetchDashboardState();
  } catch (error) {
    toast(error.message, true);
  }
}

async function deleteProject(projectId) {
  if (!window.confirm("Apagar esse projeto e cancelar uploads pendentes ligados a ele?")) return;
  try {
    await apiRequest(`/api/projects/${projectId}`, { method: "DELETE" });
    toast("Projeto apagado");
    delete appState.selectedProjectClips[projectId];
    fetchDashboardState();
  } catch (error) {
    toast(error.message, true);
  }
}

async function deleteClip(projectId, clipId) {
  if (!window.confirm("Apagar esse clip do seu PC?")) return;
  try {
    await apiRequest(`/api/projects/${projectId}/clips/${clipId}`, { method: "DELETE" });
    toast("Clip apagado");
    const set = appState.selectedProjectClips[projectId] || new Set();
    set.delete(decodeURIComponent(clipId));
    appState.selectedProjectClips[projectId] = set;
    fetchDashboardState();
  } catch (error) {
    toast(error.message, true);
  }
}

async function retryUpload(jobId) {
  try {
    await apiRequest(`/api/upload-jobs/${jobId}/retry`, { method: "POST" });
    toast("Job recolocado na fila");
    fetchDashboardState();
  } catch (error) {
    toast(error.message, true);
  }
}

async function cancelUpload(jobId) {
  try {
    await apiRequest(`/api/upload-jobs/${jobId}`, { method: "DELETE" });
    toast("Job cancelado");
    fetchDashboardState();
  } catch (error) {
    toast(error.message, true);
  }
}

function toggleModeFields() {
  const isCustom = $("clipMode").value === "custom";
  $("customClipBox").classList.toggle("hidden", !isCustom);
  $("scanBtn").classList.toggle("hidden", isCustom);
}

function bindStaticEvents() {
  document.querySelectorAll(".tabBtn").forEach((btn) => {
    btn.addEventListener("click", () => setActiveTab(btn.dataset.tab));
  });

  $("modalClose").addEventListener("click", closeModal);
  $("modalBackdrop").addEventListener("click", closeModal);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") closeModal();
  });

  $("previewBtn").addEventListener("click", previewSource);
  $("scanBtn").addEventListener("click", scanHeatmap);
  $("createClipBtn").addEventListener("click", createClipProject);
  $("clipMode").addEventListener("change", toggleModeFields);
  $("scheduleLinksBtn").addEventListener("click", scheduleLinks);
  $("settingsForm").addEventListener("submit", saveSettings);
  $("loginAccountBtn").addEventListener("click", loginAccount);
  $("clipUrl").addEventListener("input", debounce(previewSource, 600));

  $("segmentsList").addEventListener("click", (event) => {
    const previewBtn = event.target.closest("[data-segment-preview]");
    if (previewBtn) {
      event.preventDefault();
      const key = previewBtn.dataset.segmentPreview;
      const segment = appState.segments.find((item) => segmentKey(item) === key);
      if (segment && appState.videoId) {
        openYouTubeSegment(`Segmento ${formatSeconds(segment.start)}`, appState.videoId, segment.start, segment.duration);
      }
      return;
    }
    const card = event.target.closest("[data-segment-key]");
    if (!card) return;
    const key = card.dataset.segmentKey;
    if (appState.selectedSegments.has(key)) appState.selectedSegments.delete(key);
    else appState.selectedSegments.add(key);
    renderSegments();
  });

  $("projectsList").addEventListener("change", (event) => {
    const input = event.target.closest("[data-project-id][data-clip-id]");
    if (!input) return;
    const projectId = input.dataset.projectId;
    const clipId = decodeURIComponent(input.dataset.clipId);
    const set = appState.selectedProjectClips[projectId] || new Set();
    if (input.checked) set.add(clipId);
    else set.delete(clipId);
    appState.selectedProjectClips[projectId] = set;
  });

  $("projectsList").addEventListener("click", (event) => {
    const playBtn = event.target.closest("[data-preview-clip]");
    if (playBtn) {
      openClipPreview(playBtn.dataset.title || "Clip", playBtn.dataset.previewClip);
      return;
    }

    const selectAllBtn = event.target.closest("[data-select-all-project]");
    if (selectAllBtn) {
      const projectId = selectAllBtn.dataset.selectAllProject;
      const project = (appState.data?.projects || []).find((item) => item.id === projectId);
      if (!project) return;
      appState.selectedProjectClips[projectId] = new Set((project.clips || []).map((clip) => clip.id));
      renderProjects();
      return;
    }

    const scheduleBtn = event.target.closest("[data-schedule-project]");
    if (scheduleBtn) {
      scheduleProjectClips(scheduleBtn.dataset.scheduleProject);
      return;
    }

    const deleteProjectBtn = event.target.closest("[data-delete-project]");
    if (deleteProjectBtn) {
      deleteProject(deleteProjectBtn.dataset.deleteProject);
      return;
    }

    const deleteClipBtn = event.target.closest("[data-delete-clip]");
    if (deleteClipBtn) {
      deleteClip(deleteClipBtn.dataset.projectId, deleteClipBtn.dataset.deleteClip);
    }
  });

  document.body.addEventListener("change", (event) => {
    const input = event.target.closest("[data-account-group]");
    if (!input) return;
    updateAccountSelection(input.dataset.accountGroup, input.value, input.checked);
  });

  $("accountsList").addEventListener("click", (event) => {
    const deleteBtn = event.target.closest("[data-delete-account]");
    if (deleteBtn) deleteAccount(deleteBtn.dataset.deleteAccount);
  });

  $("uploadJobsList").addEventListener("click", (event) => {
    const retryBtn = event.target.closest("[data-retry-upload]");
    if (retryBtn) return retryUpload(retryBtn.dataset.retryUpload);
    const cancelBtn = event.target.closest("[data-cancel-upload]");
    if (cancelBtn) return cancelUpload(cancelBtn.dataset.cancelUpload);
  });
}

async function boot() {
  bindStaticEvents();
  toggleModeFields();
  await fetchDashboardState(true);
  setInterval(() => fetchDashboardState(false), 5000);
}

boot();
