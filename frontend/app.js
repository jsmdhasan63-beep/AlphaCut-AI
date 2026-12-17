'use strict';

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const MAX_IMAGE_BYTES = 25 * 1024 * 1024;
const MAX_VIDEO_BYTES = 50 * 1024 * 1024;
const VALID_HOSTS = new Set(['resolve', 'premiere', 'ae', 'capcut']);
const state = {
  mode: 'image', quality: { image: 'Fast', video: 'Fast' }, backdrop: { image: 'Alpha', video: 'Alpha' },
  selectedEngine: { image: '', video: '' },
  selectedSubModel: { image: '', video: '', ai: '' },
  aiQuality: 'Fast', theme: 0, image: null, video: null, imageOutput: null, imageBeforeUrl: null,
  imageNaturalSize: null, videoNaturalSize: null, aiNaturalSize: null,
  videoObjectUrl: null, aiOutput: null, aiOutputObjectUrl: null, aiMedia: null, references: [], referenceUrls: [],
  camera: 'Dolly', look: 'kodak_film', tool: 'Generate & Motion', provider: '', track: 'V1',
  bridgeSession: null, bridgeHost: null, bridgeAdapterAvailable: false, imageRatio: 'Original', videoRatio: 'Original', aiRatio: 'Original',
  availableModels: null, isSyncingModels: false, openModelPicker: null,
  internetConnected: typeof navigator !== 'undefined' ? navigator.onLine !== false : true
};
const themes = [
  { name: 'Emerald-Mint', a: '#9bffc4', b: '#55e6a0' },
  { name: 'Violet-Cyan', a: '#b9a2ff', b: '#61d9ff' },
  { name: 'Amber-Rose', a: '#ffd28d', b: '#ff8fae' },
  { name: 'Silver-Slate', a: '#d9e2e8', b: '#8ea7b7' }
];
let toastTimer;
let promoHideTimer;
let promoCycleTimer;
let promoHovered = false;
let promoSlideIndex = 0;
let locatingModelId = null;
let pendingDownloadModelId = null;
let cachedCapabilities = null;
let nvBoltWasPresent = false;
let nvVlWasPresent = false;
let nvInitialized = false;
let nvDownloadWasRunning = false;
let nvDownloadingModels = [];

const DEFAULT_NVIDIA_MANIFEST_MODELS = [
  {
    id: 'nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B',
    label: 'NVIDIA-Nemotron-3.5-Bolt-E4B',
    role: 'Fast · Local Single-GPU (~6.71 GiB)',
    model_role: 'Fast',
    approx_gib: 6.71,
    weights_present: false,
    status_badge: 'Weights not downloaded',
    download_endpoint: '/api/nvidia/download',
    source: 'local',
    default: true,
  },
  {
    id: 'nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1',
    label: 'Llama-3.1-Nemotron-Nano-VL-8B-V1',
    role: 'Better · Multimodal VL (~16.26 GiB)',
    model_role: 'Better',
    approx_gib: 16.26,
    weights_present: false,
    status_badge: 'Weights not downloaded',
    download_endpoint: '/api/nvidia/download',
    source: 'local',
    default: false,
  },
];

function applyPromoSlide() {
  const primary = $('#promoCopyPrimary');
  const secondary = $('#promoCopySecondary');
  if (!primary || !secondary) return;
  const showPrimary = promoSlideIndex % 2 === 0;
  primary.classList.toggle('hidden', !showPrimary);
  secondary.classList.toggle('hidden', showPrimary);
}

function schedulePromoShow() {
  const banner = $('#nlePromoBanner');
  if (!banner) return;
  applyPromoSlide();
  banner.classList.add('is-visible');
  clearTimeout(promoHideTimer);
  promoHideTimer = setTimeout(() => {
    if (!promoHovered) {
      banner.classList.remove('is-visible');
      promoSlideIndex = (promoSlideIndex + 1) % 2;
    }
  }, 4600);
}

function startPromoBannerCycle() {
  const banner = $('#nlePromoBanner');
  if (!banner) return;
  banner.addEventListener('mouseenter', () => {
    promoHovered = true;
    clearTimeout(promoHideTimer);
    banner.classList.add('is-visible');
  });
  banner.addEventListener('mouseleave', () => {
    promoHovered = false;
    promoHideTimer = setTimeout(() => {
      banner.classList.remove('is-visible');
      promoSlideIndex = (promoSlideIndex + 1) % 2;
    }, 2200);
  });
  schedulePromoShow();
  promoCycleTimer = setInterval(schedulePromoShow, 9800);
}

function toast(message, kind = '') {
  const node = $('#toast'); node.textContent = message; node.className = `toast ${kind}`.trim();
  clearTimeout(toastTimer); toastTimer = setTimeout(() => node.classList.add('hidden'), 4200);
}
function setStatus(message) { $('#statusText').textContent = message; }
function setMode(mode) {
  if (!['image', 'video', 'ai'].includes(mode)) return;
  setModelPickerOpen(null, false);
  setMenuOpen(false);
  state.mode = mode;
  $$('.mode-tab').forEach(button => {
    const active = button.dataset.mode === mode;
    button.classList.toggle('active', active); button.setAttribute('aria-selected', String(active));
  });
  ['image', 'video', 'ai'].forEach(name => {
    const panel = $(`#${name}Workspace`); const active = name === mode;
    panel.classList.toggle('hidden', !active); panel.setAttribute('aria-hidden', String(!active));
  });
}
function setTheme(index) {
  state.theme = index; const theme = themes[index];
  document.documentElement.style.setProperty('--accent', theme.a);
  document.documentElement.style.setProperty('--accent-2', theme.b);
  document.documentElement.style.setProperty('--accent-glow', `${theme.a}22`);
  $('#themeName').textContent = theme.name;
}
const stageControls = {
  '#imagePreview': { range: '#imageCompare', sweep: '#imageAutoSweep' },
  '#videoPreview': { range: '#videoCompare', sweep: '#videoAutoSweep' },
  '#aiPreview': { range: '#aiCompare', sweep: '#aiAutoSweep' },
};
const activeSweeps = new Map();
const activeVideoSyncs = new Map();
let dropletSvgSeed = 0;

function cancelAutoSweep(stageSelector) {
  const entry = activeSweeps.get(stageSelector);
  if (entry) {
    cancelAnimationFrame(entry.rafId);
    entry.button?.classList.remove('is-sweeping');
    entry.button?.setAttribute('aria-pressed', 'false');
    activeSweeps.delete(stageSelector);
  }
}

function stopVideoSync(stageSelector) {
  const cleanup = activeVideoSyncs.get(stageSelector);
  if (cleanup) {
    cleanup();
    activeVideoSyncs.delete(stageSelector);
  }
}

const ASPECT_PRESETS = [
  ['1:1', 1],
  ['16:9', 16 / 9],
  ['9:16', 9 / 16],
  ['4:5', 4 / 5],
  ['5:4', 5 / 4],
  ['4:3', 4 / 3],
  ['3:4', 3 / 4]
];

function isValidImageFile(file) {
  if (!file) return false;
  const type = (file.type || '').toLowerCase().split(';')[0].trim();
  const validMimes = new Set(['image/png', 'image/x-png', 'image/jpeg', 'image/jpg', 'image/pjpeg', 'image/webp']);
  return validMimes.has(type) || /\.(png|jpe?g|webp)$/i.test(file.name || '');
}

function detectNearestRatioLabel(width, height) {
  if (!width || !height || width <= 0 || height <= 0) return 'Original';
  const actual = width / height;
  let best = 'Original';
  let bestDiff = 0.035;
  for (const [label, ratio] of ASPECT_PRESETS) {
    const rel = Math.abs(actual - ratio) / ratio;
    if (rel <= bestDiff) {
      bestDiff = rel;
      best = label;
    }
  }
  return best;
}

function setRatio(stage, value, naturalSize = null) {
  if (!stage) return;
  const ratios = { '1:1': 1, '16:9': 16 / 9, '9:16': 9 / 16, '4:5': 4 / 5, '5:4': 5 / 4, '4:3': 4 / 3, '3:4': 3 / 4 };
  const ratioStrings = { '1:1': '1 / 1', '16:9': '16 / 9', '9:16': '9 / 16', '4:5': '4 / 5', '5:4': '5 / 4', '4:3': '4 / 3', '3:4': '3 / 4' };
  let numeric = ratios[value] || null;
  let cssRatio = ratioStrings[value] || '';
  if (!numeric && naturalSize?.width && naturalSize?.height) {
    numeric = naturalSize.width / naturalSize.height;
    cssRatio = `${naturalSize.width} / ${naturalSize.height}`;
  }
  const hasFrame = Boolean(numeric && (naturalSize?.width || ratios[value]));
  stage.classList.toggle('has-media', hasFrame);
  if (!hasFrame) {
    stage.style.aspectRatio = 'auto';
    stage.style.width = '';
    stage.style.height = '';
    stage.style.maxWidth = '';
    return;
  }
  stage.style.aspectRatio = cssRatio;
  if (numeric < 0.96) {
    stage.style.width = `min(100%, calc(min(420px, 52vh) * ${numeric.toFixed(4)}))`;
    stage.style.height = 'auto';
    stage.style.maxWidth = '100%';
  } else if (numeric <= 1.08) {
    stage.style.height = 'auto';
    stage.style.width = 'min(100%, 380px)';
    stage.style.maxWidth = '100%';
  } else {
    stage.style.height = 'auto';
    stage.style.width = '100%';
    stage.style.maxWidth = '100%';
  }
}

function setBackdropPreview(stage, value) {
  if (!stage) return;
  const targets = [stage, stage.querySelector('.compare-after-wrap')].filter(Boolean);
  targets.forEach(node => {
    node.classList.remove('checker');
    if (value === 'Alpha') {
      node.classList.add('checker');
      node.style.backgroundColor = '';
      node.style.backgroundImage = '';
    } else {
      node.style.backgroundImage = 'none';
      node.style.backgroundColor = ({ Green: '#00a94f', White: '#f4f4f4', Black: '#050505' })[value] || '#111';
    }
  });
}

function showPreviewLoader(stageSelector, caption = 'Processing frame…') {
  const stage = $(stageSelector);
  if (!stage) return;
  cancelAutoSweep(stageSelector);
  stage.querySelector('.preview-loader-overlay')?.remove();
  stage.querySelector('.preview-reveal-sweep')?.remove();

  const overlay = document.createElement('div');
  overlay.className = 'preview-loader-overlay';
  overlay.setAttribute('aria-live', 'polite');

  const noise = document.createElement('div');
  noise.className = 'loader-noise-grain';
  noise.setAttribute('aria-hidden', 'true');

  const glow = document.createElement('div');
  glow.className = 'loader-ambient-glow';
  glow.setAttribute('aria-hidden', 'true');

  const core = document.createElement('div');
  core.className = 'water-ripple-core';
  core.setAttribute('aria-hidden', 'true');

  ['ripple-wave-1', 'ripple-wave-2', 'ripple-wave-3', 'ripple-wave-4'].forEach(cls => {
    const wave = document.createElement('span');
    wave.className = `ripple-wave ${cls}`;
    core.append(wave);
  });

  const lens = document.createElement('div');
  lens.className = 'water-drop-lens';
  lens.setAttribute('aria-hidden', 'true');

  dropletSvgSeed += 1;
  const gradId = `dropGrad_${dropletSvgSeed}`;
  const svgNS = 'http://www.w3.org/2000/svg';
  const dropSvg = document.createElementNS(svgNS, 'svg');
  dropSvg.setAttribute('viewBox', '0 0 24 30');
  dropSvg.setAttribute('class', 'water-droplet');
  const defs = document.createElementNS(svgNS, 'defs');
  const grad = document.createElementNS(svgNS, 'linearGradient');
  grad.setAttribute('id', gradId);
  grad.setAttribute('x1', '0%');
  grad.setAttribute('y1', '0%');
  grad.setAttribute('x2', '100%');
  grad.setAttribute('y2', '100%');
  [
    ['0%', '#67e8f9'],
    ['52%', '#12f1a8'],
    ['100%', '#818cf8'],
  ].forEach(([offset, color]) => {
    const stop = document.createElementNS(svgNS, 'stop');
    stop.setAttribute('offset', offset);
    stop.setAttribute('stop-color', color);
    grad.append(stop);
  });
  defs.append(grad);
  const path = document.createElementNS(svgNS, 'path');
  path.setAttribute('d', 'M12 2 C12 2 20 12.2 20 18.2 A8 8 0 0 1 4 18.2 C4 12.2 12 2 12 2 Z');
  path.setAttribute('fill', `url(#${gradId})`);
  dropSvg.append(defs, path);
  lens.append(dropSvg);
  core.append(lens);

  const label = document.createElement('span');
  label.className = 'loader-caption';
  label.setAttribute('spellcheck', 'false');
  label.textContent = caption;

  overlay.append(noise, glow, core, label);
  stage.append(overlay);
}

function triggerRevealSweep(stageSelector) {
  const stage = $(stageSelector);
  if (!stage) return;
  stage.querySelector('.preview-reveal-sweep')?.remove();
  const beam = document.createElement('div');
  beam.className = 'preview-reveal-sweep';
  beam.setAttribute('aria-hidden', 'true');
  stage.append(beam);
  const cleanup = () => beam.remove();
  beam.addEventListener('animationend', cleanup, { once: true });
  setTimeout(cleanup, 650);
}

function hidePreviewLoader(stageSelector, withRevealSweep = false) {
  const stage = $(stageSelector);
  if (!stage) return;
  const overlay = stage.querySelector('.preview-loader-overlay');
  if (overlay) {
    overlay.classList.add('is-leaving');
    setTimeout(() => overlay.remove(), 240);
  }
  if (withRevealSweep) triggerRevealSweep(stageSelector);
}

function setCompare(stageSelector, value) {
  const stage = $(stageSelector);
  if (!stage) return;
  const pct = Math.max(0, Math.min(100, Number(value)));
  const clamped = Number.isFinite(pct) ? pct : 50;
  stage.style.setProperty('--split', `${clamped}%`);
  const after = $(`${stageSelector} .compare-after-wrap`);
  if (after) after.style.clipPath = `inset(0 0 0 ${clamped}%)`;
  const divider = $(`${stageSelector} .compare-divider`);
  if (divider) {
    divider.style.left = `${clamped}%`;
    divider.setAttribute('aria-valuenow', String(Math.round(clamped)));
  }
  const rangeSelector = stageControls[stageSelector]?.range;
  const rangeEl = rangeSelector ? $(rangeSelector) : null;
  if (rangeEl && Math.abs(Number(rangeEl.value) - clamped) > 0.25) {
    rangeEl.value = String(Math.round(clamped));
  }
}

function runAutoSweep(stageSelector) {
  const stage = $(stageSelector);
  const cfg = stageControls[stageSelector];
  if (!stage || !stage.classList.contains('is-comparing')) return;
  cancelAutoSweep(stageSelector);
  const button = cfg?.sweep ? $(cfg.sweep) : null;
  const rangeEl = cfg?.range ? $(cfg.range) : null;
  const startVal = Number(rangeEl?.value ?? 50);
  const duration = 1650;
  const easeInOut = t => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);
  let startTs = null;
  button?.classList.add('is-sweeping');
  button?.setAttribute('aria-pressed', 'true');

  function step(ts) {
    if (startTs === null) startTs = ts;
    const progress = Math.min(1, (ts - startTs) / duration);
    let pct;
    if (progress < 0.34) {
      pct = startVal + (12 - startVal) * easeInOut(progress / 0.34);
    } else if (progress < 0.72) {
      pct = 12 + (88 - 12) * easeInOut((progress - 0.34) / 0.38);
    } else {
      pct = 88 + (50 - 88) * easeInOut((progress - 0.72) / 0.28);
    }
    setCompare(stageSelector, pct);
    if (progress < 1) {
      const rafId = requestAnimationFrame(step);
      activeSweeps.set(stageSelector, { rafId, button });
    } else {
      setCompare(stageSelector, 50);
      button?.classList.remove('is-sweeping');
      button?.setAttribute('aria-pressed', 'false');
      activeSweeps.delete(stageSelector);
    }
  }
  const rafId = requestAnimationFrame(step);
  activeSweeps.set(stageSelector, { rafId, button });
}

function _createDividerElement(sliderValue) {
  const divider = document.createElement('div');
  divider.className = 'compare-divider';
  divider.setAttribute('role', 'separator');
  divider.setAttribute('aria-orientation', 'vertical');
  divider.setAttribute('aria-valuemin', '0');
  divider.setAttribute('aria-valuemax', '100');
  divider.setAttribute('aria-valuenow', String(Math.round(sliderValue)));
  divider.setAttribute('tabindex', '0');
  divider.setAttribute('aria-label', 'Drag left or right to compare before and after');

  const handle = document.createElement('span');
  handle.className = 'compare-handle';
  handle.setAttribute('aria-hidden', 'true');
  const svgNS = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(svgNS, 'svg');
  svg.setAttribute('viewBox', '0 0 16 16');
  const path = document.createElementNS(svgNS, 'path');
  path.setAttribute('d', 'M5 4L2 8l3 4M11 4l3 4-3 4M2 8h12');
  svg.append(path);
  handle.append(svg);
  divider.append(handle);
  return divider;
}

function _attachStageDrag(stageSelector, stage, divider) {
  let dragging = false;
  const updateFromClientX = clientX => {
    const rect = stage.getBoundingClientRect();
    if (!rect.width) return;
    const pct = ((clientX - rect.left) / rect.width) * 100;
    setCompare(stageSelector, pct);
  };
  const onPointerDown = event => {
    if (event.target.closest('.video-play') || event.target.closest('.preview-loader-overlay')) return;
    event.preventDefault();
    cancelAutoSweep(stageSelector);
    dragging = true;
    stage.classList.add('is-dragging');
    document.body.classList.add('is-dragging-compare');
    try { stage.setPointerCapture(event.pointerId); } catch { /* ignore */ }
    updateFromClientX(event.clientX);
  };
  const onPointerMove = event => {
    if (!dragging) return;
    updateFromClientX(event.clientX);
  };
  const onPointerUp = event => {
    if (!dragging) return;
    dragging = false;
    stage.classList.remove('is-dragging');
    document.body.classList.remove('is-dragging-compare');
    try { stage.releasePointerCapture(event.pointerId); } catch { /* ignore */ }
  };
  stage.onpointerdown = onPointerDown;
  stage.onpointermove = onPointerMove;
  stage.onpointerup = onPointerUp;
  stage.onpointercancel = onPointerUp;

  divider.addEventListener('keydown', event => {
    const step = event.shiftKey ? 10 : 2;
    const current = Number(divider.getAttribute('aria-valuenow') || 50);
    if (event.key === 'ArrowLeft') {
      event.preventDefault();
      cancelAutoSweep(stageSelector);
      setCompare(stageSelector, current - step);
    } else if (event.key === 'ArrowRight') {
      event.preventDefault();
      cancelAutoSweep(stageSelector);
      setCompare(stageSelector, current + step);
    }
  });
}

function _attachSyncedVideoPair(stageSelector, beforeVideo, afterVideo, playBtn) {
  let syncRaf = 0;
  const setPlayVisual = playing => {
    playBtn.textContent = playing ? 'Ⅱ' : '▶';
    playBtn.setAttribute('aria-label', playing ? 'Pause' : 'Play');
  };
  const syncLoop = () => {
    if (!beforeVideo.paused && !afterVideo.paused) {
      if (Math.abs(afterVideo.currentTime - beforeVideo.currentTime) > 0.04) {
        afterVideo.currentTime = beforeVideo.currentTime;
      }
      syncRaf = requestAnimationFrame(syncLoop);
    }
  };
  const onSeeking = () => {
    if (Math.abs(afterVideo.currentTime - beforeVideo.currentTime) > 0.04) {
      afterVideo.currentTime = beforeVideo.currentTime;
    }
  };
  const onRateChange = () => {
    afterVideo.playbackRate = beforeVideo.playbackRate;
  };
  const onEnded = () => {
    cancelAnimationFrame(syncRaf);
    afterVideo.pause();
    afterVideo.currentTime = beforeVideo.currentTime;
    setPlayVisual(false);
  };
  const onPause = () => {
    cancelAnimationFrame(syncRaf);
    if (!afterVideo.paused) afterVideo.pause();
    setPlayVisual(false);
  };
  beforeVideo.addEventListener('seeking', onSeeking);
  beforeVideo.addEventListener('seeked', onSeeking);
  beforeVideo.addEventListener('ratechange', onRateChange);
  beforeVideo.addEventListener('ended', onEnded);
  beforeVideo.addEventListener('pause', onPause);

  playBtn.addEventListener('click', async event => {
    event.stopPropagation();
    if (beforeVideo.paused) {
      try {
        afterVideo.currentTime = beforeVideo.currentTime;
        afterVideo.playbackRate = beforeVideo.playbackRate;
        await Promise.all([beforeVideo.play(), afterVideo.play()]);
        setPlayVisual(true);
        syncRaf = requestAnimationFrame(syncLoop);
      } catch {
        beforeVideo.pause();
        afterVideo.pause();
        setPlayVisual(false);
        toast('Video playback could not start.', 'error');
      }
    } else {
      beforeVideo.pause();
      afterVideo.pause();
      setPlayVisual(false);
    }
  });

  activeVideoSyncs.set(stageSelector, () => {
    cancelAnimationFrame(syncRaf);
    beforeVideo.pause();
    afterVideo.pause();
  });
}

function makeCompare(stageSelector, beforeUrl, afterUrl, sliderValue = 50, beforeAlt = 'Original', afterAlt = 'Processed', options = {}) {
  const node = $(stageSelector);
  if (!node) return;
  stopVideoSync(stageSelector);
  cancelAutoSweep(stageSelector);
  node.onpointerdown = null;
  node.onpointermove = null;
  node.onpointerup = null;
  node.onpointercancel = null;
  node.replaceChildren();

  const mediaType = options.mediaType || 'image';
  const hasOutput = options.hasOutput !== false && Boolean(afterUrl) && afterUrl !== beforeUrl;
  const pct = Math.max(0, Math.min(100, Number(sliderValue) || 50));
  const cfg = stageControls[stageSelector];
  const sweepBtn = cfg?.sweep ? $(cfg.sweep) : null;
  const rangeEl = cfg?.range ? $(cfg.range) : null;

  node.classList.toggle('is-comparing', hasOutput);
  if (rangeEl) rangeEl.disabled = !hasOutput && stageSelector === '#videoPreview';
  if (sweepBtn) setEnabled(sweepBtn, hasOutput);

  const wrap = document.createElement('div');
  wrap.className = 'compare-after-wrap';

  const statusSelector = stageSelector === '#videoPreview'
    ? '#videoState'
    : (stageSelector === '#aiPreview' ? '#aiState' : '#previewState');
  const attachMediaError = (el, kind) => {
    el.addEventListener('error', () => {
      hidePreviewLoader(stageSelector, false);
      const statusNode = $(statusSelector);
      const msg = kind === 'video'
        ? 'Video preview could not be decoded by this browser. Try MP4 (H.264) or WEBM.'
        : 'Image preview could not be loaded.';
      if (statusNode) statusNode.textContent = msg;
      toast(msg, 'error');
    }, { once: true });
  };

  if (!hasOutput) {
    if (mediaType === 'video') {
      const video = document.createElement('video');
      video.className = 'video-preview';
      video.src = beforeUrl;
      video.playsInline = true;
      video.preload = 'metadata';
      video.muted = true;
      const play = document.createElement('button');
      play.className = 'video-play';
      play.type = 'button';
      play.setAttribute('aria-label', 'Play');
      play.textContent = '▶';
      play.addEventListener('click', async event => {
        event.stopPropagation();
        if (video.paused) {
          try { await video.play(); play.textContent = 'Ⅱ'; play.setAttribute('aria-label', 'Pause'); }
          catch { toast('Video playback could not start.', 'error'); }
        } else {
          video.pause(); play.textContent = '▶'; play.setAttribute('aria-label', 'Play');
        }
      });
      video.addEventListener('ended', () => { play.textContent = '▶'; play.setAttribute('aria-label', 'Play'); });
      video.addEventListener('pause', () => { play.textContent = '▶'; play.setAttribute('aria-label', 'Play'); });
      attachMediaError(video, 'video');
      node.append(video, play);
    } else {
      const img = document.createElement('img');
      img.className = 'compare-before';
      img.src = beforeUrl;
      img.alt = beforeAlt;
      attachMediaError(img, 'image');
      node.append(img);
    }
    return;
  }

  let beforeEl;
  let afterEl;
  const afterIsVideo = mediaType === 'video' || /\.(mp4|mov|webm)(\?|$)/i.test(afterUrl);
  const beforeIsVideo = options.beforeIsVideo === true || (!options.beforeIsImage && (mediaType === 'video' || /\.(mp4|mov|webm)(\?|$)/i.test(beforeUrl)));
  if (beforeIsVideo) {
    beforeEl = document.createElement('video');
    beforeEl.className = 'compare-before';
    beforeEl.src = beforeUrl;
    beforeEl.playsInline = true;
    beforeEl.preload = 'metadata';
    beforeEl.muted = true;
    attachMediaError(beforeEl, 'video');
  } else {
    beforeEl = document.createElement('img');
    beforeEl.className = 'compare-before';
    beforeEl.src = beforeUrl;
    beforeEl.alt = beforeAlt;
    attachMediaError(beforeEl, 'image');
  }
  if (afterIsVideo) {
    afterEl = document.createElement('video');
    afterEl.className = 'compare-after';
    afterEl.src = afterUrl;
    afterEl.playsInline = true;
    afterEl.preload = 'metadata';
    afterEl.muted = true;
    attachMediaError(afterEl, 'video');
  } else {
    afterEl = document.createElement('img');
    afterEl.className = 'compare-after';
    afterEl.src = afterUrl;
    afterEl.alt = afterAlt;
    attachMediaError(afterEl, 'image');
  }

  wrap.append(afterEl);

  const badgeBefore = document.createElement('span');
  badgeBefore.className = 'compare-badge compare-badge-before';
  badgeBefore.setAttribute('spellcheck', 'false');
  badgeBefore.textContent = 'BEFORE';

  const badgeAfter = document.createElement('span');
  badgeAfter.className = 'compare-badge compare-badge-after';
  badgeAfter.setAttribute('spellcheck', 'false');
  badgeAfter.textContent = 'AFTER';

  const divider = _createDividerElement(pct);
  node.append(beforeEl, wrap, badgeBefore, badgeAfter, divider);

  if (beforeIsVideo && afterIsVideo) {
    const playBtn = document.createElement('button');
    playBtn.className = 'video-play';
    playBtn.type = 'button';
    playBtn.setAttribute('aria-label', 'Play');
    playBtn.textContent = '▶';
    node.append(playBtn);
    _attachSyncedVideoPair(stageSelector, beforeEl, afterEl, playBtn);
  } else if (afterIsVideo || beforeIsVideo) {
    const targetVid = afterIsVideo ? afterEl : beforeEl;
    const playBtn = document.createElement('button');
    playBtn.className = 'video-play';
    playBtn.type = 'button';
    playBtn.setAttribute('aria-label', 'Play');
    playBtn.textContent = '▶';
    playBtn.addEventListener('click', async event => {
      event.stopPropagation();
      if (targetVid.paused) {
        try { await targetVid.play(); playBtn.textContent = 'Ⅱ'; playBtn.setAttribute('aria-label', 'Pause'); }
        catch { toast('Video playback could not start.', 'error'); }
      } else {
        targetVid.pause(); playBtn.textContent = '▶'; playBtn.setAttribute('aria-label', 'Play');
      }
    });
    targetVid.addEventListener('ended', () => { playBtn.textContent = '▶'; playBtn.setAttribute('aria-label', 'Play'); });
    targetVid.addEventListener('pause', () => { playBtn.textContent = '▶'; playBtn.setAttribute('aria-label', 'Play'); });
    node.append(playBtn);
  }

  _attachStageDrag(stageSelector, node, divider);
  setCompare(stageSelector, pct);
  if (options.backdrop) setBackdropPreview(node, options.backdrop);
}
function setActiveInGroup(group, selector, attribute, value) {
  $$(selector, group).forEach(button => {
    const active = button.dataset[attribute] === value;
    button.classList.toggle('active', active); button.setAttribute('aria-pressed', String(active));
  });
}
function getAvailableSectionSpec(section) {
  const quality = section === 'ai' ? state.aiQuality : state.quality[section];
  const rawSpec = state.availableModels?.sections?.[section]?.[quality];
  if (!rawSpec || !Array.isArray(rawSpec.providers)) {
    return { default: null, empty: true, providers: [] };
  }
  let providers = state.internetConnected === false
    ? rawSpec.providers.filter(p => p.source === 'local')
    : rawSpec.providers;
  if (section !== 'ai' || quality !== 'Better') {
    providers = providers.filter(p => p.id !== 'OpenRouter' && p.mode_tier !== 'Better' && p.ai_mode_only !== true);
  }
  const def = providers.some(p => p.id === rawSpec.default)
    ? rawSpec.default
    : (providers[0]?.id || null);
  return {
    default: def,
    empty: providers.length === 0,
    providers,
  };
}

function setModelPickerOpen(section, open) {
  ['image', 'video', 'ai'].forEach(sec => {
    const trigger = $(`#${sec}ModelTrigger`);
    const popover = $(`#${sec}ModelPopover`);
    if (!trigger || !popover) return;
    const isTarget = sec === section && open;
    popover.classList.toggle('hidden', !isTarget);
    trigger.setAttribute('aria-expanded', String(isTarget));
    if (isTarget) {
      popover.style.left = '';
      popover.style.right = '';
      requestAnimationFrame(() => {
        if (popover.classList.contains('hidden')) return;
        const rect = popover.getBoundingClientRect();
        if (rect.right > window.innerWidth - 12) {
          popover.style.left = 'auto';
          popover.style.right = '0';
        }
        const afterRight = popover.getBoundingClientRect();
        if (afterRight.left < 12) {
          popover.style.left = '0';
          popover.style.right = 'auto';
        }
      });
    }
  });
  state.openModelPicker = open ? section : null;
  if (open) setMenuOpen(false);
}

function createDownloadIconSvg() {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  const p = document.createElementNS(ns, 'path');
  p.setAttribute('d', 'M12 3v12m0 0-4-4m4 4 4-4M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2');
  svg.append(p);
  return svg;
}

function buildSubModelCard(sub, section, chosenSubId, { allowSelect = true } = {}) {
  const hasWeightsFlag = typeof sub.weights_present === 'boolean';
  const isInstalled = !hasWeightsFlag || sub.weights_present;
  const isDownloadingNow = nvDownloadWasRunning && nvDownloadingModels.includes(sub.id);
  const isSubSel = Boolean(allowSelect && sub.id === chosenSubId && isInstalled);

  const row = document.createElement('div');
  row.className = `model-sub-item${isSubSel ? ' active' : ''}${isInstalled ? '' : ' is-uninstalled'}`;
  row.setAttribute('spellcheck', 'false');

  const selectBtn = document.createElement('button');
  selectBtn.type = 'button';
  selectBtn.className = 'model-sub-select';
  selectBtn.setAttribute('spellcheck', 'false');
  selectBtn.setAttribute('aria-pressed', String(isSubSel));

  const meta = document.createElement('div');
  meta.className = 'model-sub-meta';
  const strong = document.createElement('strong');
  strong.textContent = sub.label;
  meta.append(strong);

  if (hasWeightsFlag || sub.model_role || sub.approx_gib != null || sub.status_badge) {
    const badges = document.createElement('div');
    badges.className = 'model-sub-badges';
    if (sub.model_role) {
      const rBadge = document.createElement('span');
      rBadge.className = 'model-meta-badge is-role';
      rBadge.textContent = sub.model_role;
      badges.append(rBadge);
    }
    if (sub.approx_gib != null) {
      const gBadge = document.createElement('span');
      gBadge.className = 'model-meta-badge';
      gBadge.textContent = `~${Number(sub.approx_gib).toFixed(2)} GiB`;
      badges.append(gBadge);
    }
    const statusText = isInstalled
      ? (sub.status_badge || 'Installed locally')
      : (isDownloadingNow ? 'Downloading…' : (sub.status_badge || 'Weights not downloaded'));
    const sBadge = document.createElement('span');
    sBadge.className = `model-meta-badge ${isInstalled ? 'is-installed' : (isDownloadingNow ? 'is-downloading' : 'is-missing')}`;
    sBadge.textContent = statusText;
    badges.append(sBadge);
    meta.append(badges);
  } else if (sub.mode_tier) {
    const badges = document.createElement('div');
    badges.className = 'model-sub-badges';
    const mBadge = document.createElement('span');
    mBadge.className = 'model-meta-badge is-role';
    mBadge.textContent = `${sub.mode_tier} Only`;
    badges.append(mBadge);
    const small = document.createElement('small');
    small.textContent = sub.role || (sub.source === 'live' ? 'Live verified' : 'Ready');
    meta.append(badges, small);
  } else {
    const small = document.createElement('small');
    small.textContent = sub.role || (sub.source === 'live' ? 'Live verified' : 'Ready');
    meta.append(small);
  }

  selectBtn.append(meta);
  selectBtn.addEventListener('click', event => {
    event.stopPropagation();
    if (!isInstalled && sub.download_endpoint) {
      setModelPickerOpen(section, false);
      openConfirmDownloadModal(sub.id);
      return;
    }
    if (!allowSelect) return;
    state.selectedSubModel[section] = sub.id;
    renderModelPicker(section);
    if (section === 'ai') updateSmartSwitchHint();
    setModelPickerOpen(section, false);
  });
  row.append(selectBtn);

  if (!isInstalled && sub.download_endpoint) {
    const dlBtn = document.createElement('button');
    dlBtn.type = 'button';
    dlBtn.className = 'model-sub-dl-btn';
    dlBtn.setAttribute('spellcheck', 'false');
    dlBtn.setAttribute('data-picker-nv-download', sub.id);
    dlBtn.disabled = isDownloadingNow;
    dlBtn.append(createDownloadIconSvg());
    const dlText = document.createElement('span');
    dlText.textContent = isDownloadingNow ? 'Downloading…' : 'Download';
    dlBtn.append(dlText);
    dlBtn.addEventListener('click', event => {
      event.stopPropagation();
      setModelPickerOpen(section, false);
      openConfirmDownloadModal(sub.id);
    });
    row.append(dlBtn);
  } else {
    const sDot = document.createElement('span');
    sDot.className = `model-status-dot ${isSubSel ? 'is-ready' : 'is-empty'}`;
    sDot.setAttribute('aria-hidden', 'true');
    row.append(sDot);
  }
  return row;
}

function renderModelPicker(section) {
  const dot = $(`#${section}ModelDot`);
  const label = $(`#${section}ModelLabel`);
  const popover = $(`#${section}ModelPopover`);
  if (!dot || !label || !popover) return;

  const spec = getAvailableSectionSpec(section);
  const providers = spec.providers || [];
  let chosenProviderId = section === 'ai' ? state.provider : state.selectedEngine[section];
  if (!providers.some(p => p.id === chosenProviderId)) {
    chosenProviderId = spec.default || providers[0]?.id || '';
  }
  if (section === 'ai') state.provider = chosenProviderId;
  else state.selectedEngine[section] = chosenProviderId;

  const activeProvider = providers.find(p => p.id === chosenProviderId) || null;
  const subModels = activeProvider?.sub_models || [];
  let chosenSubId = state.selectedSubModel[section];
  if (!subModels.some(m => m.id === chosenSubId)) {
    const defSub = subModels.find(m => m.default) || subModels[0] || null;
    chosenSubId = defSub?.id || '';
    state.selectedSubModel[section] = chosenSubId;
  }
  const activeSub = subModels.find(m => m.id === chosenSubId) || null;
  const activeMissingWeights = activeSub?.weights_present === false || activeProvider?.weights_present === false;

  if (!activeProvider) {
    dot.className = 'model-status-dot is-empty';
    label.textContent = 'No models ready';
  } else if (activeMissingWeights) {
    dot.className = 'model-status-dot is-missing';
    label.textContent = activeSub
      ? `${activeProvider.label} · ${activeSub.label} (Weights not downloaded)`
      : `${activeProvider.label} · Weights not downloaded`;
  } else {
    dot.className = 'model-status-dot is-ready';
    label.textContent = activeSub ? `${activeProvider.label} · ${activeSub.label}` : activeProvider.label;
  }

  popover.replaceChildren();
  const head = document.createElement('div');
  head.className = 'model-popover-head';
  const titleWrap = document.createElement('div');
  titleWrap.className = 'model-popover-title-wrap';
  const title = document.createElement('span');
  title.className = 'control-label';
  title.setAttribute('spellcheck', 'false');
  title.textContent = 'AVAILABLE MODELS';
  const readyProvidersCount = providers.filter(p => p.weights_present !== false).length;
  const readyPill = document.createElement('span');
  readyPill.className = `model-ready-pill${readyProvidersCount ? '' : ' is-zero'}`;
  readyPill.setAttribute('spellcheck', 'false');
  readyPill.textContent = `${readyProvidersCount} READY`;
  titleWrap.append(title, readyPill);

  const syncBtn = document.createElement('button');
  syncBtn.type = 'button';
  syncBtn.className = `model-sync-btn${state.isSyncingModels ? ' is-syncing' : ''}`;
  syncBtn.title = 'Sync live provider keys and local weights';
  syncBtn.setAttribute('aria-label', 'Sync Models');
  syncBtn.setAttribute('spellcheck', 'false');
  syncBtn.disabled = state.isSyncingModels;
  const glyph = document.createElement('span');
  glyph.className = 'sync-glyph';
  glyph.setAttribute('aria-hidden', 'true');
  glyph.textContent = '↻';
  const syncText = document.createElement('span');
  syncText.textContent = state.isSyncingModels ? 'Syncing' : 'Sync Models';
  syncBtn.append(glyph, syncText);
  syncBtn.addEventListener('click', event => {
    event.stopPropagation();
    syncAvailableModels({ forceLive: true, silent: false });
  });
  head.append(titleWrap, syncBtn);
  popover.append(head);

  if (!providers.length) {
    const emptyBox = document.createElement('div');
    emptyBox.className = 'model-empty-box';
    emptyBox.setAttribute('spellcheck', 'false');
    emptyBox.textContent = state.availableModels?.empty_message || 'Add an API key or install a local model to unlock models';
    popover.append(emptyBox);

    const localSubs = state.availableModels?.nvidia_offline?.sub_models || DEFAULT_NVIDIA_MANIFEST_MODELS;
    if (localSubs.length) {
      const nvSection = document.createElement('div');
      nvSection.className = 'model-popover-section';
      const nvLabel = document.createElement('span');
      nvLabel.className = 'control-label';
      nvLabel.setAttribute('spellcheck', 'false');
      nvLabel.textContent = 'NVIDIA OFFLINE (LOCAL WEIGHTS)';
      const nvList = document.createElement('div');
      nvList.className = 'model-sub-list';
      localSubs.forEach(sub => nvList.append(buildSubModelCard(sub, section, '', { allowSelect: section !== 'ai' })));
      nvSection.append(nvLabel, nvList);
      popover.append(nvSection);
    }
    return;
  }

  const provSection = document.createElement('div');
  provSection.className = 'model-popover-section';
  const provLabel = document.createElement('span');
  provLabel.className = 'control-label';
  provLabel.setAttribute('spellcheck', 'false');
  provLabel.textContent = 'AVAILABLE PROVIDERS';
  const provGrid = document.createElement('div');
  provGrid.className = 'model-provider-grid';
  providers.forEach(p => {
    const pill = document.createElement('button');
    pill.type = 'button';
    const isSel = p.id === activeProvider.id;
    pill.className = `model-provider-pill${isSel ? ' active' : ''}`;
    pill.setAttribute('spellcheck', 'false');
    pill.setAttribute('aria-pressed', String(isSel));
    const pDot = document.createElement('span');
    pDot.className = `model-status-dot ${p.weights_present === false ? 'is-missing' : 'is-ready'}`;
    pDot.setAttribute('aria-hidden', 'true');
    pill.append(pDot, document.createTextNode(p.label));
    if (p.default) {
      const tag = document.createElement('span');
      tag.className = 'pill-tag';
      tag.textContent = 'Default';
      pill.append(tag);
    } else if (p.weights_present === false) {
      const tag = document.createElement('span');
      tag.className = 'pill-tag';
      tag.textContent = '0 / 2';
      pill.append(tag);
    }
    pill.addEventListener('click', event => {
      event.stopPropagation();
      if (section === 'ai') state.provider = p.id;
      else state.selectedEngine[section] = p.id;
      state.selectedSubModel[section] = '';
      renderModelPicker(section);
      if (section === 'ai') updateSmartSwitchHint();
    });
    provGrid.append(pill);
  });
  provSection.append(provLabel, provGrid);
  popover.append(provSection);

  if (subModels.length) {
    const subSection = document.createElement('div');
    subSection.className = 'model-popover-section';
    const subLabel = document.createElement('span');
    subLabel.className = 'control-label';
    subLabel.setAttribute('spellcheck', 'false');
    subLabel.textContent = `${activeProvider.label.toUpperCase()} SUB-MODELS`;
    const subList = document.createElement('div');
    subList.className = 'model-sub-list';
    subModels.forEach(sub => subList.append(buildSubModelCard(sub, section, chosenSubId, { allowSelect: true })));
    subSection.append(subLabel, subList);
    popover.append(subSection);
  }
}

async function syncAvailableModels({ forceLive = false, silent = true } = {}) {
  state.isSyncingModels = true;
  if (state.openModelPicker) renderModelPicker(state.openModelPicker);
  try {
    const url = forceLive ? '/api/models/sync' : '/api/models/available';
    const resp = await fetchWithTimeout(url, { method: forceLive ? 'POST' : 'GET' }, forceLive ? 15000 : 10000);
    const data = await readResponse(resp, 'Model sync failed');
    state.availableModels = data;
    if (typeof data.internet_connected === 'boolean') {
      state.internetConnected = data.internet_connected;
    }
    renderModelPicker('image');
    renderModelPicker('video');
    renderModelPicker('ai');
    updateSmartSwitchHint();
    if (!silent) {
      toast(
        data.available_count
          ? `Synced ${data.available_count} available model provider(s).`
          : 'No API keys or local weights found yet.',
        data.available_count ? 'success' : ''
      );
    }
    return data;
  } catch (err) {
    if (!silent) toast(err.message, 'error');
    return null;
  } finally {
    state.isSyncingModels = false;
    if (state.openModelPicker) renderModelPicker(state.openModelPicker);
  }
}

function setQuality(mode, value) {
  state.quality[mode] = value;
  setActiveInGroup($(`#${mode}Workspace`), '.segment[data-quality]', 'quality', value);
  state.selectedEngine[mode] = '';
  state.selectedSubModel[mode] = '';
  renderModelPicker(mode);
}
function setBackdrop(mode, value) {
  state.backdrop[mode] = value;
  setActiveInGroup($(`#${mode}Workspace`), '.backdrop-choice', 'backdrop', value);
  setBackdropPreview(mode === 'image' ? $('#imagePreview') : $('#videoPreview'), value);
}
function setEnabled(element, enabled) {
  element.disabled = !enabled;
  element.classList.toggle('disabled', !enabled);
  element.setAttribute('aria-disabled', String(!enabled));
}
function releaseUrl(url) { if (url && url.startsWith('blob:')) URL.revokeObjectURL(url); }
async function fetchWithTimeout(url, options = {}, timeoutMs = 45000) {
  if (typeof AbortController === 'undefined') return fetch(url, options);
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(url, { ...options, signal: controller.signal });
  } catch (err) {
    if (err?.name === 'AbortError') {
      throw new Error('Request timed out — backend or provider took too long to respond.');
    }
    throw err;
  } finally {
    clearTimeout(timer);
  }
}
async function readResponse(response, fallback) {
  const raw = await response.text();
  let data = {};
  if (raw) {
    try { data = JSON.parse(raw); } catch { /* plain text or HTML gateway error */ }
  }
  if (!response.ok) {
    const plain = raw && !raw.trim().startsWith('<') ? raw.trim().slice(0, 220) : '';
    throw new Error(data.detail || data.message || plain || `${fallback} (HTTP ${response.status})`);
  }
  return data;
}
function formatBytes(bytes) { return `${(bytes / 1048576).toFixed(2)} MB`; }

// Main workspace, theme, quality, backdrop and ratio state.
$$('.mode-tab').forEach(button => button.addEventListener('click', () => setMode(button.dataset.mode)));
$$('.segment[data-quality]').forEach(button => button.addEventListener('click', () =>
  setQuality(button.closest('#videoWorkspace') ? 'video' : 'image', button.dataset.quality)));
$$('.backdrop-choice').forEach(button => button.addEventListener('click', () =>
  setBackdrop(button.closest('#videoWorkspace') ? 'video' : 'image', button.dataset.backdrop)));
function updateSmartSwitchHint() {
  const mode = state.aiQuality;
  const spec = getAvailableSectionSpec('ai');
  if (!spec.providers.length) {
    $('#aiState').textContent = 'Add an API key or install a local model to unlock AI generation';
    return;
  }
  const active = state.provider || spec.default;
  $('#aiState').textContent = active === 'Auto'
    ? `Smart switch · ${mode} active (${spec.providers.length - 1} available)`
    : `${mode} Mode · ${active} (${state.selectedSubModel.ai || 'ready'})`;
}

function setAIQuality(value) {
  if (!['Fast', 'Better'].includes(value)) return;
  state.aiQuality = value;
  state.provider = '';
  state.selectedSubModel.ai = '';
  const seg = $('[data-ai-quality]')?.closest('.segmented');
  if (seg) setActiveInGroup(seg, '[data-ai-quality]', 'aiQuality', state.aiQuality);
  renderModelPicker('ai');
  updateSmartSwitchHint();
}

function autoActivateNvidiaInUI(modelId, silent = false) {
  if (!modelId) return;
  const targetQuality = modelId.includes('Bolt') ? 'Fast' : 'Better';
  setQuality('image', targetQuality);
  setQuality('video', targetQuality);
  state.selectedEngine.image = 'NVIDIA Offline';
  state.selectedEngine.video = 'NVIDIA Offline';
  state.selectedSubModel.image = modelId;
  state.selectedSubModel.video = modelId;
  renderModelPicker('image');
  renderModelPicker('video');
  const shortName = modelId.split('/').pop();
  setStatus(`Local engine ready · ${shortName} (${targetQuality}) active`);
  if (!silent) toast(`Auto-activated offline NVIDIA model: ${shortName} (${targetQuality} Mode).`, 'success');
}

$$('[data-ai-quality]').forEach(button => button.addEventListener('click', () => {
  setAIQuality(button.dataset.aiQuality);
}));
['image', 'video', 'ai'].forEach(section => {
  $(`#${section}ModelTrigger`)?.addEventListener('click', event => {
    event.stopPropagation();
    const currentlyOpen = state.openModelPicker === section;
    setModelPickerOpen(section, !currentlyOpen);
  });
});
$('#themeBtn').addEventListener('click', () => {
  setTheme((state.theme + 1) % themes.length); toast(`${themes[state.theme].name} theme active`, 'success');
});
$('#imageCompare').addEventListener('input', event => {
  cancelAutoSweep('#imagePreview');
  setCompare('#imagePreview', event.target.value);
});
$('#videoCompare')?.addEventListener('input', event => {
  cancelAutoSweep('#videoPreview');
  setCompare('#videoPreview', event.target.value);
});
$('#aiCompare').addEventListener('input', event => {
  cancelAutoSweep('#aiPreview');
  setCompare('#aiPreview', event.target.value);
});
$('#imageAutoSweep')?.addEventListener('click', () => runAutoSweep('#imagePreview'));
$('#videoAutoSweep')?.addEventListener('click', () => runAutoSweep('#videoPreview'));
$('#aiAutoSweep')?.addEventListener('click', () => runAutoSweep('#aiPreview'));
$('#aspect').addEventListener('change', event => { state.imageRatio = event.target.value; setRatio($('#imagePreview'), state.imageRatio, state.imageNaturalSize); });
$('#videoAspect').addEventListener('change', event => { state.videoRatio = event.target.value; setRatio($('#videoPreview'), state.videoRatio, state.videoNaturalSize); });
$('#aiAspect')?.addEventListener('change', event => { state.aiRatio = event.target.value; setRatio($('#aiPreview'), state.aiRatio, state.aiNaturalSize); });
$('#track').addEventListener('change', event => { state.track = event.target.value; });

// Image upload, preview and drag/drop.
function setImageFile(file) {
  if (!file) return;
  if (!isValidImageFile(file)) {
    $('#imageFile').value = ''; toast('Choose a PNG, JPG, JPEG or WEBP image.', 'error'); return;
  }
  if (file.size > MAX_IMAGE_BYTES) {
    $('#imageFile').value = ''; toast('Image must be 25 MB or smaller.', 'error'); return;
  }
  releaseUrl(state.imageBeforeUrl); state.image = file; state.imageOutput = null; state.imageNaturalSize = null;
  state.imageRatio = 'Original';
  $('#aspect').value = 'Original';
  setRatio($('#imagePreview'), 'Original', null);
  const objUrl = URL.createObjectURL(file);
  state.imageBeforeUrl = objUrl;
  setEnabled($('#removeImage'), true); setEnabled($('#upscaleImage'), true); setEnabled($('#downloadImage'), false); $('#downloadImage').href = '#';
  $('#imageName').textContent = `${file.name} · ${formatBytes(file.size)}`;
  $('#previewState').textContent = 'Original loaded · detecting aspect ratio…';
  makeCompare('#imagePreview', objUrl, null, $('#imageCompare').value, 'Original image', 'Unprocessed preview', { mediaType: 'image', hasOutput: false });
  setBackdropPreview($('#imagePreview'), state.backdrop.image);

  const probe = new Image();
  probe.onload = () => {
    if (state.imageBeforeUrl !== objUrl) return;
    if (probe.naturalWidth > 0 && probe.naturalHeight > 0) {
      state.imageNaturalSize = { width: probe.naturalWidth, height: probe.naturalHeight };
      const detected = detectNearestRatioLabel(probe.naturalWidth, probe.naturalHeight);
      state.imageRatio = detected;
      $('#aspect').value = detected;
      setRatio($('#imagePreview'), state.imageRatio, state.imageNaturalSize);
      $('#previewState').textContent = `Original ${probe.naturalWidth}×${probe.naturalHeight} (${detected}) · ready to process`;
    }
  };
  probe.onerror = () => {
    if (state.imageBeforeUrl !== objUrl) return;
    $('#previewState').textContent = 'Browser could not decode this preview directly — Remove Background will convert it server-side.';
    toast('Browser preview could not decode the file directly; server upload still works.', '');
  };
  probe.src = objUrl;
}
$('#imageFile').addEventListener('change', event => setImageFile(event.target.files?.[0]));

// Video preview only exposes one icon-only Play/Pause control. >=50 MiB is rejected.
function setVideoFile(file) {
  if (!file) return;
  const allowed = ['video/mp4', 'video/quicktime', 'video/webm'];
  if (!allowed.includes(file.type) && !/\.(mp4|mov|webm)$/i.test(file.name)) {
    state.video = null; state.videoNaturalSize = null; $('#videoFile').value = ''; setEnabled($('#stageVideo'), false);
    $('#videoName').textContent = 'No file selected'; toast('Choose an MP4, MOV or WEBM video.', 'error'); return;
  }
  if (file.size >= MAX_VIDEO_BYTES) {
    state.video = null; state.videoNaturalSize = null; $('#videoFile').value = ''; setEnabled($('#stageVideo'), false); setEnabled($('#downloadVideo'), false);
    releaseUrl(state.videoObjectUrl); state.videoObjectUrl = null;
    setRatio($('#videoPreview'), 'Original', null);
    $('#videoName').textContent = `${file.name} · ${formatBytes(file.size)} · Rejected`;
    $('#videoState').textContent = 'Rejected · file must be under 50 MB';
    $('#videoPreview').replaceChildren();
    const notice = document.createElement('div'); notice.className = 'compare-empty';
    const strong = document.createElement('strong'); strong.textContent = 'Video rejected';
    const detail = document.createElement('span'); detail.textContent = 'Files must be strictly smaller than 50 MB';
    notice.append(strong, detail); $('#videoPreview').append(notice);
    toast('Video must be smaller than 50 MB. Files at exactly 50 MB are rejected.', 'error'); return;
  }
  state.video = file; state.videoNaturalSize = null; setEnabled($('#stageVideo'), true); setEnabled($('#downloadVideo'), false);
  state.videoRatio = 'Original';
  $('#videoAspect').value = 'Original';
  setRatio($('#videoPreview'), 'Original', null);
  $('#videoName').textContent = `${file.name} · ${formatBytes(file.size)}`;
  $('#videoState').textContent = 'Video loaded · detecting aspect ratio…';
  releaseUrl(state.videoObjectUrl);
  const vidUrl = URL.createObjectURL(file);
  state.videoObjectUrl = vidUrl;
  makeCompare('#videoPreview', vidUrl, null, $('#videoCompare')?.value ?? 50, 'Original video', 'Processed video', { mediaType: 'video', hasOutput: false, backdrop: state.backdrop.video });
  setBackdropPreview($('#videoPreview'), state.backdrop.video);
  const videoEl = $('#videoPreview video');
  if (videoEl) {
    const onMeta = () => {
      if (state.videoObjectUrl !== vidUrl) return;
      if (videoEl.videoWidth > 0 && videoEl.videoHeight > 0) {
        state.videoNaturalSize = { width: videoEl.videoWidth, height: videoEl.videoHeight };
        const detected = detectNearestRatioLabel(videoEl.videoWidth, videoEl.videoHeight);
        state.videoRatio = detected;
        $('#videoAspect').value = detected;
        setRatio($('#videoPreview'), state.videoRatio, state.videoNaturalSize);
        $('#videoState').textContent = `Video ${videoEl.videoWidth}×${videoEl.videoHeight} (${detected}) · ready to validate`;
      }
    };
    videoEl.addEventListener('error', () => {
      if (state.videoObjectUrl !== vidUrl) return;
      $('#videoState').textContent = 'Video preview codec unsupported in browser — Remove Background can still validate < 50 MB clips.';
    }, { once: true });
    if (videoEl.readyState >= 1) onMeta();
    else videoEl.addEventListener('loadedmetadata', onMeta, { once: true });
  }
}
$('#videoFile').addEventListener('change', event => setVideoFile(event.target.files?.[0]));
for (const id of ['imageDrop', 'videoDrop']) {
  const element = $(`#${id}`);
  ['dragenter', 'dragover'].forEach(type => element.addEventListener(type, event => { event.preventDefault(); element.classList.add('drag'); }));
  ['dragleave', 'drop'].forEach(type => element.addEventListener(type, event => { event.preventDefault(); element.classList.remove('drag'); }));
  element.addEventListener('drop', event => {
    const file = event.dataTransfer?.files?.[0]; if (id === 'imageDrop') setImageFile(file); else setVideoFile(file);
  });
  element.addEventListener('keydown', event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); $(id === 'imageDrop' ? '#imageFile' : '#videoFile').click(); } });
}

// Local ONNX cutout & on-GPU enhancement. No API key is required for this route.
$('#removeImage').addEventListener('click', async () => {
  if (!state.image) return toast('Choose an image first.', 'error');
  const button = $('#removeImage'); const upscaleBtn = $('#upscaleImage');
  button.disabled = true; if (upscaleBtn) upscaleBtn.disabled = true;
  const isUpscale = state.quality.image === 'Upscale / Clean';
  $('#previewState').textContent = isUpscale
    ? 'Running local cutout & on-GPU Upscale / Clean…'
    : 'Running local ONNX cutout…';
  showPreviewLoader('#imagePreview', isUpscale ? 'Enhancing & removing background…' : 'Processing frame…');
  const body = new FormData();
  body.append('file', state.image);
  body.append('quality', state.quality.image);
  body.append('backdrop', state.backdrop.image);
  body.append('aspect_ratio', state.imageRatio || 'Original');
  body.append('engine', state.selectedEngine.image || (state.quality.image === 'Fast' ? 'Groq' : 'Bria'));
  if (state.selectedSubModel.image) body.append('sub_model', state.selectedSubModel.image);
  try {
    const response = await fetchWithTimeout('/api/cutout', { method: 'POST', body }, 300000); const data = await readResponse(response, 'Cutout failed');
    state.imageOutput = data.download;
    if (!state.imageNaturalSize) {
      const srcSize = Array.isArray(data.meta?.source_size) ? data.meta.source_size : null;
      if (srcSize && srcSize[0] > 0 && srcSize[1] > 0) {
        state.imageNaturalSize = { width: Number(srcSize[0]), height: Number(srcSize[1]) };
      } else if (data.meta?.width && data.meta?.height) {
        state.imageNaturalSize = { width: Number(data.meta.width), height: Number(data.meta.height) };
      }
    }
    if (data.meta?.detected_aspect_ratio && data.meta.detected_aspect_ratio !== 'Original' && state.imageRatio === 'Original') {
      state.imageRatio = data.meta.detected_aspect_ratio;
      $('#aspect').value = state.imageRatio;
    }
    const previewUrl = data.download.startsWith('/api/download/') ? `${data.download}?preview=1` : data.download;
    makeCompare('#imagePreview', state.imageBeforeUrl, previewUrl, $('#imageCompare').value, 'Original image', 'Background-removed image', { mediaType: 'image', hasOutput: true, backdrop: state.backdrop.image });
    setBackdropPreview($('#imagePreview'), state.backdrop.image); setRatio($('#imagePreview'), state.imageRatio, state.imageNaturalSize);
    triggerRevealSweep('#imagePreview');
    $('#downloadImage').href = data.download; $('#downloadImage').download = 'alphacut-cutout.png'; setEnabled($('#downloadImage'), true);
    const tier = data.meta?.tier ? ` · ${data.meta.tier}` : '';
    const scene = data.meta?.boundary?.scene_complexity ? ` · ${data.meta.boundary.scene_complexity} edges` : '';
    const eng = data.meta?.selected_engine ? ` · ${data.meta.selected_engine}` : '';
    const nim = data.meta?.nvidia_nim_active ? ` · ${data.meta.nvidia_nim_model}` : '';
    const nv = data.meta?.nvidia_active ? ` · ${data.meta.nvidia_model}` : '';
    $('#previewState').textContent = isUpscale
      ? `Upscale / Clean cutout ready${tier}${scene}${nim}${nv}`
      : `Cutout ready${eng}${scene}${tier}${nim}${nv}`;
    syncAvailableModels({ forceLive: false, silent: true });
    toast(isUpscale ? 'Upscale / Clean complete.' : 'Background removed successfully.', 'success');
  } catch (error) {
    hidePreviewLoader('#imagePreview', false);
    $('#previewState').textContent = error.message; toast(error.message, 'error');
  } finally { button.disabled = false; if (upscaleBtn && state.image) upscaleBtn.disabled = false; }
});
$('#upscaleImage')?.addEventListener('click', async () => {
  if (!state.image) return toast('Choose an image first.', 'error');
  const button = $('#upscaleImage'); const removeBtn = $('#removeImage');
  button.disabled = true; if (removeBtn) removeBtn.disabled = true;
  $('#previewState').textContent = 'Running Upscale / Clean enhancement…';
  showPreviewLoader('#imagePreview', 'Upscaling & cleaning detail…');
  const body = new FormData();
  body.append('file', state.image);
  body.append('provider', state.selectedEngine.image || 'Auto');
  body.append('mode', state.quality.image === 'Better' ? 'Better' : 'Fast');
  if (state.selectedSubModel.image) body.append('sub_model', state.selectedSubModel.image);
  body.append('aspect_ratio', state.imageRatio || 'Original');
  body.append('backdrop', state.backdrop.image || 'Alpha');
  body.append('upscale_factor', '2.0');
  body.append('preserve_alpha', 'true');
  try {
    const response = await fetchWithTimeout('/api/enhance', { method: 'POST', body }, 300000);
    const data = await readResponse(response, 'Upscale / Clean failed');
    const dlUrl = data.download || data.image_url;
    if (!dlUrl) throw new Error('Upscale / Clean returned no output file.');
    state.imageOutput = dlUrl;
    if (data.width && data.height && !state.imageNaturalSize) {
      state.imageNaturalSize = { width: Number(data.width), height: Number(data.height) };
    }
    const respRatio = (data.aspect_ratio && data.aspect_ratio !== 'Original') ? data.aspect_ratio : (data.detected_aspect_ratio || '');
    if (respRatio && respRatio !== 'Original' && state.imageRatio === 'Original') {
      state.imageRatio = respRatio;
      $('#aspect').value = state.imageRatio;
    }
    const previewUrl = dlUrl.startsWith('/api/download/') ? `${dlUrl}?preview=1` : dlUrl;
    makeCompare('#imagePreview', state.imageBeforeUrl, previewUrl, $('#imageCompare').value, 'Original image', 'Upscaled & cleaned image', { mediaType: 'image', hasOutput: true, backdrop: state.backdrop.image });
    setBackdropPreview($('#imagePreview'), state.backdrop.image); setRatio($('#imagePreview'), state.imageRatio, state.imageNaturalSize);
    triggerRevealSweep('#imagePreview');
    $('#downloadImage').href = dlUrl; $('#downloadImage').download = 'alphacut-upscale-clean.png'; setEnabled($('#downloadImage'), true);
    $('#previewState').textContent = data.status || `Upscale / Clean ready · ${data.provider || 'Local GPU'}`;
    syncAvailableModels({ forceLive: false, silent: true });
    toast('Upscale / Clean complete.', 'success');
  } catch (error) {
    hidePreviewLoader('#imagePreview', false);
    $('#previewState').textContent = error.message; toast(error.message, 'error');
  } finally { button.disabled = false; if (removeBtn && state.image) removeBtn.disabled = false; }
});
$('#downloadImage').addEventListener('click', event => {
  if (!state.imageOutput) {
    event.preventDefault();
    toast('Process an image before downloading.', 'error');
  }
});

// Video validation/staging is real; segmentation/export stays disabled until a native alpha-video engine exists.
$('#stageVideo').addEventListener('click', async () => {
  if (!state.video) return toast('Choose a video first.', 'error');
  if (state.video.size >= MAX_VIDEO_BYTES) return toast('Video must be strictly under 50 MB.', 'error');
  const button = $('#stageVideo'); button.disabled = true; $('#videoState').textContent = 'Validating video…';
  showPreviewLoader('#videoPreview', state.quality.video === 'Upscale / Clean' ? 'Enhancing video frame…' : 'Processing frame…');
  const body = new FormData();
  body.append('file', state.video);
  body.append('quality', state.quality.video);
  body.append('aspect_ratio', state.videoRatio || 'Original');
  body.append('engine', state.selectedEngine.video || (state.quality.video === 'Fast' ? 'Groq' : 'Bria'));
  if (state.selectedSubModel.video) body.append('sub_model', state.selectedSubModel.video);
  try {
    const response = await fetchWithTimeout('/api/video/validate', { method: 'POST', body }, 180000); const data = await readResponse(response, 'Video validation failed');
    if (data.width && data.height && !state.videoNaturalSize) {
      state.videoNaturalSize = { width: Number(data.width), height: Number(data.height) };
    }
    const vidDetected = data.detected_aspect_ratio && data.detected_aspect_ratio !== 'Original' ? data.detected_aspect_ratio : '';
    if (vidDetected && state.videoRatio === 'Original') {
      state.videoRatio = vidDetected;
      $('#videoAspect').value = state.videoRatio;
    }
    const afterVideoUrl = data.after_url || data.video_url || data.download;
    if (afterVideoUrl && state.videoObjectUrl) {
      makeCompare('#videoPreview', state.videoObjectUrl, afterVideoUrl, $('#videoCompare')?.value ?? 50, 'Original video', 'Processed video', { mediaType: 'video', hasOutput: true, backdrop: state.backdrop.video });
      setBackdropPreview($('#videoPreview'), state.backdrop.video); setRatio($('#videoPreview'), state.videoRatio, state.videoNaturalSize);
      triggerRevealSweep('#videoPreview');
    } else {
      setRatio($('#videoPreview'), state.videoRatio, state.videoNaturalSize);
      hidePreviewLoader('#videoPreview', true);
    }
    $('#videoState').textContent = data.message || 'Video accepted';
    $('#videoNotice').textContent = afterVideoUrl
      ? 'Synchronized Before / After video comparison ready.'
      : 'Upload accepted. Frame-by-frame segmentation and alpha-video export are not implemented in this UI build, so Download Alpha remains unavailable.';
    toast(afterVideoUrl ? 'Video comparison ready.' : 'Video accepted. Alpha export is not available yet.', 'success');
  } catch (error) {
    hidePreviewLoader('#videoPreview', false);
    $('#videoState').textContent = error.message; toast(error.message, 'error');
  } finally { button.disabled = false; }
});
$('#downloadVideo').addEventListener('click', () => toast('No processed alpha-video output is available yet.', 'error'));

// AI controls and up to four local reference images.
$$('.tool-card').forEach(button => button.addEventListener('click', () => {
  state.tool = button.dataset.tool;
  $$('.tool-card').forEach(card => { const active = card === button; card.classList.toggle('active', active); card.setAttribute('aria-pressed', String(active)); });
}));
$$('[data-camera]').forEach(button => button.addEventListener('click', () => {
  state.camera = button.dataset.camera; setActiveInGroup($('#cameraPresets'), '.preset-pill', 'camera', state.camera);
}));
$$('[data-look]').forEach(button => button.addEventListener('click', () => {
  state.look = button.dataset.look; setActiveInGroup($('#lookPresets'), '.preset-pill', 'look', state.look);
}));
function resolveAiTargetFraming() {
  const dimMap = {
    '1:1': [1024, 1024],
    '16:9': [1344, 768],
    '9:16': [768, 1344],
    '4:5': [896, 1120],
    '5:4': [1120, 896],
    '4:3': [1152, 864],
    '3:4': [864, 1152],
  };
  const manualRatio = $('#aiAspect')?.value;
  let aspectRatio = (manualRatio && manualRatio !== 'Original') ? manualRatio : (state.aiRatio || 'Original');
  if (aspectRatio === 'Original' && state.aiNaturalSize?.width && state.aiNaturalSize?.height) {
    aspectRatio = detectNearestRatioLabel(state.aiNaturalSize.width, state.aiNaturalSize.height);
  }
  if (dimMap[aspectRatio]) {
    const [w, h] = dimMap[aspectRatio];
    return { aspectRatio, width: w, height: h };
  }
  if (state.aiNaturalSize?.width && state.aiNaturalSize?.height) {
    const rw = state.aiNaturalSize.width;
    const rh = state.aiNaturalSize.height;
    const scale = 1024 / Math.max(rw, rh, 1);
    const w = Math.max(512, Math.min(1344, Math.round((rw * scale) / 8) * 8));
    const h = Math.max(512, Math.min(1344, Math.round((rh * scale) / 8) * 8));
    return { aspectRatio: 'Original', width: w, height: h };
  }
  return { aspectRatio: 'Original', width: 1024, height: 1024 };
}

function resetAiPreviewStage() {
  const stage = $('#aiPreview');
  if (!stage) return;
  stopVideoSync('#aiPreview');
  stage.classList.remove('is-comparing');
  setEnabled($('#aiAutoSweep'), false);
  setRatio(stage, 'Original', null);
  stage.replaceChildren();
  const empty = document.createElement('div');
  empty.className = 'compare-empty';
  const glyph = document.createElement('span');
  glyph.className = 'empty-glyph';
  glyph.textContent = '◫';
  const strong = document.createElement('strong');
  strong.textContent = 'Your creative canvas';
  const note = document.createElement('span');
  note.textContent = 'Upload an image to preview your cutout';
  empty.append(glyph, strong, note);
  stage.append(empty);
  $('#aiState').textContent = 'Waiting for direction';
}

function clearAiMedia() {
  if (state.aiMedia?.url) releaseUrl(state.aiMedia.url);
  state.aiMedia = null;
  const input = $('#aiMediaInput');
  if (input) input.value = '';
  const chipRow = $('#aiMediaList');
  if (chipRow) { chipRow.replaceChildren(); chipRow.classList.add('hidden'); }
  if ($('#aiMediaName')) $('#aiMediaName').textContent = 'png · jpg · webp · mp4 · mov · webm';
  if ($('#aiMediaStatus')) {
    $('#aiMediaStatus').classList.remove('is-error');
    $('#aiMediaStatus').textContent = 'Optional · < 50 MB video';
  }
  if (state.references.length === 0 && !state.aiOutput) {
    state.aiRatio = 'Original';
    if ($('#aiAspect')) $('#aiAspect').value = 'Original';
  } else if (state.references.length > 0 && !state.aiOutput) {
    state.aiNaturalSize = null;
    state.aiRatio = 'Original';
    if ($('#aiAspect')) $('#aiAspect').value = 'Original';
  }
  syncAiReferencePreview();
}

function setAiMediaFile(file) {
  if (!file) return;
  const isImg = isValidImageFile(file);
  const isVid = ['video/mp4', 'video/quicktime', 'video/webm'].includes((file.type || '').toLowerCase()) || /\.(mp4|mov|webm)$/i.test(file.name || '');
  const statusHint = $('#aiMediaStatus');
  if (!isImg && !isVid) {
    if (statusHint) { statusHint.classList.add('is-error'); statusHint.textContent = 'Unsupported file type'; }
    $('#aiState').textContent = 'Import rejected · choose PNG, JPG, JPEG, WEBP, MP4, MOV, or WEBM';
    toast('Choose a PNG, JPG, JPEG, WEBP, MP4, MOV or WEBM file.', 'error');
    return;
  }
  if (isImg && file.size > MAX_IMAGE_BYTES) {
    if (statusHint) { statusHint.classList.add('is-error'); statusHint.textContent = 'Rejected · > 25 MB'; }
    $('#aiState').textContent = `${file.name} rejected · image must be 25 MB or smaller`;
    toast(`${file.name} exceeds the 25 MB image limit.`, 'error');
    return;
  }
  if (isVid && file.size >= MAX_VIDEO_BYTES) {
    if (statusHint) { statusHint.classList.add('is-error'); statusHint.textContent = 'Rejected · >= 50 MB'; }
    $('#aiState').textContent = 'Video rejected · files at or above 50 MB are not allowed';
    toast('Video must be strictly smaller than 50 MB.', 'error');
    return;
  }
  if (state.aiMedia?.url) releaseUrl(state.aiMedia.url);
  state.aiOutput = null;
  state.aiNaturalSize = null;
  state.aiRatio = 'Original';
  if ($('#aiAspect')) $('#aiAspect').value = 'Original';
  setRatio($('#aiPreview'), 'Original', null);
  setEnabled($('#downloadAI'), false);
  const url = URL.createObjectURL(file);
  state.aiMedia = { type: isVid ? 'video' : 'image', file, url, name: file.name };
  if ($('#aiMediaName')) $('#aiMediaName').textContent = `${file.name} · ${formatBytes(file.size)}`;
  if (statusHint) {
    statusHint.classList.remove('is-error');
    statusHint.textContent = isVid ? 'Video imported' : 'Image imported';
  }
  const chipRow = $('#aiMediaList');
  if (chipRow) {
    chipRow.replaceChildren();
    const chip = document.createElement('span'); chip.className = 'reference-chip';
    const label = document.createElement('span'); label.textContent = `${isVid ? 'Video' : 'Image'}: ${file.name}`;
    const remove = document.createElement('button'); remove.type = 'button'; remove.textContent = '×'; remove.setAttribute('aria-label', `Remove ${file.name}`);
    remove.addEventListener('click', clearAiMedia);
    chip.append(label, remove);
    chipRow.append(chip);
    chipRow.classList.remove('hidden');
  }
  syncAiReferencePreview();
}

$('#aiMediaInput')?.addEventListener('change', event => { setAiMediaFile(event.target.files?.[0]); event.target.value = ''; });
const aiMediaDrop = $('#aiMediaDrop');
if (aiMediaDrop) {
  ['dragenter', 'dragover'].forEach(type => aiMediaDrop.addEventListener(type, event => { event.preventDefault(); aiMediaDrop.classList.add('drag'); }));
  ['dragleave', 'drop'].forEach(type => aiMediaDrop.addEventListener(type, event => { event.preventDefault(); aiMediaDrop.classList.remove('drag'); }));
  aiMediaDrop.addEventListener('drop', event => setAiMediaFile(event.dataTransfer?.files?.[0]));
  aiMediaDrop.addEventListener('keydown', event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); $('#aiMediaInput')?.click(); } });
}

function syncAiReferencePreview() {
  const mediaItem = state.aiMedia;
  const firstUrl = mediaItem?.url || state.referenceUrls[0];
  if (!firstUrl) {
    state.aiNaturalSize = null;
    if (!$('#aiAspect')?.value || $('#aiAspect')?.value === 'Original') {
      state.aiRatio = 'Original';
    }
    if (!state.aiOutput) resetAiPreviewStage();
    return;
  }

  if (mediaItem?.type === 'video') {
    if (!state.aiOutput) {
      $('#aiPreview').classList.remove('is-comparing');
      setEnabled($('#aiAutoSweep'), false);
      makeCompare('#aiPreview', firstUrl, null, 50, 'Imported video', 'AI result', { mediaType: 'video', hasOutput: false, backdrop: 'Alpha' });
      const vid = $('#aiPreview video');
      const syncVidMeta = () => {
        if (!state.aiMedia || state.aiMedia.url !== firstUrl) return;
        if (vid && vid.videoWidth > 0 && vid.videoHeight > 0) {
          state.aiNaturalSize = { width: vid.videoWidth, height: vid.videoHeight };
          const detected = detectNearestRatioLabel(vid.videoWidth, vid.videoHeight);
          const manual = $('#aiAspect')?.value;
          state.aiRatio = (manual && manual !== 'Original') ? manual : detected;
          if ($('#aiAspect') && detected !== 'Original' && (!manual || manual === 'Original')) {
            $('#aiAspect').value = detected;
          }
          setRatio($('#aiPreview'), state.aiRatio, state.aiNaturalSize);
          $('#aiState').textContent = `Video ${vid.videoWidth}×${vid.videoHeight} (${detected}) · ready for AI direction`;
        }
      };
      if (vid) {
        if (vid.readyState >= 1) syncVidMeta();
        else vid.addEventListener('loadedmetadata', syncVidMeta, { once: true });
      }
      $('#aiState').textContent = 'Video imported · detecting aspect ratio…';
    }
    return;
  }

  const probe = new Image();
  probe.onload = () => {
    const activeUrl = state.aiMedia?.url || state.referenceUrls[0];
    if (activeUrl !== firstUrl) return;
    if (probe.naturalWidth > 0 && probe.naturalHeight > 0) {
      state.aiNaturalSize = { width: probe.naturalWidth, height: probe.naturalHeight };
      const detected = detectNearestRatioLabel(probe.naturalWidth, probe.naturalHeight);
      const manual = $('#aiAspect')?.value;
      state.aiRatio = (manual && manual !== 'Original') ? manual : detected;
      if ($('#aiAspect') && detected !== 'Original' && (!manual || manual === 'Original')) {
        $('#aiAspect').value = detected;
      }
      setRatio($('#aiPreview'), state.aiRatio, state.aiNaturalSize);
      if (!state.aiOutput) {
        $('#aiState').textContent = `${mediaItem ? 'Imported image' : 'Reference'} loaded (${detected}) · ready for AI direction`;
      }
    }
  };
  probe.src = firstUrl;

  if (!state.aiOutput) {
    $('#aiPreview').classList.remove('is-comparing');
    setEnabled($('#aiAutoSweep'), false);
    $('#aiPreview').replaceChildren();
    const img = document.createElement('img'); img.src = firstUrl; img.alt = mediaItem ? 'Imported image' : 'First reference image';
    img.addEventListener('error', () => {
      $('#aiState').textContent = 'Imported preview failed to decode in browser.';
      toast('Preview could not be decoded.', 'error');
    }, { once: true });
    $('#aiPreview').append(img);
    setRatio($('#aiPreview'), state.aiRatio, state.aiNaturalSize);
    $('#aiState').textContent = `${mediaItem ? 'Image imported' : 'Reference loaded'} · detecting aspect ratio…`;
  }
}

function renderReferenceList() {
  $('#referenceCount').textContent = `${state.references.length} / 4`;
  const list = $('#referenceList'); list.replaceChildren();
  state.references.forEach((file, index) => {
    const chip = document.createElement('span'); chip.className = 'reference-chip';
    const name = document.createElement('span'); name.textContent = file.name;
    const remove = document.createElement('button'); remove.type = 'button'; remove.textContent = '×'; remove.setAttribute('aria-label', `Remove ${file.name}`);
    remove.addEventListener('click', () => {
      const removedPrimary = index === 0;
      state.references.splice(index, 1); releaseUrl(state.referenceUrls[index]); state.referenceUrls.splice(index, 1); renderReferenceList();
      if (removedPrimary || state.references.length === 0) {
        if (!state.aiMedia && !state.aiOutput) {
          state.aiNaturalSize = null;
          state.aiRatio = 'Original';
          if ($('#aiAspect')) $('#aiAspect').value = 'Original';
        }
        syncAiReferencePreview();
      }
    });
    chip.append(name, remove); list.append(chip);
  });
}
function setReferences(fileList) {
  const incoming = [...(fileList || [])];
  const hadNone = !state.aiMedia && state.references.length === 0;
  let added = false;
  for (const file of incoming) {
    if (state.references.length >= 4) { toast('A maximum of four reference images is allowed.', 'error'); break; }
    if (!isValidImageFile(file)) { toast('Reference images must be PNG, JPG, JPEG or WEBP.', 'error'); continue; }
    if (file.size > MAX_IMAGE_BYTES) { toast(`${file.name} exceeds the 25 MB image limit.`, 'error'); continue; }
    state.references.push(file); state.referenceUrls.push(URL.createObjectURL(file));
    added = true;
  }
  if (hadNone && added) {
    state.aiNaturalSize = null;
    state.aiRatio = 'Original';
    if ($('#aiAspect')) $('#aiAspect').value = 'Original';
  }
  renderReferenceList();
  if (state.references.length) syncAiReferencePreview();
}
$('#references').addEventListener('change', event => { setReferences(event.target.files); event.target.value = ''; });
const referenceDrop = $('#referenceDrop');
['dragenter', 'dragover'].forEach(type => referenceDrop.addEventListener(type, event => { event.preventDefault(); referenceDrop.classList.add('drag'); }));
['dragleave', 'drop'].forEach(type => referenceDrop.addEventListener(type, event => { event.preventDefault(); referenceDrop.classList.remove('drag'); }));
referenceDrop.addEventListener('drop', event => setReferences(event.dataTransfer?.files || []));

$('#runAI').addEventListener('click', async () => {
  const rawPrompt = $('#prompt').value.trim();
  const isEnhance = state.tool === 'Upscale & Enhance';
  if (!rawPrompt && !state.aiMedia && state.references.length === 0) return toast('Add a creative direction or import an image/video first.', 'error');
  if (state.references.length > 4) return toast('Use up to four reference images.', 'error');
  const promptText = rawPrompt
    ? `${rawPrompt}\nWorkflow: ${state.tool}. Camera: ${state.camera}. Look: ${state.look}.`
    : (isEnhance ? `Workflow: ${state.tool}. Enhance detail clarity cleanly.` : `Workflow: ${state.tool}. Cutout and refine subject cleanly.`);
  const chosenProvider = state.provider || 'Auto';
  const aiTarget = resolveAiTargetFraming();
  const body = new FormData();
  body.append('provider', chosenProvider);
  if (state.selectedSubModel.ai) body.append('sub_model', state.selectedSubModel.ai);
  body.append('mode', state.aiQuality);
  body.append('workflow', state.tool);
  body.append('look', state.look);
  body.append('aspect_ratio', aiTarget.aspectRatio);
  body.append('width', String(aiTarget.width));
  body.append('height', String(aiTarget.height));
  body.append('prompt', promptText);
  if (state.aiMedia?.file) body.append('media', state.aiMedia.file);
  state.references.forEach(file => body.append('references', file));
  const button = $('#runAI'); button.disabled = true;
  const targetDefault = state.aiQuality === 'Better' ? 'Bria AI' : 'Groq';
  $('#aiState').textContent = chosenProvider === 'Auto'
    ? `Smart routing (${state.aiQuality} default: ${targetDefault})…`
    : `Running ${state.aiQuality} Mode via ${chosenProvider}…`;
  showPreviewLoader('#aiPreview', 'Generating preview…');
  try {
    const response = await fetchWithTimeout('/api/ai/run', { method: 'POST', body }, 180000); const data = await readResponse(response, 'Provider unavailable');
    const resultUrl = data.image_url || data.video_url || data.download || data.url;
    if (!resultUrl) throw new Error('The provider returned no image output. No preview was fabricated.');
    state.aiOutput = resultUrl; releaseUrl(state.aiOutputObjectUrl); state.aiOutputObjectUrl = null;
    const previewUrl = resultUrl.startsWith('/api/download/') ? `${resultUrl}?preview=1` : resultUrl;
    const beforeUrl = state.aiMedia?.url || state.referenceUrls[0];
    const beforeIsImage = state.aiMedia?.type !== 'video';
    const isVideoResult = Boolean(data.video_url) || /\.(mp4|mov|webm)(\?|$)/i.test(previewUrl);
    const outW = Number(data.width) || 0;
    const outH = Number(data.height) || 0;
    if (outW > 0 && outH > 0) {
      state.aiNaturalSize = { width: outW, height: outH };
    }
    const serverRatio = (data.aspect_ratio && data.aspect_ratio !== 'Original')
      ? data.aspect_ratio
      : ((data.detected_aspect_ratio && data.detected_aspect_ratio !== 'Original') ? data.detected_aspect_ratio : '');
    const effectiveRatio = serverRatio || (state.aiNaturalSize ? detectNearestRatioLabel(state.aiNaturalSize.width, state.aiNaturalSize.height) : aiTarget.aspectRatio);
    state.aiRatio = effectiveRatio || 'Original';
    if ($('#aiAspect') && state.aiRatio && $('#aiAspect').value !== state.aiRatio) {
      $('#aiAspect').value = state.aiRatio;
    }
    if (beforeUrl) {
      makeCompare('#aiPreview', beforeUrl, previewUrl, $('#aiCompare').value, beforeIsImage ? 'Original image' : 'Original video', 'AI result', { mediaType: isVideoResult ? 'video' : 'image', beforeIsImage, beforeIsVideo: state.aiMedia?.type === 'video', hasOutput: true, backdrop: 'Alpha' });
      setRatio($('#aiPreview'), state.aiRatio, state.aiNaturalSize);
      triggerRevealSweep('#aiPreview');
    } else {
      stopVideoSync('#aiPreview');
      $('#aiPreview').classList.remove('is-comparing');
      setEnabled($('#aiAutoSweep'), false);
      $('#aiPreview').replaceChildren();
      if (isVideoResult) {
        const video = document.createElement('video'); video.className = 'video-preview'; video.src = previewUrl;
        video.playsInline = true; video.muted = true; video.loop = true; video.controls = false;
        video.addEventListener('loadedmetadata', () => {
          if (video.videoWidth > 0 && video.videoHeight > 0) {
            state.aiNaturalSize = { width: video.videoWidth, height: video.videoHeight };
            const vidRatio = detectNearestRatioLabel(video.videoWidth, video.videoHeight);
            state.aiRatio = state.aiRatio !== 'Original' ? state.aiRatio : vidRatio;
            if ($('#aiAspect') && state.aiRatio) $('#aiAspect').value = state.aiRatio;
            setRatio($('#aiPreview'), state.aiRatio, state.aiNaturalSize);
          }
        }, { once: true });
        video.addEventListener('error', () => {
          hidePreviewLoader('#aiPreview', false);
          $('#aiState').textContent = 'Generated video failed to load in browser preview — use Download PNG / Alpha.';
          toast('Generated video could not be decoded in preview.', 'error');
        }, { once: true });
        const play = document.createElement('button'); play.className = 'video-play'; play.type = 'button';
        play.setAttribute('aria-label', 'Play'); play.textContent = '▶';
        play.addEventListener('click', async () => {
          if (video.paused) {
            try { await video.play(); play.textContent = 'Ⅱ'; play.setAttribute('aria-label', 'Pause'); }
            catch { toast('Video playback could not start.', 'error'); }
          } else { video.pause(); play.textContent = '▶'; play.setAttribute('aria-label', 'Play'); }
        });
        $('#aiPreview').append(video, play);
        setRatio($('#aiPreview'), state.aiRatio, state.aiNaturalSize);
      } else {
        const img = document.createElement('img'); img.src = previewUrl; img.alt = 'AI-generated result';
        img.addEventListener('load', () => {
          if (img.naturalWidth > 0 && img.naturalHeight > 0) {
            state.aiNaturalSize = { width: img.naturalWidth, height: img.naturalHeight };
            const imgRatio = detectNearestRatioLabel(img.naturalWidth, img.naturalHeight);
            if (!state.aiRatio || state.aiRatio === 'Original') {
              state.aiRatio = imgRatio;
            }
            if ($('#aiAspect') && state.aiRatio) $('#aiAspect').value = state.aiRatio;
            setRatio($('#aiPreview'), state.aiRatio, state.aiNaturalSize);
          }
        }, { once: true });
        img.addEventListener('error', () => {
          hidePreviewLoader('#aiPreview', false);
          $('#aiState').textContent = 'Generated image failed to load in preview.';
          toast('Generated image failed to load in preview.', 'error');
        }, { once: true });
        $('#aiPreview').append(img);
        setRatio($('#aiPreview'), state.aiRatio, state.aiNaturalSize);
      }
      triggerRevealSweep('#aiPreview');
    }
    setEnabled($('#downloadAI'), true);
    const label = data.status || `${state.aiQuality} result ready · ${data.provider || state.provider}`;
    $('#aiState').textContent = label;
    toast(data.offline_fallback ? label : 'AI result ready.', 'success');
  } catch (error) {
    hidePreviewLoader('#aiPreview', false);
    state.aiOutput = null; setEnabled($('#downloadAI'), false); $('#aiState').textContent = error.message; toast(error.message, 'error');
  } finally { button.disabled = false; }
});
$('#downloadAI').addEventListener('click', async () => {
  if (!state.aiOutput) return toast('No AI output is available to download.', 'error');
  try {
    const response = await fetchWithTimeout(state.aiOutput, {}, 120000); if (!response.ok) throw new Error('AI output could not be downloaded.');
    const blob = await response.blob(); const url = URL.createObjectURL(blob);
    const isVid = (blob.type || '').startsWith('video/') || /\.(mp4|mov|webm)(\?|$)/i.test(state.aiOutput);
    const anchor = document.createElement('a'); anchor.href = url; anchor.download = isVid ? 'alphacut-ai-result.mp4' : 'alphacut-ai-result.png'; document.body.append(anchor); anchor.click(); anchor.remove(); setTimeout(() => releaseUrl(url), 1200);
  } catch (error) { toast(error.message, 'error'); }
});

function setMenuOpen(open) {
  const popover = $('#moreMenuPopover');
  const trigger = $('#menuTrigger');
  if (!popover || !trigger) return;
  if (open) setModelPickerOpen(null, false);
  popover.classList.toggle('hidden', !open);
  trigger.setAttribute('aria-expanded', String(open));
  if (state.bridgeSession) $('#topPluginBtn')?.setAttribute('aria-expanded', String(open));
}

$('#menuTrigger')?.addEventListener('click', event => {
  event.stopPropagation();
  const isOpen = !$('#moreMenuPopover')?.classList.contains('hidden');
  setMenuOpen(!isOpen);
  if (!isOpen) refreshCapabilities();
});

$('#topPluginBtn').addEventListener('click', event => {
  event.stopPropagation();
  if (!state.bridgeSession) return;
  const isOpen = !$('#moreMenuPopover')?.classList.contains('hidden');
  setMenuOpen(!isOpen);
});

document.addEventListener('click', event => {
  if (state.openModelPicker) {
    const picker = $(`#${state.openModelPicker}ModelPicker`);
    if (picker && !picker.contains(event.target)) {
      setModelPickerOpen(null, false);
    }
  }
  const popover = $('#moreMenuPopover');
  const trigger = $('#menuTrigger');
  const topPlugin = $('#topPluginBtn');
  if (!popover || popover.classList.contains('hidden')) return;
  if (!popover.contains(event.target) && !trigger?.contains(event.target) && !topPlugin?.contains(event.target)) {
    setMenuOpen(false);
  }
});

document.addEventListener('keydown', event => {
  if (event.key !== 'Escape') return;
  if (!$('#nvidiaConfirmModal')?.classList.contains('hidden')) {
    closeConfirmModal();
    return;
  }
  setModelPickerOpen(null, false);
  setMenuOpen(false);
});

// Verified bridge launch only. No UI switch or query-only preview can bypass server verification.
$('#insertBtn').addEventListener('click', async () => {
  if (!state.bridgeSession || !state.bridgeHost || !VALID_HOSTS.has(state.bridgeHost)) return;
  const assetUrl = state.mode === 'ai' ? state.aiOutput : state.imageOutput;
  if (!assetUrl) return toast('Process an image or create an AI output before inserting.', 'error');
  const button = $('#insertBtn'); button.disabled = true;
  try {
    const assetResponse = await fetch(assetUrl); if (!assetResponse.ok) throw new Error('The processed asset could not be read.');
    const blob = await assetResponse.blob(); const body = new FormData(); body.append('track', state.track);
    body.append('asset', blob, state.aiOutput ? 'alphacut-ai-output.png' : 'alphacut-cutout.png');
    const response = await fetch(`/api/nle/insert${location.search}`, { method: 'POST', headers: { 'X-Bridge-Session': state.bridgeSession }, body });
    const data = await readResponse(response, 'Timeline insertion unavailable'); toast(data.message || 'Timeline insertion complete.', 'success');
  } catch (error) { toast(error.message, 'error'); }
  finally { button.disabled = false; }
});

function renderCapabilitiesSummary(caps) {
  if (!caps) return;
  cachedCapabilities = caps;
  const quick = $('#hwQuickSummary');
  if (!quick) return;
  const parts = [
    caps.cpu?.name || 'CPU',
    caps.cpu?.total_ram_gb != null ? `${caps.cpu.total_ram_gb} GB RAM` : '',
    caps.gpu?.name || 'Integrated / No GPU',
    caps.gpu?.vram_gb != null ? `${caps.gpu.vram_gb} GB VRAM` : ''
  ].filter(Boolean);
  quick.textContent = parts.join(' · ');
}

async function refreshCapabilities() {
  try {
    const resp = await fetchWithTimeout('/api/system/capabilities', {}, 8000);
    const data = await readResponse(resp, 'Hardware capabilities unavailable');
    renderCapabilitiesSummary(data);
    return data;
  } catch {
    return cachedCapabilities;
  }
}

function setDlButtonLabel(btn, text) {
  if (!btn) return;
  const label = btn.querySelector('.nv-btn-label');
  if (label) label.textContent = text;
  else btn.textContent = text;
}

function renderNvidiaModelStatus(nv, { autoActivate = false } = {}) {
  if (!nv) return;
  if (nv.capabilities) renderCapabilitiesSummary(nv.capabilities);
  const ratio = nv.installed_ratio || `${nv.installed_count ?? 0} / ${nv.total_count ?? 2}`;
  const countNode = $('#nvidiaModelCount');
  if (countNode) countNode.textContent = ratio;
  const promoCount = $('#promoNvidiaCount');
  if (promoCount) promoCount.textContent = ratio;

  const boltPresent = Boolean(nv.fast_model?.weights_present);
  const vlPresent = Boolean(nv.better_model?.weights_present);
  const activeModel = nv.active_model || null;
  const boltState = $('#nvBoltState');
  const vlState = $('#nvVlState');
  if (boltState) {
    boltState.textContent = boltPresent
      ? (activeModel === nv.fast_model?.id ? 'Fast · Active locally' : 'Fast · Installed locally')
      : 'Fast · Not installed (6.7 GiB)';
  }
  if (vlState) {
    vlState.textContent = vlPresent
      ? (activeModel === nv.better_model?.id ? 'Better · Active locally' : 'Better · Installed locally')
      : 'Better · Not installed (16.3 GiB)';
  }

  const dlBolt = $('[data-nv-download="nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B"]');
  const dlVl = $('[data-nv-download="nvidia/Llama-3.1-Nemotron-Nano-VL-8B-V1"]');
  const downloading = Boolean(nv.download_job?.running);
  const wasDownloading = nvDownloadWasRunning;
  nvDownloadWasRunning = downloading;
  nvDownloadingModels = downloading ? (nv.download_job?.target_models || []) : [];

  if (dlBolt) {
    dlBolt.disabled = boltPresent || downloading;
    setDlButtonLabel(dlBolt, boltPresent ? 'Installed' : (downloading ? 'Downloading…' : 'Download'));
  }
  if (dlVl) {
    dlVl.disabled = vlPresent || downloading;
    setDlButtonLabel(dlVl, vlPresent ? 'Installed' : (downloading ? 'Downloading…' : 'Download'));
  }

  let newlyInstalledModel = null;
  if (nvInitialized) {
    if (!nvBoltWasPresent && boltPresent) newlyInstalledModel = nv.fast_model?.id;
    if (!nvVlWasPresent && vlPresent) newlyInstalledModel = nv.better_model?.id;
  }
  nvBoltWasPresent = boltPresent;
  nvVlWasPresent = vlPresent;
  nvInitialized = true;

  if (wasDownloading && !downloading && nv.download_job?.error) {
    toast(nv.download_job.error, 'error');
  }

  const autoModel = newlyInstalledModel || (autoActivate ? (nv.download_job?.auto_activated_model || activeModel) : null);
  if (autoModel) {
    syncAvailableModels({ forceLive: false, silent: true }).then(() => autoActivateNvidiaInUI(autoModel));
  } else if (wasDownloading !== downloading) {
    syncAvailableModels({ forceLive: false, silent: true });
  } else if (newlyInstalledModel === null && nvInitialized) {
    renderModelPicker('image');
    renderModelPicker('video');
  }
}

async function refreshNvidiaStatus(autoActivate = false) {
  try {
    const resp = await fetch('/api/nvidia/status');
    const data = await readResponse(resp, 'NVIDIA status unavailable');
    renderNvidiaModelStatus(data, { autoActivate: autoActivate || Boolean(data.download_job?.auto_activated_model && !nvInitialized) });
    if (data.download_job?.running) setTimeout(() => refreshNvidiaStatus(true), 2500);
  } catch { /* offline ignored */ }
}

function closeConfirmModal() {
  pendingDownloadModelId = null;
  $('#nvidiaConfirmModal')?.classList.add('hidden');
}

async function openConfirmDownloadModal(modelId) {
  const modal = $('#nvidiaConfirmModal');
  if (!modal) return;
  const caps = (await refreshCapabilities()) || cachedCapabilities || {};
  const assessment = caps.models?.[modelId] || {};
  const fallbackReq = modelId.includes('Bolt')
    ? { role: 'Fast', download_gib: 6.71, min_vram_gb: 4.0, recommended_vram_gb: 6.0, required_ram_gb: 16.0, required_gpu: 'Single NVIDIA GPU (CUDA, 6–8 GB VRAM recommended)' }
    : { role: 'Better', download_gib: 16.26, min_vram_gb: 8.0, recommended_vram_gb: 12.0, required_ram_gb: 24.0, required_gpu: 'Single NVIDIA GPU (CUDA, 12–16 GB VRAM recommended)' };
  const req = assessment.requirements || fallbackReq;
  const status = assessment.match_status || 'partial_warning';
  const badgeClass = status === 'compatible' ? 'compat-ok' : (status === 'incompatible' ? 'compat-bad' : 'compat-warn');

  $('#confirmModelTitle').textContent = `Download ${modelId.split('/').pop()}`;
  const badge = $('#confirmCompatBadge');
  badge.className = `compat-badge ${badgeClass}`;
  badge.textContent = assessment.match_badge || 'Verify Hardware Match';
  $('#confirmCompatReason').textContent = assessment.reason || 'Review system CPU, RAM, GPU, VRAM and disk capacity before starting the download.';

  const cpuCores = caps.cpu?.physical_cores && caps.cpu?.logical_cores
    ? ` (${caps.cpu.physical_cores}C / ${caps.cpu.logical_cores}T)`
    : '';
  $('#confirmUserCpu').textContent = `${caps.cpu?.name || 'Unknown CPU'}${cpuCores}`;
  $('#confirmUserRam').textContent = caps.cpu?.total_ram_gb != null
    ? `${caps.cpu.total_ram_gb} GB (${caps.cpu.available_ram_gb ?? '?'} GB free)`
    : 'Unknown';
  $('#confirmUserGpu').textContent = `${caps.gpu?.name || 'No dedicated GPU'} (${caps.gpu?.vendor || 'Unknown'})`;
  $('#confirmUserVram').textContent = caps.gpu?.vram_gb != null ? `${caps.gpu.vram_gb} GB` : 'Shared / N/A';
  $('#confirmUserDisk').textContent = caps.disk?.free_gib != null ? `${caps.disk.free_gib} GiB free` : 'Unknown';

  $('#confirmReqModel').textContent = `${modelId.split('/').pop()} (${req.role})`;
  $('#confirmReqSize').textContent = `~${req.download_gib} GiB`;
  $('#confirmReqVram').textContent = `${req.min_vram_gb} GB min · ${req.recommended_vram_gb} GB rec.`;
  $('#confirmReqRam').textContent = `${req.required_ram_gb} GB RAM`;
  $('#confirmReqGpu').textContent = req.required_gpu;

  pendingDownloadModelId = modelId;
  modal.classList.remove('hidden');
  $('#confirmDownload')?.focus();
}

$('#confirmCancel')?.addEventListener('click', closeConfirmModal);
$('#nvidiaConfirmModal')?.addEventListener('click', event => {
  if (event.target === $('#nvidiaConfirmModal')) closeConfirmModal();
});

$('#confirmDownload')?.addEventListener('click', async () => {
  const modelId = pendingDownloadModelId;
  if (!modelId) return;
  const confirmBtn = $('#confirmDownload');
  const dlBtn = $(`[data-nv-download="${modelId}"]`);
  confirmBtn.disabled = true;
  if (dlBtn) dlBtn.disabled = true;
  const body = new FormData();
  body.append('model_id', modelId);
  try {
    const resp = await fetch('/api/nvidia/download', { method: 'POST', body });
    const data = await readResponse(resp, 'Download could not start');
    closeConfirmModal();
    if (data.available_models) {
      state.availableModels = data.available_models;
      renderModelPicker('image');
      renderModelPicker('video');
      renderModelPicker('ai');
    }
    renderNvidiaModelStatus(data, { autoActivate: Boolean(data.already_complete) });
    toast(data.message || `Downloading ${modelId} (existing models preserved).`, 'success');
    if (data.download_job?.running) setTimeout(() => refreshNvidiaStatus(true), 2500);
  } catch (err) {
    toast(err.message, 'error');
    refreshNvidiaStatus(false);
  } finally {
    confirmBtn.disabled = false;
  }
});

$$('[data-nv-locate]').forEach(btn => btn.addEventListener('click', () => {
  locatingModelId = btn.dataset.nvLocate;
  const box = $('#nvidiaLocateBox');
  const input = $('#nvidiaLocateInput');
  if (box && input) {
    box.classList.remove('hidden');
    input.value = '';
    input.placeholder = locatingModelId.includes('Bolt')
      ? 'Folder or .gguf path for NVIDIA-Nemotron-3.5-Bolt-E4B'
      : 'Folder or .safetensors path for Llama-3.1-Nemotron-Nano-VL-8B-V1';
    input.focus();
  }
}));

$('#nvidiaLocateCancel')?.addEventListener('click', () => {
  locatingModelId = null;
  $('#nvidiaLocateBox')?.classList.add('hidden');
});

$('#nvidiaLocateConfirm')?.addEventListener('click', async () => {
  if (!locatingModelId) return;
  const localPath = ($('#nvidiaLocateInput')?.value || '').trim();
  if (!localPath) return toast('Enter a valid local folder or model file path.', 'error');
  const body = new FormData();
  body.append('model_id', locatingModelId);
  body.append('local_path', localPath);
  try {
    const resp = await fetch('/api/nvidia/locate', { method: 'POST', body });
    const data = await readResponse(resp, 'Could not locate model path');
    if (data.available_models) {
      state.availableModels = data.available_models;
      renderModelPicker('image');
      renderModelPicker('video');
      renderModelPicker('ai');
    }
    renderNvidiaModelStatus(data.status, { autoActivate: Boolean(data.auto_activated) });
    $('#nvidiaLocateBox')?.classList.add('hidden');
    locatingModelId = null;
    toast(`Located & auto-activated offline model (${data.status?.installed_ratio}).`, 'success');
  } catch (err) { toast(err.message, 'error'); }
});

$$('[data-nv-download]').forEach(btn => btn.addEventListener('click', () => {
  openConfirmDownloadModal(btn.dataset.nvDownload);
}));

async function initialize() {
  setTheme(0); setMode('image'); setBackdropPreview($('#imagePreview'), 'Alpha'); setBackdropPreview($('#videoPreview'), 'Alpha');
  setQuality('image', 'Fast'); setQuality('video', 'Fast'); setAIQuality('Fast');
  startPromoBannerCycle();
  try {
    const response = await fetch('/api/health'); const data = await readResponse(response, 'Local backend unavailable');
    const hw = data.hardware?.active_provider ? ` · ${data.hardware.active_provider}` : '';
    setStatus(`Local engine ready · ${data.version}${hw}`);
    renderNvidiaModelStatus(data.nvidia_local);
    await syncAvailableModels({ forceLive: false, silent: true });
  } catch { setStatus('Local backend not connected'); }
  const params = new URLSearchParams(location.search); const host = (params.get('bridge') || '').toLowerCase();
  if (!VALID_HOSTS.has(host) || !params.get('bridge_token')) return;
  try {
    const response = await fetch(`/api/bridge${location.search}`); const data = await readResponse(response, 'Bridge verification failed');
    if (!data.active || !data.session_id || data.host !== host || !Array.isArray(data.available_tracks)) return;
    state.bridgeSession = data.session_id; state.bridgeHost = data.host; state.bridgeAdapterAvailable = data.adapter_available === true;
    const trackSelect = $('#track'); trackSelect.replaceChildren(...data.available_tracks.map(track => {
      const option = document.createElement('option'); option.value = track; option.textContent = track; return option;
    }));
    state.track = trackSelect.value || 'V1';
    const hostLabel = $('#bridgeHostLabel'); if (hostLabel) hostLabel.textContent = `${data.host} bridge`;
    $('#topPluginBtn').classList.remove('hidden'); $('#topPluginBtn').setAttribute('aria-expanded', 'false');
    $('#bridgeControls').classList.remove('hidden');
    const badge = $('#bridgeMenuBadge'); if (badge) badge.textContent = `${data.host} connected`;
    $('#bridgeStandaloneHint')?.classList.add('hidden');
    $('#insertBtn').disabled = false;
    $('#insertBtn').title = state.bridgeAdapterAvailable ? `Insert into ${data.host}` : `${data.host} adapter unavailable; insertion fails safely`;
    setStatus(`Verified bridge · ${data.host}`);
  } catch { /* Fail closed: standalone launch remains hidden. */ }
}

window.addEventListener('online', () => {
  state.internetConnected = true;
  syncAvailableModels({ forceLive: true, silent: true });
});
window.addEventListener('offline', () => {
  state.internetConnected = false;
  syncAvailableModels({ forceLive: false, silent: true });
});
let pointerFxCleanup = null;

function initPointerRippleFX() {
  const layer = $('#pointerFxLayer');
  const aura = $('#pointerGlowAura');
  if (!layer || !aura) return;
  const reducedMotion = typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  if (reducedMotion) return;

  let targetX = -999;
  let targetY = -999;
  let curX = -999;
  let curY = -999;
  let hasCoords = false;
  let rafId = 0;
  let idleTimer = 0;
  let active = false;

  const stopRaf = () => {
    if (rafId) {
      cancelAnimationFrame(rafId);
      rafId = 0;
    }
  };

  const renderFrame = () => {
    rafId = 0;
    if (!hasCoords) return;
    curX += (targetX - curX) * 0.22;
    curY += (targetY - curY) * 0.22;
    aura.style.transform = `translate3d(${(curX - 120).toFixed(1)}px, ${(curY - 120).toFixed(1)}px, 0)`;
    if (active && (Math.abs(targetX - curX) > 0.35 || Math.abs(targetY - curY) > 0.35)) {
      rafId = requestAnimationFrame(renderFrame);
    }
  };

  const moveTo = (x, y) => {
    if (!Number.isFinite(x) || !Number.isFinite(y)) return;
    if (!hasCoords) {
      curX = x;
      curY = y;
      hasCoords = true;
    }
    targetX = x;
    targetY = y;
    active = true;
    aura.classList.add('is-active');
    clearTimeout(idleTimer);
    idleTimer = setTimeout(() => {
      active = false;
      aura.classList.remove('is-active');
    }, 1350);
    if (!rafId) rafId = requestAnimationFrame(renderFrame);
  };

  const fadeOut = () => {
    clearTimeout(idleTimer);
    active = false;
    aura.classList.remove('is-active');
  };

  const spawnTapRipple = (x, y) => {
    if (!Number.isFinite(x) || !Number.isFinite(y)) return;
    while (layer.querySelectorAll('.tap-ripple-burst').length >= 6) {
      layer.querySelector('.tap-ripple-burst')?.remove();
    }
    const burst = document.createElement('span');
    burst.className = 'tap-ripple-burst';
    burst.style.transform = `translate3d(${(x - 42).toFixed(1)}px, ${(y - 42).toFixed(1)}px, 0)`;
    const ring1 = document.createElement('span');
    ring1.className = 'tap-ring tap-ring-1';
    const ring2 = document.createElement('span');
    ring2.className = 'tap-ring tap-ring-2';
    burst.append(ring1, ring2);
    layer.append(burst);
    setTimeout(() => burst.remove(), 760);
  };

  const onPointerMove = e => moveTo(e.clientX, e.clientY);
  const onTouchMove = e => {
    const t = e.touches?.[0];
    if (t) moveTo(t.clientX, t.clientY);
  };
  const onPointerDown = e => {
    moveTo(e.clientX, e.clientY);
    spawnTapRipple(e.clientX, e.clientY);
  };

  window.addEventListener('pointermove', onPointerMove, { passive: true });
  window.addEventListener('touchmove', onTouchMove, { passive: true });
  window.addEventListener('pointerdown', onPointerDown, { passive: true });
  window.addEventListener('pointerleave', fadeOut, { passive: true });
  window.addEventListener('touchend', fadeOut, { passive: true });
  window.addEventListener('touchcancel', fadeOut, { passive: true });
  window.addEventListener('blur', fadeOut);

  pointerFxCleanup = () => {
    stopRaf();
    clearTimeout(idleTimer);
    window.removeEventListener('pointermove', onPointerMove);
    window.removeEventListener('touchmove', onTouchMove);
    window.removeEventListener('pointerdown', onPointerDown);
    window.removeEventListener('pointerleave', fadeOut);
    window.removeEventListener('touchend', fadeOut);
    window.removeEventListener('touchcancel', fadeOut);
    window.removeEventListener('blur', fadeOut);
  };
}

window.addEventListener('beforeunload', () => {
  clearTimeout(promoHideTimer); clearInterval(promoCycleTimer);
  pointerFxCleanup?.();
  Object.keys(stageControls).forEach(sel => { cancelAutoSweep(sel); stopVideoSync(sel); });
  releaseUrl(state.imageBeforeUrl); releaseUrl(state.videoObjectUrl); releaseUrl(state.aiOutputObjectUrl);
  state.referenceUrls.forEach(releaseUrl);
});
initPointerRippleFX();
initialize();
