// Countdown para próxima misión confirmada
document.querySelectorAll("[data-countdown]").forEach((el) => {
  const target = el.getAttribute("data-target");
  if (!target) return;
  const targetMs = new Date(target).getTime();
  if (Number.isNaN(targetMs)) return;

  const update = () => {
    const diff = targetMs - Date.now();
    if (diff <= 0) {
      el.textContent = "En curso / Hoy";
      return;
    }
    const days = Math.floor(diff / (1000 * 60 * 60 * 24));
    const hours = Math.floor((diff / (1000 * 60 * 60)) % 24);
    el.textContent = days > 0 ? `Faltan ${days}d ${hours}h` : `Faltan ${hours}h`;
  };
  update();
  setInterval(update, 60000);
});

// Modal de detalle en el calendario
const modal = document.getElementById("missionModal");
if (modal) {
  const closeBtn = document.getElementById("closeModal");
  document.querySelectorAll(".cal-event").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.getElementById("mTitle").textContent = btn.dataset.missionTitle || "";
      document.getElementById("mCampaign").textContent =
        `${btn.dataset.missionCampaign || ""} · ${btn.dataset.missionStatus || ""}`;
      document.getElementById("mDate").textContent = btn.dataset.missionDate || "";
      document.getElementById("mWorld").textContent = btn.dataset.missionWorld || "";
      document.getElementById("mStatLabel").textContent = btn.dataset.missionStatLabel || "Asistentes";
      document.getElementById("mSlots").textContent = btn.dataset.missionSlots || "";
      document.getElementById("mDesc").textContent = btn.dataset.missionDesc || "";
      document.getElementById("mEditors").textContent = btn.dataset.missionEditors
        ? `Edición: ${btn.dataset.missionEditors}`
        : "";
      document.getElementById("mImg").src = btn.dataset.missionImg || "";

      const urlEl = document.getElementById("mUrl");
      if (btn.dataset.missionUrl) {
        urlEl.href = btn.dataset.missionUrl;
        urlEl.style.display = "inline-flex";
      } else {
        urlEl.style.display = "none";
      }
      modal.showModal();
    });
  });

  closeBtn?.addEventListener("click", () => modal.close());
  modal.addEventListener("click", (e) => {
    if (e.target === modal) modal.close();
  });
}

// ---------------------------------------------------------------------------
// PWA: Instalación en celular/PC + Notificaciones Push
// ---------------------------------------------------------------------------
let deferredInstallPrompt = null;
let swRegistration = null;

function urlBase64ToUint8Array(base64String) {
  const padding = "=".repeat((4 - (base64String.length % 4)) % 4);
  const base64 = (base64String + padding).replace(/-/g, "+").replace(/_/g, "/");
  const rawData = atob(base64);
  const outputArray = new Uint8Array(rawData.length);
  for (let i = 0; i < rawData.length; ++i) outputArray[i] = rawData.charCodeAt(i);
  return outputArray;
}

const pwaModal = document.getElementById("pwaModal");
const btnInstallApp = document.getElementById("btnInstallApp");
const btnInstallModal = document.getElementById("btnInstallModal");
const btnNotifyHeader = document.getElementById("btnNotifyHeader");
const btnTogglePush = document.getElementById("btnTogglePush");
const btnTestPush = document.getElementById("btnTestPush");
const pushStatusText = document.getElementById("pushStatusText");

window.addEventListener("beforeinstallprompt", (e) => {
  e.preventDefault();
  deferredInstallPrompt = e;
  if (btnInstallApp) btnInstallApp.style.display = "inline-flex";
  if (btnInstallModal) btnInstallModal.style.display = "inline-flex";
});

async function triggerInstall() {
  if (!deferredInstallPrompt) return;
  deferredInstallPrompt.prompt();
  await deferredInstallPrompt.userChoice;
  deferredInstallPrompt = null;
  if (btnInstallApp) btnInstallApp.style.display = "none";
  if (btnInstallModal) btnInstallModal.style.display = "none";
}

btnInstallApp?.addEventListener("click", triggerInstall);
btnInstallModal?.addEventListener("click", triggerInstall);

async function refreshPushUI() {
  if (!pushStatusText || !btnTogglePush) return;
  if (!("serviceWorker" in navigator) || !("Notification" in window)) {
    pushStatusText.textContent = "Este navegador no soporta notificaciones push.";
    btnTogglePush.disabled = true;
    return;
  }
  if (!swRegistration) {
    pushStatusText.textContent = "Service Worker no disponible (requiere localhost o HTTPS).";
    return;
  }
  const sub = await swRegistration.pushManager?.getSubscription();
  if (sub) {
    pushStatusText.textContent = "Estado: ✅ Notificaciones ACTIVAS en este dispositivo.";
    btnTogglePush.textContent = "Desactivar notificaciones";
    if (btnNotifyHeader) btnNotifyHeader.textContent = "🔔 Alertas ON";
  } else {
    pushStatusText.textContent = "Estado: Desactivadas. Activálas para recibir avisos de misiones.";
    btnTogglePush.textContent = "Activar notificaciones";
    if (btnNotifyHeader) btnNotifyHeader.textContent = "🔔 Alertas";
  }
}

async function initPWA() {
  if ("serviceWorker" in navigator) {
    try {
      swRegistration = await navigator.serviceWorker.register("/sw.js", { scope: "/" });
    } catch (err) {
      console.warn("SW register failed:", err);
    }
  }
  await refreshPushUI();
}

btnNotifyHeader?.addEventListener("click", async () => {
  await refreshPushUI();
  pwaModal?.showModal();
});
document.querySelectorAll("[data-open-pwa-modal]").forEach((el) => {
  el.addEventListener("click", async () => {
    await refreshPushUI();
    pwaModal?.showModal();
  });
});
document.getElementById("closePwaModal")?.addEventListener("click", () => pwaModal?.close());
pwaModal?.addEventListener("click", (e) => {
  if (e.target === pwaModal) pwaModal.close();
});

btnTogglePush?.addEventListener("click", async () => {
  if (!swRegistration) {
    pushStatusText.textContent = "Necesitás abrir la web en localhost o con HTTPS para activar alertas.";
    return;
  }
  const existing = await swRegistration.pushManager.getSubscription();
  if (existing) {
    await fetch("/api/push/unsubscribe", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ endpoint: existing.endpoint }),
    });
    await existing.unsubscribe();
    await refreshPushUI();
    return;
  }

  const perm = await Notification.requestPermission();
  if (perm !== "granted") {
    pushStatusText.textContent = "Permiso denegado en el navegador. Habilitalo desde el candado de la URL.";
    return;
  }

  const keyRes = await fetch("/api/push/public-key").then((r) => r.json());
  if (!keyRes.enabled || !keyRes.publicKey) {
    pushStatusText.textContent = "Falta pywebpush en el servidor. Ejecutá iniciar.bat para instalarlo.";
    return;
  }

  try {
    const sub = await swRegistration.pushManager.subscribe({
      userVisibleOnly: true,
      applicationServerKey: urlBase64ToUint8Array(keyRes.publicKey),
    });
    await fetch("/api/push/subscribe", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(sub.toJSON()),
    });
    await refreshPushUI();
  } catch (err) {
    pushStatusText.textContent = "No se pudo suscribir: " + err.message;
  }
});

btnTestPush?.addEventListener("click", async () => {
  const perm = await Notification.requestPermission();
  if (perm !== "granted") {
    pushStatusText.textContent = "Primero permití las notificaciones en el navegador.";
    return;
  }
  const res = await fetch("/api/push/test", { method: "POST" }).then((r) => r.json());
  if (res.sent > 0) {
    pushStatusText.textContent = "✅ Notificación push enviada a tu dispositivo.";
  } else if (swRegistration && res.payload) {
    await swRegistration.showNotification(res.payload.title, {
      body: res.payload.body,
      icon: "/static/img/icon-192.png",
      data: { url: res.payload.url },
    });
    pushStatusText.textContent = "✅ Aviso de prueba mostrado (activá notificaciones para avisos automáticos).";
  }
});

initPWA();


// ---------------------------------------------------------------------------
// ESTRUCTURA (ORBAT): Filtro Activo/Reserva + Buscador por indicativo
// ---------------------------------------------------------------------------
const orgFilterBtns = document.querySelectorAll("[data-org-filter]");
const orgSearchInput = document.getElementById("orgSearch");

if (orgFilterBtns.length || orgSearchInput) {
  let activeCatFilter = "all";

  function applyOrgFilters() {
    const query = (orgSearchInput?.value || "").trim().toLowerCase();
    document.querySelectorAll("[data-member-item]").forEach((el) => {
      const cat = el.dataset.cat || "";
      const name = el.dataset.name || "";
      const catOk = activeCatFilter === "all" || cat === activeCatFilter;
      const textOk = !query || name.includes(query);
      el.classList.toggle("is-hidden", !(catOk && textOk));
    });
  }

  orgFilterBtns.forEach((btn) => {
    btn.addEventListener("click", () => {
      orgFilterBtns.forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      activeCatFilter = btn.dataset.orgFilter || "all";
      applyOrgFilters();
    });
  });

  orgSearchInput?.addEventListener("input", applyOrgFilters);
}


// ---------------------------------------------------------------------------
// ANIMACIONES ESTILÍSTICAS AL HACER SCROLL (IntersectionObserver)
// ---------------------------------------------------------------------------
const revealTargets = document.querySelectorAll(
  ".metric-card, .mission-card, .role-card, .server-card, .org-card, .pwa-banner"
);
if ("IntersectionObserver" in window && revealTargets.length) {
  const io = new IntersectionObserver(
    (entries) => {
      entries.forEach((entry) => {
        if (entry.isIntersecting) {
          entry.target.classList.add("is-visible");
          io.unobserve(entry.target);
        }
      });
    },
    { threshold: 0.08, rootMargin: "0px 0px -24px 0px" }
  );
  revealTargets.forEach((el, idx) => {
    el.classList.add("reveal");
    el.style.transitionDelay = `${(idx % 4) * 55}ms`;
    io.observe(el);
  });
}

// Centrar automáticamente el organigrama horizontal al cargar
const orgViewport = document.getElementById("orgViewport");
if (orgViewport && orgViewport.scrollWidth > orgViewport.clientWidth) {
  orgViewport.scrollLeft = Math.floor((orgViewport.scrollWidth - orgViewport.clientWidth) / 2);
}


// ---------------------------------------------------------------------------
// ESTRUCTURA: ZOOM COMPLETO (FIT) + ACERCAR / ALEJAR + DRAG-TO-PAN
// ---------------------------------------------------------------------------
(function initOrgZoom() {
  const viewport = document.getElementById("orgViewport");
  const stage = document.getElementById("orgZoomStage");
  const canvas = document.getElementById("orgChartCanvas");
  const readout = document.getElementById("orgZoomReadout");
  const btnFit = document.getElementById("btnOrgFit");
  const btnIn = document.getElementById("btnOrgZoomIn");
  const btnOut = document.getElementById("btnOrgZoomOut");
  const btnCloseUp = document.getElementById("btnOrgCloseUp");

  if (!viewport || !stage || !canvas) return;

  let currentScale = 1;
  const MIN_SCALE = 0.25;
  const MAX_SCALE = 1.45;

  function applyScale(scale, centerScroll = true) {
    currentScale = Math.max(MIN_SCALE, Math.min(MAX_SCALE, scale));
    const natW = canvas.scrollWidth;
    const natH = canvas.scrollHeight;

    canvas.style.transform = `scale(${currentScale})`;
    stage.style.width = `${Math.ceil(natW * currentScale)}px`;
    stage.style.height = `${Math.ceil(natH * currentScale)}px`;

    if (readout) {
      readout.textContent = `${Math.round(currentScale * 100)}%`;
    }
    if (centerScroll) {
      requestAnimationFrame(() => {
        if (viewport.scrollWidth > viewport.clientWidth) {
          viewport.scrollLeft = Math.floor((viewport.scrollWidth - viewport.clientWidth) / 2);
        } else {
          viewport.scrollLeft = 0;
        }
      });
    }
  }

  function fitAll() {
    const natW = canvas.scrollWidth;
    if (!natW) return;
    const availW = Math.max(280, viewport.clientWidth - 40);
    const fitScale = Math.min(1, availW / natW);
    applyScale(fitScale, true);
  }

  btnFit?.addEventListener("click", fitAll);
  btnIn?.addEventListener("click", () => applyScale(currentScale + 0.15, true));
  btnOut?.addEventListener("click", () => applyScale(currentScale - 0.15, true));
  btnCloseUp?.addEventListener("click", () => applyScale(1.15, true));

  // Click y arrastrar para moverse por el organigrama cuando está con zoom
  let isDown = false;
  let startX = 0;
  let scrollStart = 0;
  viewport.addEventListener("mousedown", (e) => {
    if (e.target.closest("button, a, input")) return;
    isDown = true;
    viewport.classList.add("is-dragging");
    startX = e.pageX - viewport.offsetLeft;
    scrollStart = viewport.scrollLeft;
  });
  window.addEventListener("mouseup", () => {
    isDown = false;
    viewport.classList.remove("is-dragging");
  });
  viewport.addEventListener("mousemove", (e) => {
    if (!isDown) return;
    e.preventDefault();
    const x = e.pageX - viewport.offsetLeft;
    viewport.scrollLeft = scrollStart - (x - startX);
  });

  // Inicializar en zoom completo si el organigrama es más ancho que el viewport
  window.addEventListener("load", () => {
    if (canvas.scrollWidth > viewport.clientWidth) {
      fitAll();
    } else {
      applyScale(1, true);
    }
  });
})();

// ---------------------------------------------------------------------------
// RESUMEN IA DEL BRIEFING (Spotlight inline + Modal para tarjetas)
// ---------------------------------------------------------------------------
async function fetchMissionSummary(missionId) {
  const res = await fetch(`/api/briefing-summary/${missionId}`);
  return res.json();
}

document.querySelectorAll("[data-ai-summary]").forEach((btn) => {
  btn.addEventListener("click", async () => {
    const missionId = btn.dataset.aiSummary;
    const targetId = btn.dataset.aiTarget;
    const box = document.getElementById(targetId);
    if (!missionId || !box) return;

    const textEl = box.querySelector("[data-ai-text]");
    const provEl = box.querySelector("[data-ai-provider]");

    // Si ya está visible y cargado, alternar visibilidad
    if (!box.classList.contains("is-hidden") && box.dataset.loaded === missionId) {
      box.classList.add("is-hidden");
      return;
    }

    box.classList.remove("is-hidden");
    if (textEl) textEl.textContent = "Analizando briefing con IA...";
    if (provEl) provEl.textContent = "";
    btn.disabled = true;

    try {
      const data = await fetchMissionSummary(missionId);
      if (data.ok) {
        if (textEl) textEl.textContent = data.summary;
        if (provEl) provEl.textContent = data.provider || "";
        box.dataset.loaded = missionId;
      } else {
        if (textEl) textEl.textContent = data.error || "No se pudo resumir el briefing.";
      }
    } catch (err) {
      if (textEl) textEl.textContent = "Error al consultar el resumen: " + err.message;
    } finally {
      btn.disabled = false;
    }
  });
});

const aiModal = document.getElementById("aiSummaryModal");
document.getElementById("closeAiModal")?.addEventListener("click", () => aiModal?.close());
aiModal?.addEventListener("click", (e) => {
  if (e.target === aiModal) aiModal.close();
});

document.querySelectorAll("[data-ai-modal]").forEach((btn) => {
  btn.addEventListener("click", async () => {
    const missionId = btn.dataset.aiModal;
    if (!missionId || !aiModal) return;

    const titleEl = document.getElementById("aiModalTitle");
    const textEl = document.getElementById("aiModalText");
    const provEl = document.getElementById("aiModalProvider");

    if (titleEl) titleEl.textContent = "Analizando briefing...";
    if (textEl) textEl.textContent = "Generando resumen táctico en un párrafo...";
    if (provEl) provEl.textContent = "";
    aiModal.showModal();

    try {
      const data = await fetchMissionSummary(missionId);
      if (data.ok) {
        if (titleEl) titleEl.textContent = data.title || "Resumen de misión";
        if (textEl) textEl.textContent = data.summary;
        if (provEl) provEl.textContent = data.provider || "";
      } else {
        if (textEl) textEl.textContent = data.error || "No se pudo resumir el briefing.";
      }
    } catch (err) {
      if (textEl) textEl.textContent = "Error al consultar el resumen: " + err.message;
    }
  });
});


// ---------------------------------------------------------------------------
// ESTRUCTURA: TOGGLE "VER A DISPOSICIÓN DE LA SECCIÓN" (OCULTO POR DEFECTO)
// ---------------------------------------------------------------------------
(function initDisposicionToggle() {
  const btn = document.getElementById("btnToggleDisposicion");
  const dispItems = document.querySelectorAll("[data-disposicion='true']");

  function refreshOrgConnectors() {
    document.querySelectorAll(".org-h-children").forEach((ul) => {
      const items = Array.from(ul.children).filter((el) => el.classList.contains("org-tree-item"));
      const visible = items.filter((el) => !el.classList.contains("is-hidden"));
      items.forEach((el) => el.classList.remove("org-first-vis", "org-last-vis", "org-only-vis"));
      if (visible.length === 1) {
        visible[0].classList.add("org-only-vis");
      } else if (visible.length > 1) {
        visible[0].classList.add("org-first-vis");
        visible[visible.length - 1].classList.add("org-last-vis");
      }
    });
  }

  refreshOrgConnectors();

  function wireToggle(buttonEl, selector) {
    if (!buttonEl) return;
    const targets = document.querySelectorAll(selector);
    let shown = false;
    buttonEl.addEventListener("click", () => {
      shown = !shown;
      buttonEl.classList.toggle("is-on", shown);
      buttonEl.setAttribute("aria-pressed", shown ? "true" : "false");
      targets.forEach((el) => el.classList.toggle("is-hidden", !shown));
      refreshOrgConnectors();
      const btnFit = document.getElementById("btnOrgFit");
      if (btnFit) requestAnimationFrame(() => btnFit.click());
    });
  }

  wireToggle(btn, "[data-disposicion='true']");
  wireToggle(document.getElementById("btnToggleReservaCY"), "[data-reserva-cy='true']");
})();


// ---------------------------------------------------------------------------
// CAMPAÑAS: TRANSICIÓN SUAVE ENTRE FOTOS DE MISIONES AL PASAR EL MOUSE
// ---------------------------------------------------------------------------
(function initCampaignHoverSlideshow() {
  const cards = document.querySelectorAll("[data-campaign-gallery]");
  if (!cards.length) return;

  cards.forEach((card) => {
    let gallery = [];
    try {
      gallery = JSON.parse(card.getAttribute("data-campaign-gallery") || "[]");
    } catch (e) {
      gallery = [];
    }
    if (!Array.isArray(gallery) || gallery.length <= 1) return;

    const imgA = card.querySelector(".campaign-img-a");
    const imgB = card.querySelector(".campaign-img-b");
    const counterEl = card.querySelector("[data-gallery-counter]");
    const captionEl = card.querySelector("[data-gallery-caption]");
    if (!imgA || !imgB) return;

    let currentIdx = 0;
    let showingA = true;
    let startTimer = null;
    let loopTimer = null;
    let preloaded = false;

    function preloadAll() {
      if (preloaded) return;
      preloaded = true;
      gallery.slice(1).forEach((item) => {
        const pre = new Image();
        pre.src = item.url;
      });
    }

    function crossfadeTo(nextIdx) {
      const item = gallery[nextIdx];
      if (!item || !item.url) return;

      const incoming = showingA ? imgB : imgA;
      const outgoing = showingA ? imgA : imgB;

      const applySwap = () => {
        incoming.classList.add("is-active");
        outgoing.classList.remove("is-active");
        showingA = !showingA;
        currentIdx = nextIdx;
        if (counterEl) counterEl.textContent = `${nextIdx + 1} / ${gallery.length}`;
        if (captionEl) captionEl.textContent = item.title || "";
      };

      if (incoming.getAttribute("src") === item.url && incoming.complete) {
        applySwap();
      } else {
        incoming.onload = () => {
          incoming.onload = null;
          applySwap();
        };
        incoming.src = item.url;
      }
    }

    card.addEventListener("mouseenter", () => {
      preloadAll();
      card.classList.add("is-cycling");
      if (captionEl && gallery[currentIdx]?.title) {
        captionEl.textContent = gallery[currentIdx].title;
      }

      clearTimeout(startTimer);
      clearInterval(loopTimer);

      startTimer = setTimeout(() => {
        crossfadeTo((currentIdx + 1) % gallery.length);
        loopTimer = setInterval(() => {
          crossfadeTo((currentIdx + 1) % gallery.length);
        }, 2300);
      }, 500);
    });

    card.addEventListener("mouseleave", () => {
      clearTimeout(startTimer);
      clearInterval(loopTimer);
      startTimer = null;
      loopTimer = null;
      card.classList.remove("is-cycling");

      if (currentIdx !== 0) {
        crossfadeTo(0);
      }
    });
  });
})();


// ---------------------------------------------------------------------------
// MOBILE UX: MENÚ DESPLEGABLE COMPACTO
// ---------------------------------------------------------------------------
(function initMobileDrawer() {
  const btn = document.getElementById("btnMobileMenu");
  const drawer = document.getElementById("mobileNavDrawer");
  const backdrop = document.getElementById("navBackdrop");
  if (!btn || !drawer) return;

  function setOpen(open) {
    btn.classList.toggle("is-open", open);
    drawer.classList.toggle("is-open", open);
    backdrop?.classList.toggle("is-open", open);
    btn.setAttribute("aria-expanded", open ? "true" : "false");
    document.body.style.overflow = open ? "hidden" : "";
  }

  btn.addEventListener("click", () => {
    setOpen(!drawer.classList.contains("is-open"));
  });
  backdrop?.addEventListener("click", () => setOpen(false));
  drawer.querySelectorAll("a, button").forEach((el) => {
    el.addEventListener("click", () => setOpen(false));
  });
  window.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && drawer.classList.contains("is-open")) {
      setOpen(false);
    }
  });
  window.addEventListener("resize", () => {
    if (window.innerWidth > 980 && drawer.classList.contains("is-open")) {
      setOpen(false);
    }
  });
})();

// ---------------------------------------------------------------------------
// ESTRUCTURA MOBILE: PINCH-TO-ZOOM CON DOS DEDOS (COMO UNA IMAGEN)
// ---------------------------------------------------------------------------
(function initOrgPinchZoom() {
  const viewport = document.getElementById("orgViewport");
  const stage = document.getElementById("orgZoomStage");
  const canvas = document.getElementById("orgChartCanvas");
  const readout = document.getElementById("orgZoomReadout");
  if (!viewport || !stage || !canvas) return;

  const MIN_SCALE = 0.22;
  const MAX_SCALE = 1.6;
  let pinchStartDist = 0;
  let pinchStartScale = 1;
  let pinchFocalContentX = 0;
  let pinchFocalContentY = 0;
  let isPinching = false;

  function getCurrentScale() {
    const tr = canvas.style.transform || "";
    const m = tr.match(/scale\(([\d.]+)\)/);
    return m ? parseFloat(m[1]) : 1;
  }

  function setScaleAtPoint(newScale, viewportX, viewportY, contentX, contentY) {
    const clamped = Math.max(MIN_SCALE, Math.min(MAX_SCALE, newScale));
    const natW = canvas.scrollWidth;
    const natH = canvas.scrollHeight;

    canvas.style.transform = `scale(${clamped})`;
    stage.style.width = `${Math.ceil(natW * clamped)}px`;
    stage.style.height = `${Math.ceil(natH * clamped)}px`;
    if (readout) readout.textContent = `${Math.round(clamped * 100)}%`;

    viewport.scrollLeft = Math.max(0, contentX * clamped - viewportX);
    viewport.scrollTop = Math.max(0, contentY * clamped - viewportY);
  }

  function touchDistance(t1, t2) {
    return Math.hypot(t2.clientX - t1.clientX, t2.clientY - t1.clientY);
  }

  viewport.addEventListener(
    "touchstart",
    (e) => {
      if (e.touches.length === 2) {
        isPinching = true;
        canvas.classList.add("is-pinching");
        pinchStartDist = touchDistance(e.touches[0], e.touches[1]);
        pinchStartScale = getCurrentScale();

        const rect = viewport.getBoundingClientRect();
        const midX = (e.touches[0].clientX + e.touches[1].clientX) / 2 - rect.left;
        const midY = (e.touches[0].clientY + e.touches[1].clientY) / 2 - rect.top;
        pinchFocalContentX = (viewport.scrollLeft + midX) / pinchStartScale;
        pinchFocalContentY = (viewport.scrollTop + midY) / pinchStartScale;
      }
    },
    { passive: true }
  );

  viewport.addEventListener(
    "touchmove",
    (e) => {
      if (isPinching && e.touches.length === 2 && pinchStartDist > 0) {
        e.preventDefault();
        const dist = touchDistance(e.touches[0], e.touches[1]);
        const rect = viewport.getBoundingClientRect();
        const midX = (e.touches[0].clientX + e.touches[1].clientX) / 2 - rect.left;
        const midY = (e.touches[0].clientY + e.touches[1].clientY) / 2 - rect.top;
        const nextScale = pinchStartScale * (dist / pinchStartDist);
        setScaleAtPoint(nextScale, midX, midY, pinchFocalContentX, pinchFocalContentY);
      }
    },
    { passive: false }
  );

  viewport.addEventListener("touchend", (e) => {
    if (isPinching && e.touches.length < 2) {
      isPinching = false;
      canvas.classList.remove("is-pinching");
    }
  });
})();
