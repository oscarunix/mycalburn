const THEME_STORAGE_KEY = "mycalburn_theme";

const MEAL_IMAGES = {
  Colazione: "/static/img/meal-colazione.png",
  Spuntini: "/static/img/meal-spuntini.png",
  Pranzo: "/static/img/meal-pranzo.png",
  Cena: "/static/img/meal-cena.png",
};

const RING_CIRCUMFERENCE = 2 * Math.PI * 34;
const MAX_CHAT_SESSION_TURNS = 12;

function getLocalTodayIso() {
  const now = new Date();
  const y = now.getFullYear();
  const m = String(now.getMonth() + 1).padStart(2, "0");
  const d = String(now.getDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

function shiftIsoDate(isoStr, deltaDays) {
  const [y, m, d] = String(isoStr).split("-").map(Number);
  const dt = new Date(y, (m || 1) - 1, (d || 1) + deltaDays);
  return `${dt.getFullYear()}-${String(dt.getMonth() + 1).padStart(2, "0")}-${String(dt.getDate()).padStart(2, "0")}`;
}

const state = {
  user: null,
  sessionId: null,
  sessionDate: null,
  sessionTurns: 0,
  dietaMarkdown: "",
  googleClientId: "",
  gsiInitialized: false,
  theme: "dark",
  selectedMenuDate: getLocalTodayIso(),
};

const el = (id) => document.getElementById(id);

function escapeHtml(text) {
  return String(text)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function formatInline(text) {
  return text
    .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
    .replace(/(^|[^*])\*([^*]+)\*(?!\*)/g, "$1<em>$2</em>")
    .replace(/`([^`]+)`/g, "<code>$1</code>");
}

function renderSafeMarkdown(rawText) {
  const escaped = escapeHtml(rawText || "");
  const lines = escaped.split("\n");
  const out = [];
  let listMode = null;

  const closeList = () => {
    if (listMode) {
      out.push("</ul>");
      listMode = null;
    }
  };

  for (const line of lines) {
    const trimmed = line.trim();
    const checkMatch = trimmed.match(/^[-*]\s+\[([ xX])\]\s+(.+)$/);

    if (checkMatch) {
      if (listMode !== "checklist") {
        closeList();
        out.push('<ul class="checklist">');
        listMode = "checklist";
      }
      const checkedAttr = checkMatch[1].toLowerCase() === "x" ? " checked" : "";
      out.push(
        `<li><label class="md-check"><input type="checkbox"${checkedAttr} /><span>${formatInline(checkMatch[2])}</span></label></li>`
      );
      continue;
    }

    if (trimmed.startsWith("* ") || trimmed.startsWith("- ")) {
      if (listMode !== "ul") {
        closeList();
        out.push("<ul>");
        listMode = "ul";
      }
      out.push(`<li>${formatInline(trimmed.slice(2))}</li>`);
      continue;
    }

    closeList();
    if (!trimmed) {
      continue;
    }
    if (trimmed.startsWith("### ")) {
      out.push(`<h4>${formatInline(trimmed.slice(4))}</h4>`);
    } else if (trimmed.startsWith("## ")) {
      out.push(`<h3>${formatInline(trimmed.slice(3))}</h3>`);
    } else if (trimmed.startsWith("# ")) {
      out.push(`<h3>${formatInline(trimmed.slice(2))}</h3>`);
    } else {
      out.push(`<p>${formatInline(trimmed)}</p>`);
    }
  }

  closeList();
  return out.join("");
}

function getStoredTheme() {
  try {
    const saved = localStorage.getItem(THEME_STORAGE_KEY);
    if (saved === "light" || saved === "dark") {
      return saved;
    }
  } catch {
    // ignore storage errors
  }
  return "dark";
}

function applyTheme(theme, { persist = true, rerenderGoogle = true } = {}) {
  const normalized = theme === "light" ? "light" : "dark";
  state.theme = normalized;
  document.documentElement.dataset.theme = normalized;

  const metaTheme = document.querySelector('meta[name="theme-color"]');
  if (metaTheme) {
    metaTheme.setAttribute("content", normalized === "light" ? "#f3f6fa" : "#080d18");
  }

  document.querySelectorAll(".theme-toggle").forEach((btn) => {
    const label = normalized === "dark" ? "Passa al tema chiaro" : "Passa al tema scuro";
    btn.setAttribute("title", label);
    btn.setAttribute("aria-label", label);
  });

  if (persist) {
    try {
      localStorage.setItem(THEME_STORAGE_KEY, normalized);
    } catch {
      // ignore storage errors
    }
  }

  if (rerenderGoogle && !el("login-view").classList.contains("hidden")) {
    initGoogleButton();
  }
}

async function apiFetch(url, options = {}) {
  const res = await fetch(url, {
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    if (res.status === 401) {
      showLogin();
    }
    throw new Error(data.detail || `Errore HTTP ${res.status}`);
  }
  return data;
}

function updateHeroGreeting(user) {
  const hour = new Date().getHours();
  let prefix = "Buongiorno";
  if (hour >= 13 && hour < 18) {
    prefix = "Buon pomeriggio";
  } else if (hour >= 18 || hour < 5) {
    prefix = "Buonasera";
  }

  const fullName = (user && (user.name || user.email)) || "Atleta";
  const firstName = fullName.split(/[\s@]/)[0];
  const greetingEl = el("hero-greeting");
  if (greetingEl) {
    greetingEl.textContent = `${prefix}, ${firstName}`;
  }

  const dateEl = el("hero-date");
  if (dateEl) {
    const formatted = new Intl.DateTimeFormat("it-IT", {
      weekday: "long",
      day: "numeric",
      month: "long",
      year: "numeric",
    }).format(new Date());
    dateEl.textContent = formatted.charAt(0).toUpperCase() + formatted.slice(1);
  }
}

function showLogin(errorMsg = "") {
  el("app-view").classList.add("hidden");
  el("login-view").classList.remove("hidden");
  const errEl = el("login-error");
  if (errorMsg) {
    errEl.textContent = errorMsg;
    errEl.classList.remove("hidden");
  } else {
    errEl.classList.add("hidden");
  }
  initGoogleButton();
}

function showApp(user) {
  state.user = user;
  el("login-view").classList.add("hidden");
  el("app-view").classList.remove("hidden");
  el("user-name").textContent = user.name || user.email;
  const avatar = el("user-avatar");
  if (user.picture) {
    avatar.src = user.picture;
    avatar.classList.remove("hidden");
  } else {
    avatar.classList.add("hidden");
  }
  updateHeroGreeting(user);
  loadDashboard();
}

function initGoogleButton() {
  const container = el("google-signin-container");
  const missingBox = el("oauth-missing-box");
  if (!state.googleClientId) {
    container.innerHTML = "";
    missingBox.classList.remove("hidden");
    return;
  }
  missingBox.classList.add("hidden");

  if (!window.google || !window.google.accounts || !window.google.accounts.id) {
    setTimeout(initGoogleButton, 250);
    return;
  }

  if (!state.gsiInitialized) {
    window.google.accounts.id.initialize({
      client_id: state.googleClientId,
      callback: handleGoogleCredential,
    });
    state.gsiInitialized = true;
  }
  container.innerHTML = "";
  window.google.accounts.id.renderButton(container, {
    theme: state.theme === "light" ? "outline" : "filled_black",
    size: "large",
    shape: "pill",
    text: "signin_with",
    locale: "it",
  });
}

async function handleGoogleCredential(response) {
  try {
    const data = await apiFetch("/api/auth/google", {
      method: "POST",
      body: JSON.stringify({ credential: response.credential }),
    });
    showApp(data.user);
  } catch (err) {
    showLogin(err.message);
  }
}

function renderWeightChart(pesate) {
  const container = el("weight-chart");
  if (!pesate || pesate.length === 0) {
    container.innerHTML = '<p class="muted">Nessuna pesata registrata.</p>';
    return;
  }

  const ordered = [...pesate].reverse();
  if (ordered.length === 1) {
    container.innerHTML = `<p class="muted">Prima pesata registrata: <strong>${ordered[0].peso_kg} kg</strong> (${escapeHtml(ordered[0].data)}).</p>`;
    return;
  }

  const weights = ordered.map((p) => Number(p.peso_kg));
  const minW = Math.min(...weights) - 0.5;
  const maxW = Math.max(...weights) + 0.5;
  const span = Math.max(maxW - minW, 1);
  const width = 560;
  const height = 160;
  const padLeft = 44;
  const padRight = 18;
  const padY = 18;

  const points = ordered.map((p, idx) => {
    const x = padLeft + (idx / (ordered.length - 1)) * (width - padLeft - padRight);
    const y = padY + ((maxW - Number(p.peso_kg)) / span) * (height - padY * 2);
    return { x: x.toFixed(1), y: y.toFixed(1), peso: p.peso_kg, data: p.data };
  });

  const polyline = points.map((pt) => `${pt.x},${pt.y}`).join(" ");
  const bottomY = (height - padY).toFixed(1);
  const areaPoints = `${points[0].x},${bottomY} ${polyline} ${points[points.length - 1].x},${bottomY}`;

  const gridLines = [0, 0.5, 1]
    .map((ratio) => {
      const y = (padY + ratio * (height - padY * 2)).toFixed(1);
      const val = (maxW - ratio * span).toFixed(1);
      return `
        <line x1="${padLeft}" y1="${y}" x2="${width - padRight}" y2="${y}" stroke="var(--chart-grid)" stroke-width="1" />
        <text x="${padLeft - 6}" y="${Number(y) + 3}" text-anchor="end" fill="var(--muted)" font-size="10">${val}</text>
      `;
    })
    .join("");

  const dots = points
    .map(
      (pt) =>
        `<circle cx="${pt.x}" cy="${pt.y}" r="4.2" fill="var(--accent)" stroke="var(--surface)" stroke-width="1.8"><title>${escapeHtml(pt.data)}: ${pt.peso} kg</title></circle>`
    )
    .join("");

  container.innerHTML = `
    <svg viewBox="0 0 ${width} ${height}" preserveAspectRatio="none" aria-label="Grafico peso">
      <defs>
        <linearGradient id="weightAreaGrad" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="var(--accent)" stop-opacity="0.28" />
          <stop offset="100%" stop-color="var(--accent)" stop-opacity="0.0" />
        </linearGradient>
      </defs>
      ${gridLines}
      <polygon fill="url(#weightAreaGrad)" points="${areaPoints}" />
      <polyline fill="none" stroke="var(--accent)" stroke-width="2.5" stroke-linejoin="round" stroke-linecap="round" points="${polyline}" />
      ${dots}
    </svg>
  `;
}

function updateTodayHeroAndKpi(menuOggi) {
  const heroActivity = el("hero-activity-badge");
  const heroKcal = el("hero-kcal-pill");
  if (!menuOggi) {
    el("kpi-kcal").textContent = "--";
    el("kpi-prot").textContent = "Menu non trovato";
    if (heroActivity) heroActivity.textContent = "Menu non trovato";
    if (heroKcal) heroKcal.textContent = "-- kcal";
    return;
  }
  const cleanActivity = menuOggi.attivita.replace(/\*\*/g, "").trim();
  el("kpi-kcal").textContent = `${menuOggi.kcal} kcal`;
  el("kpi-prot").textContent = `${menuOggi.proteine} g prot · ${cleanActivity}`;
  if (heroActivity) {
    heroActivity.textContent = `${menuOggi.giorno} ${menuOggi.data} · ${cleanActivity}`;
  }
  if (heroKcal) {
    heroKcal.textContent = `${menuOggi.kcal} kcal`;
  }
}

function formatMenuHeading(isoDate, menuData) {
  const todayIso = getLocalTodayIso();
  if (isoDate === todayIso) return "Menu di Oggi";
  if (isoDate === shiftIsoDate(todayIso, -1)) return "Menu di Ieri";
  if (isoDate === shiftIsoDate(todayIso, 1)) return "Menu di Domani";
  if (menuData && menuData.data) return `Menu del ${menuData.data}`;
  return `Menu del ${isoDate}`;
}

function renderMenuDay({ data: isoDate, is_today: isToday, is_future: isFuture, menu: menuDay, pasti: pastiData, dieta_error: dietaError }) {
  const box = el("today-menu-box");
  const heading = el("menu-heading");
  const dayBadge = el("menu-day-badge");
  const progressBadge = el("menu-progress-badge");
  const todayBtn = el("menu-today-btn");

  state.selectedMenuDate = isoDate || getLocalTodayIso();
  if (heading) heading.textContent = formatMenuHeading(state.selectedMenuDate, menuDay);
  if (todayBtn) todayBtn.classList.toggle("is-current-day", Boolean(isToday));

  if (!menuDay) {
    if (dayBadge) dayBadge.classList.add("hidden");
    if (progressBadge) progressBadge.classList.add("hidden");
    if (isFuture) {
      box.innerHTML = `
        <div class="menu-empty-cta">
          <p class="muted">${escapeHtml(dietaError || `Il giorno ${state.selectedMenuDate} non è ancora coperto dal piano alimentare.`)}</p>
          <button type="button" id="generate-from-date-btn" class="btn btn-primary btn-sm">Genera +7 giorni dal ${escapeHtml(state.selectedMenuDate)}</button>
        </div>
      `;
      const genBtn = el("generate-from-date-btn");
      if (genBtn) {
        const targetDate = state.selectedMenuDate;
        genBtn.addEventListener("click", () => {
          switchMobilePanel("chat");
          sendChatMessage(
            `Estendi il mio piano alimentare aggiungendo 7 nuovi giorni consecutivi a partire dal ${targetDate}, tenendo conto delle regole pratiche (senza lattosio), del mio andamento peso e degli allenamenti recenti.`
          );
        });
      }
      return;
    }
    box.innerHTML = `<p class="muted">${escapeHtml(dietaError || `Menu per il giorno ${state.selectedMenuDate} non trovato nella tabella.`)}</p>`;
    return;
  }

  const cleanActivity = menuDay.attivita.replace(/\*\*/g, "").trim();
  if (dayBadge) {
    dayBadge.textContent = `${menuDay.giorno} ${menuDay.data} · ${menuDay.kcal} kcal · ${cleanActivity}`;
    dayBadge.classList.remove("hidden");
  }
  if (progressBadge) {
    if (isFuture) {
      progressBadge.classList.add("hidden");
    } else {
      const completati = Number((pastiData && pastiData.completati) || 0);
      const totale = Number((pastiData && pastiData.totale_pasti) || 4);
      progressBadge.textContent = `${completati}/${totale} completati`;
      progressBadge.classList.remove("hidden");
    }
  }

  const perPasto = (pastiData && pastiData.per_pasto) || {};
  const meals = [
    ["colazione", "Colazione", menuDay.colazione],
    ["spuntini", "Spuntini", menuDay.spuntini],
    ["pranzo", "Pranzo", menuDay.pranzo],
    ["cena", "Cena", menuDay.cena],
  ];
  box.innerHTML = meals
    .map(([key, label, desc]) => {
      const imgUrl = MEAL_IMAGES[label] || MEAL_IMAGES.Pranzo;
      const log = !isFuture ? perPasto[key] || null : null;
      const stato = log ? String(log.stato || "") : "";
      const isDone = stato === "fatto";
      const isReplaced = stato === "sostituito";
      const cardClass = isDone ? "is-done" : isReplaced ? "is-replaced" : "";
      const statusBadge = isDone
        ? '<span class="menu-status-pill is-done">✓ Fatto</span>'
        : isReplaced
          ? '<span class="menu-status-pill is-replaced">✎ Sostituito</span>'
          : "";
      const eatenHtml =
        isReplaced && log.consumato
          ? `<div class="menu-eaten-note"><strong>Mangiato:</strong> ${escapeHtml(log.consumato)}</div>`
          : "";
      const actionsHtml = isFuture
        ? `
            <div class="menu-item-actions">
              <button type="button" class="btn-meal-plan btn-meal-swap" data-pasto="${key}">⇄ Modifica piano</button>
            </div>
            <form class="meal-swap-form hidden" data-pasto="${key}">
              <input type="text" class="meal-swap-input" required minlength="3" placeholder="Come vorresti modificare questo pasto?" />
              <div class="meal-swap-actions">
                <button type="submit" class="btn btn-primary btn-xs">Salva diretto (0 AI)</button>
                <button type="button" class="btn btn-secondary btn-xs btn-swap-ai">Chiedi all'AI</button>
              </div>
            </form>
          `
        : `
            <div class="menu-item-actions">
              <button type="button" class="btn-meal-done ${isDone ? "active" : ""}" data-pasto="${key}" data-done="${isDone ? "true" : "false"}">${isDone ? "✓ Fatto" : "Segna fatto"}</button>
              <button type="button" class="btn-meal-swap" data-pasto="${key}">✎ Cambiato</button>
            </div>
            <form class="meal-swap-form hidden" data-pasto="${key}">
              <input type="text" class="meal-swap-input" required minlength="3" placeholder="Cosa hai mangiato davvero?" />
              <div class="meal-swap-actions">
                <button type="submit" class="btn btn-primary btn-xs">Salva &amp; Ribilancia AI</button>
                <button type="button" class="btn btn-secondary btn-xs btn-swap-direct-log">Solo registra (0 AI)</button>
              </div>
            </form>
          `;
      return `
        <article class="menu-item ${cardClass}" data-pasto-key="${key}">
          <div class="menu-thumb-wrap">
            <img class="menu-thumb" src="${imgUrl}" alt="${escapeHtml(label)}" loading="lazy" />
            <span class="menu-meal-badge">${escapeHtml(label)}</span>
            ${statusBadge}
          </div>
          <div class="menu-item-body">
            <span class="menu-meal-desc">${formatInline(escapeHtml(desc))}</span>
            ${eatenHtml}
            ${actionsHtml}
          </div>
        </article>
      `;
    })
    .join("");

  box.querySelectorAll(".btn-meal-done").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const pastoKey = btn.dataset.pasto;
      const alreadyDone = btn.dataset.done === "true";
      const previstoMap = {
        colazione: menuDay.colazione,
        spuntini: menuDay.spuntini,
        pranzo: menuDay.pranzo,
        cena: menuDay.cena,
      };
      btn.disabled = true;
      try {
        if (alreadyDone) {
          await apiFetch(
            `/api/pasti/${encodeURIComponent(pastoKey)}?data=${encodeURIComponent(state.selectedMenuDate)}`,
            { method: "DELETE" }
          );
        } else {
          await apiFetch("/api/pasti", {
            method: "POST",
            body: JSON.stringify({
              pasto: pastoKey,
              stato: "fatto",
              data: state.selectedMenuDate,
              previsto: previstoMap[pastoKey] || "",
            }),
          });
        }
        await loadMenuForDate(state.selectedMenuDate);
      } catch (err) {
        console.error("Errore aggiornamento pasto:", err);
      } finally {
        btn.disabled = false;
      }
    });
  });

  box.querySelectorAll(".btn-meal-swap").forEach((btn) => {
    btn.addEventListener("click", () => {
      const card = btn.closest(".menu-item");
      const form = card ? card.querySelector(".meal-swap-form") : null;
      if (!form) return;
      form.classList.toggle("hidden");
      if (!form.classList.contains("hidden")) {
        const inp = form.querySelector(".meal-swap-input");
        if (inp) inp.focus();
      }
    });
  });

  box.querySelectorAll(".meal-swap-form").forEach((form) => {
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const pastoKey = form.dataset.pasto;
      const inp = form.querySelector(".meal-swap-input");
      const textVal = inp ? inp.value.trim() : "";
      if (textVal.length < 3) return;
      if (isFuture) {
        const submitBtn = form.querySelector('button[type="submit"]');
        if (submitBtn) submitBtn.disabled = true;
        try {
          await apiFetch("/api/menu/pasto", {
            method: "PATCH",
            body: JSON.stringify({
              data: state.selectedMenuDate,
              pasto: pastoKey,
              nuovo_testo: textVal,
            }),
          });
          form.classList.add("hidden");
          if (inp) inp.value = "";
          await loadMenuForDate(state.selectedMenuDate);
          await loadDashboard(true);
        } catch (err) {
          alert(err.message || "Errore durante l'aggiornamento diretto del pasto.");
        } finally {
          if (submitBtn) submitBtn.disabled = false;
        }
        return;
      }
      form.classList.add("hidden");
      if (inp) inp.value = "";
      switchMobilePanel("chat");
      await sendChatMessage(
        `Il giorno ${state.selectedMenuDate} a ${pastoKey} ho mangiato "${textVal}" invece del pasto previsto. Registra il pasto cambiato su Firestore e ribilancia automaticamente il pasto successivo salvandolo nel menu.`
      );
    });
  });

  box.querySelectorAll(".btn-swap-ai").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const form = btn.closest(".meal-swap-form");
      if (!form) return;
      const pastoKey = form.dataset.pasto;
      const inp = form.querySelector(".meal-swap-input");
      const textVal = inp ? inp.value.trim() : "";
      if (textVal.length < 3) {
        if (inp) inp.reportValidity();
        return;
      }
      form.classList.add("hidden");
      if (inp) inp.value = "";
      switchMobilePanel("chat");
      await sendChatMessage(
        `Per il giorno ${state.selectedMenuDate} vorrei aggiornare il pasto ${pastoKey} del piano con questa modifica: "${textVal}". Applica la variazione rispettando il target calorico della giornata.`
      );
    });
  });

  box.querySelectorAll(".btn-swap-direct-log").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const form = btn.closest(".meal-swap-form");
      if (!form) return;
      const pastoKey = form.dataset.pasto;
      const inp = form.querySelector(".meal-swap-input");
      const textVal = inp ? inp.value.trim() : "";
      if (textVal.length < 3) {
        if (inp) inp.reportValidity();
        return;
      }
      const previstoMap = {
        colazione: menuDay.colazione,
        spuntini: menuDay.spuntini,
        pranzo: menuDay.pranzo,
        cena: menuDay.cena,
      };
      btn.disabled = true;
      try {
        await apiFetch("/api/pasti", {
          method: "POST",
          body: JSON.stringify({
            pasto: pastoKey,
            stato: "sostituito",
            consumato: textVal,
            previsto: previstoMap[pastoKey] || "",
            data: state.selectedMenuDate,
          }),
        });
        form.classList.add("hidden");
        if (inp) inp.value = "";
        await loadMenuForDate(state.selectedMenuDate);
      } catch (err) {
        alert(err.message || "Errore durante la registrazione del pasto.");
      } finally {
        btn.disabled = false;
      }
    });
  });
}

async function loadMenuForDate(isoDate) {
  try {
    const data = await apiFetch(`/api/menu?data=${encodeURIComponent(isoDate)}`);
    renderMenuDay(data);
  } catch (err) {
    console.error("Errore caricamento menu giorno:", err);
  }
}

function renderWorkouts(allenamenti) {
  const list = el("workouts-list");
  if (!allenamenti || allenamenti.length === 0) {
    list.innerHTML = '<li class="muted">Nessun allenamento registrato.</li>';
    return;
  }
  const todayIso = getLocalTodayIso();
  list.innerHTML = allenamenti
    .slice(0, 8)
    .map((item) => {
      const kcal = item.calorie_stimate ? ` · ${item.calorie_stimate} kcal` : "";
      const note = item.note ? ` · ${escapeHtml(item.note)}` : "";
      const isToday = String(item.data || "") === todayIso;
      const adaptBtn = isToday
        ? `<button type="button" class="btn btn-secondary btn-xs btn-adapt-menu" data-tipo="${escapeHtml(item.tipo)}" data-durata="${item.durata_min}" data-kcal="${item.calorie_stimate || ""}">Adegua menu</button>`
        : "";
      const deleteBtn = item.id
        ? `<button type="button" class="btn-delete-workout" data-id="${escapeHtml(item.id)}" data-label="${escapeHtml(item.tipo)} (${escapeHtml(item.data)})" title="Elimina allenamento" aria-label="Elimina allenamento">✕</button>`
        : "";
      return `
        <li class="workout-row">
          <div>
            <strong>${escapeHtml(item.tipo)}</strong>
            <div class="workout-meta">${escapeHtml(item.data)}${note}</div>
          </div>
          <div class="workout-right">
            <span class="workout-stats">${item.durata_min} min${kcal}</span>
            ${adaptBtn}
            ${deleteBtn}
          </div>
        </li>
      `;
    })
    .join("");

  list.querySelectorAll(".btn-adapt-menu").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tipo = btn.dataset.tipo || "allenamento";
      const durata = btn.dataset.durata || "";
      const kcal = btn.dataset.kcal ? ` (${btn.dataset.kcal} kcal)` : "";
      switchMobilePanel("chat");
      sendChatMessage(
        `L'allenamento di oggi (${todayIso}, "${tipo}" · ${durata} min${kcal}) è già registrato su Firestore. Non registrarlo di nuovo: aggiorna solo target/attività della giornata in dieta e ribilancia automaticamente i pasti che non ho ancora consumato.`
      );
    });
  });

  list.querySelectorAll(".btn-delete-workout").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const workoutId = btn.dataset.id;
      const workoutLabel = btn.dataset.label || "questo allenamento";
      if (!workoutId || !window.confirm(`Vuoi eliminare ${workoutLabel}?`)) {
        return;
      }
      btn.disabled = true;
      try {
        await apiFetch(`/api/allenamenti/${encodeURIComponent(workoutId)}`, {
          method: "DELETE",
        });
        await loadDashboard();
      } catch (err) {
        alert(err.message || "Errore durante l'eliminazione dell'allenamento.");
        btn.disabled = false;
      }
    });
  });
}

function renderStravaControls(stravaInfo) {
  const container = el("strava-controls");
  if (!container) return;
  if (!stravaInfo || !stravaInfo.configured) {
    container.innerHTML = "";
    return;
  }
  if (!stravaInfo.connected) {
    container.innerHTML =
      '<a href="/api/strava/connect" class="btn btn-strava btn-xs">Connetti Strava</a>';
    return;
  }
  const athleteLabel = stravaInfo.athlete_name
    ? `Strava · ${escapeHtml(stravaInfo.athlete_name)}`
    : "Strava connesso";
  container.innerHTML = `
    <span class="strava-badge">${athleteLabel}</span>
    <button id="strava-sync-btn" type="button" class="btn btn-secondary btn-xs">Sincronizza</button>
  `;
  const syncBtn = el("strava-sync-btn");
  if (syncBtn) {
    syncBtn.addEventListener("click", async () => {
      syncBtn.disabled = true;
      try {
        const res = await apiFetch("/api/strava/sync", { method: "POST" });
        setFeedback(
          "strava-feedback",
          `Sincronizzazione Strava completata: ${res.imported || 0} nuove attività importate.`
        );
        await loadDashboard();
      } catch (err) {
        setFeedback("strava-feedback", err.message, true);
      } finally {
        syncBtn.disabled = false;
      }
    });
  }
}

function updateHeroHydrationRing(pct) {
  const ringFill = el("hero-ring-fill");
  const ringPct = el("hero-ring-pct");
  if (ringFill) {
    const offset = RING_CIRCUMFERENCE * (1 - Math.max(0, Math.min(100, pct)) / 100);
    ringFill.style.strokeDasharray = `${RING_CIRCUMFERENCE.toFixed(2)}`;
    ringFill.style.strokeDashoffset = `${offset.toFixed(2)}`;
  }
  if (ringPct) {
    ringPct.textContent = `${pct}%`;
  }
}

async function loadDashboard(forceFresh = false) {
  try {
    const data = await apiFetch(forceFresh ? "/api/dashboard?fresh=1" : "/api/dashboard");
    state.dietaMarkdown = data.dieta_markdown || "";

    const kpi = data.kpi || {};
    const weightText =
      kpi.latest_weight !== null && kpi.latest_weight !== undefined
        ? `${kpi.latest_weight} kg`
        : "--";
    el("kpi-weight").textContent = weightText;
    el("kpi-weight-date").textContent = kpi.latest_weight_date || "Nessuna pesata";
    const heroWeight = el("hero-weight-pill");
    if (heroWeight) {
      heroWeight.textContent = weightText === "--" ? "-- kg" : weightText;
    }

    const deltaEl = el("kpi-weight-delta");
    if (kpi.weight_delta !== null && kpi.weight_delta !== undefined) {
      const sign = kpi.weight_delta > 0 ? "+" : "";
      deltaEl.textContent = `${sign}${kpi.weight_delta} kg`;
      deltaEl.className = `kpi-delta ${kpi.weight_delta <= 0 ? "down" : "up"}`;
    } else {
      deltaEl.textContent = "";
    }

    el("kpi-week-min").textContent = `${kpi.week_minutes || 0} min`;
    el("kpi-week-sessions").textContent = `${kpi.week_sessions || 0} sessioni negli ultimi 7 gg`;

    const hydMl = Number(kpi.hydration_ml || 0);
    const hydTargetMl = Number(kpi.hydration_target_ml || 2500);
    const hydL = (hydMl / 1000).toFixed(2).replace(".", ",");
    const hydTargetL = (hydTargetMl / 1000).toFixed(1).replace(".", ",");
    el("kpi-hydration").textContent = `${hydL} / ${hydTargetL} L`;
    const pct = Math.min(100, Math.round((hydMl / Math.max(hydTargetMl, 1)) * 100));
    el("kpi-hydration-fill").style.width = `${pct}%`;
    updateHeroHydrationRing(pct);

    const perTipo = (data.idratazione && data.idratazione.per_tipo) || {};
    const breakdown = Object.entries(perTipo)
      .map(([tipo, ml]) => `${tipo}: ${ml} ml`)
      .join(" · ");
    el("kpi-hydration-sub").textContent = breakdown || "Nessun liquido registrato oggi";

    renderWeightChart(data.pesate || []);
    updateTodayHeroAndKpi(data.menu_oggi);
    const todayIso = getLocalTodayIso();
    if (!state.selectedMenuDate || state.selectedMenuDate === todayIso) {
      renderMenuDay({
        data: todayIso,
        is_today: true,
        is_past: false,
        is_future: false,
        menu: data.menu_oggi,
        pasti: data.pasti,
        dieta_error: data.dieta_error,
      });
    } else {
      await loadMenuForDate(state.selectedMenuDate);
    }
    renderWorkouts(data.allenamenti || []);
    renderStravaControls(data.strava);
    renderPlanExpiryBanner(data.copertura_piano);
  } catch (err) {
    console.error("Errore dashboard:", err);
  }
}

function renderPlanExpiryBanner(copertura) {
  const banner = el("plan-expiry-banner");
  if (!banner) return;
  if (!copertura || (!copertura.in_scadenza && !copertura.scaduto && copertura.totale_giorni > 0)) {
    banner.classList.add("hidden");
    banner.classList.remove("is-expired");
    banner.innerHTML = "";
    return;
  }

  let msgHtml = "";
  const isExpired = Boolean(copertura.scaduto || copertura.totale_giorni === 0);
  if (copertura.totale_giorni === 0) {
    msgHtml = "<strong>Piano vuoto:</strong> nessun giorno trovato nella tabella del menu.";
  } else if (copertura.scaduto) {
    msgHtml = `<strong>Piano scaduto:</strong> l'ultimo giorno coperto era il ${escapeHtml(copertura.ultima_data)}.`;
  } else if (Number(copertura.giorni_rimanenti) === 0) {
    msgHtml = `<strong>Ultimo giorno del piano:</strong> copertura fino ad oggi (${escapeHtml(copertura.ultima_data)}).`;
  } else {
    const ggLabel = Number(copertura.giorni_rimanenti) === 1 ? "giorno" : "giorni";
    msgHtml = `<strong>Piano in scadenza:</strong> restano ${escapeHtml(copertura.giorni_rimanenti)} ${ggLabel} (fino al ${escapeHtml(copertura.ultima_data)}).`;
  }

  const nextStart = copertura.prossima_data_consigliata || getLocalTodayIso();
  banner.classList.toggle("is-expired", isExpired);
  banner.innerHTML = `
    <div class="plan-banner-text">${msgHtml}</div>
    <button type="button" id="extend-plan-btn" class="btn btn-primary btn-xs">Genera +7 giorni</button>
  `;
  banner.classList.remove("hidden");

  const extendBtn = el("extend-plan-btn");
  if (extendBtn) {
    extendBtn.addEventListener("click", () => {
      switchMobilePanel("chat");
      sendChatMessage(
        `Estendi il mio piano alimentare aggiungendo 7 nuovi giorni consecutivi a partire dal ${nextStart}, tenendo conto delle regole pratiche (senza lattosio), del mio andamento peso e degli allenamenti.`
      );
    });
  }
}

function isShoppingChecklist(author, rawText) {
  if (author === "shopping_agent") {
    return true;
  }
  const matches = (rawText || "").match(/^\s*[-*]\s+\[[ xX]\]\s+/gm);
  return Array.isArray(matches) && matches.length >= 2;
}

function stripInlineMarkdown(line) {
  return String(line || "")
    .replace(/\*\*(.+?)\*\*/g, "$1")
    .replace(/(^|[^*])\*([^*]+)\*(?!\*)/g, "$1$2")
    .replace(/`([^`]+)`/g, "$1")
    .trim();
}

function extractKeepChecklistText(rawText, msgEl) {
  if (msgEl) {
    const checks = Array.from(msgEl.querySelectorAll(".md-check"));
    if (checks.length > 0) {
      const unchecked = checks
        .filter((lbl) => {
          const box = lbl.querySelector('input[type="checkbox"]');
          return box && !box.checked;
        })
        .map((lbl) => {
          const span = lbl.querySelector("span");
          return span ? span.textContent.trim() : "";
        })
        .filter(Boolean);
      const selected =
        unchecked.length > 0
          ? unchecked
          : checks
              .map((lbl) => {
                const span = lbl.querySelector("span");
                return span ? span.textContent.trim() : "";
              })
              .filter(Boolean);
      if (selected.length > 0) {
        return selected.join("\n");
      }
    }
  }

  const lines = String(rawText || "").split("\n");
  const bulletItems = [];
  const fallbackLines = [];
  for (const line of lines) {
    const trimmed = line.trim();
    if (!trimmed) continue;
    const checkMatch = trimmed.match(/^[-*]\s+\[[ xX]\]\s+(.+)$/);
    if (checkMatch) {
      bulletItems.push(stripInlineMarkdown(checkMatch[1]));
      continue;
    }
    if (trimmed.startsWith("- ") || trimmed.startsWith("* ")) {
      bulletItems.push(stripInlineMarkdown(trimmed.slice(2)));
      continue;
    }
    if (!trimmed.startsWith("#")) {
      fallbackLines.push(stripInlineMarkdown(trimmed));
    }
  }
  const finalItems = bulletItems.length > 0 ? bulletItems : fallbackLines;
  return finalItems.join("\n");
}

async function copyTextToClipboard(text) {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.setAttribute("readonly", "");
  ta.style.position = "fixed";
  ta.style.left = "-9999px";
  document.body.appendChild(ta);
  ta.select();
  document.execCommand("copy");
  ta.remove();
}

function appendChatMessage(role, text, author = "", toolsUsed = [], isPending = false) {
  const container = el("chat-messages");
  const msg = document.createElement("div");
  msg.className = `msg ${role === "user" ? "msg-user" : "msg-assistant"}`;

  if (role !== "user") {
    const meta = document.createElement("div");
    meta.className = "msg-meta";
    if (author) {
      const tag = document.createElement("span");
      tag.className = "agent-tag";
      tag.textContent = author;
      meta.appendChild(tag);
    }
    for (const toolName of toolsUsed) {
      const pill = document.createElement("span");
      pill.className = "tool-tag";
      pill.textContent = toolName;
      meta.appendChild(pill);
    }
    msg.appendChild(meta);
  }

  const body = document.createElement("div");
  body.className = "msg-body";
  if (isPending) {
    body.innerHTML =
      '<span class="typing-dots"><span></span><span></span><span></span> Elaborazione in corso...</span>';
  } else if (role === "user") {
    body.textContent = text;
  } else {
    body.innerHTML = renderSafeMarkdown(text);
  }
  msg.appendChild(body);

  if (role !== "user" && !isPending && isShoppingChecklist(author, text)) {
    const actions = document.createElement("div");
    actions.className = "msg-actions";

    const sendKeepBtn = document.createElement("button");
    sendKeepBtn.type = "button";
    sendKeepBtn.className = "btn btn-xs btn-keep";
    sendKeepBtn.innerHTML =
      '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path><polyline points="14 2 14 8 20 8"></polyline><line x1="9" y1="15" x2="15" y2="15"></line></svg><span>Invia a Keep</span>';
    sendKeepBtn.addEventListener("click", async () => {
      const keepText = extractKeepChecklistText(text, msg);
      if (!keepText) return;
      const labelSpan = sendKeepBtn.querySelector("span");
      const original = labelSpan.textContent;
      if (navigator.share) {
        try {
          await navigator.share({ title: "Lista Spesa MyCalBurn", text: keepText });
          return;
        } catch (err) {
          if (err && err.name === "AbortError") {
            return;
          }
        }
      }
      try {
        await copyTextToClipboard(keepText);
        labelSpan.textContent = "Copiata! Apro Keep...";
        window.open("https://keep.google.com/", "_blank", "noopener,noreferrer");
        setTimeout(() => {
          labelSpan.textContent = original;
        }, 2500);
      } catch (err) {
        console.error("Errore copia Keep:", err);
      }
    });

    const copyKeepBtn = document.createElement("button");
    copyKeepBtn.type = "button";
    copyKeepBtn.className = "btn btn-xs btn-keep-copy";
    copyKeepBtn.textContent = "Copia per Keep";
    copyKeepBtn.addEventListener("click", async () => {
      const keepText = extractKeepChecklistText(text, msg);
      if (!keepText) return;
      const original = copyKeepBtn.textContent;
      try {
        await copyTextToClipboard(keepText);
        copyKeepBtn.textContent = "Copiata!";
        setTimeout(() => {
          copyKeepBtn.textContent = original;
        }, 2000);
      } catch (err) {
        console.error("Errore copia checklist:", err);
      }
    });

    actions.appendChild(sendKeepBtn);
    actions.appendChild(copyKeepBtn);
    msg.appendChild(actions);
  }

  container.appendChild(msg);
  container.scrollTop = container.scrollHeight;
  return msg;
}

async function sendChatMessage(message) {
  const trimmed = message.trim();
  if (!trimmed) return;

  const sendBtn = el("chat-send-btn");
  const input = el("chat-input");
  appendChatMessage("user", trimmed);
  input.value = "";
  sendBtn.disabled = true;

  const todayIso = getLocalTodayIso();
  const shouldRotate =
    Boolean(state.sessionId) &&
    (state.sessionDate !== todayIso || state.sessionTurns >= MAX_CHAT_SESSION_TURNS);
  if (shouldRotate) {
    state.sessionId = null;
    state.sessionTurns = 0;
  }
  const previousSessionId = state.sessionId;

  const pending = appendChatMessage("assistant", "", "mycalburn_orchestrator", [], true);
  try {
    const data = await apiFetch("/api/chat", {
      method: "POST",
      body: JSON.stringify({ message: trimmed, session_id: state.sessionId }),
    });
    state.sessionId = data.session_id;
    state.sessionDate = todayIso;
    state.sessionTurns =
      previousSessionId && previousSessionId === data.session_id ? state.sessionTurns + 1 : 1;
    el("session-badge").textContent = `Sessione ${data.session_id.slice(0, 8)}...`;
    pending.remove();
    appendChatMessage(
      "assistant",
      data.reply || "(Nessuna risposta)",
      data.author || "mycalburn_orchestrator",
      data.tools_used || []
    );
    if (data.refresh_dashboard) {
      loadDashboard(true);
    }
  } catch (err) {
    pending.remove();
    appendChatMessage("assistant", `Errore: ${err.message}`, "sistema");
  } finally {
    sendBtn.disabled = false;
    input.focus();
  }
}

function setFeedback(id, text, isError = false) {
  const node = el(id);
  node.textContent = text;
  node.className = `feedback-text ${isError ? "error" : ""}`;
  node.classList.remove("hidden");
}

function switchLogTab(targetTab) {
  document.querySelectorAll(".log-tab-btn").forEach((btn) => {
    const active = btn.dataset.logTab === targetTab;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-selected", active ? "true" : "false");
  });
  ["pesata", "allenamento", "liquidi"].forEach((tab) => {
    const panel = el(`log-tab-${tab}`);
    if (panel) {
      panel.classList.toggle("hidden", tab !== targetTab);
      panel.classList.toggle("active", tab === targetTab);
    }
  });
}

function switchMobilePanel(target) {
  document.querySelectorAll(".tab-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === target);
  });
  el("panel-dashboard").classList.toggle("active", target === "dashboard");
  el("panel-chat").classList.toggle("active", target === "chat");
}

function openDietModal() {
  el("diet-full-content").textContent = state.dietaMarkdown || "Dieta non disponibile.";
  el("diet-modal").classList.remove("hidden");
}

function bindEvents() {
  document.querySelectorAll(".theme-toggle").forEach((btn) => {
    btn.addEventListener("click", () => {
      const next = state.theme === "dark" ? "light" : "dark";
      applyTheme(next);
    });
  });

  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      switchMobilePanel(btn.dataset.tab);
    });
  });

  document.querySelectorAll(".log-tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      switchLogTab(btn.dataset.logTab);
    });
  });

  el("refresh-dashboard-btn").addEventListener("click", () => loadDashboard(true));

  const prevDayBtn = el("menu-prev-day-btn");
  if (prevDayBtn) {
    prevDayBtn.addEventListener("click", () => {
      loadMenuForDate(shiftIsoDate(state.selectedMenuDate || getLocalTodayIso(), -1));
    });
  }
  const todayMenuBtn = el("menu-today-btn");
  if (todayMenuBtn) {
    todayMenuBtn.addEventListener("click", () => {
      loadMenuForDate(getLocalTodayIso());
    });
  }
  const nextDayBtn = el("menu-next-day-btn");
  if (nextDayBtn) {
    nextDayBtn.addEventListener("click", () => {
      loadMenuForDate(shiftIsoDate(state.selectedMenuDate || getLocalTodayIso(), 1));
    });
  }

  el("new-session-btn").addEventListener("click", () => {
    state.sessionId = null;
    state.sessionDate = null;
    state.sessionTurns = 0;
    el("session-badge").textContent = "Nuova sessione";
    el("chat-messages").innerHTML = "";
    appendChatMessage(
      "assistant",
      "Nuova sessione avviata. La memoria a lungo termine rimane attiva su Vertex AI Memory Bank!",
      "mycalburn_orchestrator"
    );
  });

  el("logout-btn").addEventListener("click", async () => {
    await apiFetch("/api/auth/logout", { method: "POST" });
    state.user = null;
    state.sessionId = null;
    state.sessionDate = null;
    state.sessionTurns = 0;
    showLogin();
  });

  el("chat-form").addEventListener("submit", (e) => {
    e.preventDefault();
    sendChatMessage(el("chat-input").value);
  });

  el("chat-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendChatMessage(el("chat-input").value);
    }
  });

  document.querySelectorAll(".chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      sendChatMessage(chip.dataset.prompt || chip.textContent);
    });
  });

  const heroDietBtn = el("hero-open-diet-btn");
  if (heroDietBtn) {
    heroDietBtn.addEventListener("click", openDietModal);
  }
  const footerDietBtn = el("footer-open-diet-btn");
  if (footerDietBtn) {
    footerDietBtn.addEventListener("click", openDietModal);
  }
  const heroCoachBtn = el("hero-ask-coach-btn");
  if (heroCoachBtn) {
    heroCoachBtn.addEventListener("click", () => {
      switchMobilePanel("chat");
      sendChatMessage(
        "Analizza l'andamento del mio peso e il carico degli ultimi allenamenti e proponimi le prossime due sessioni."
      );
    });
  }

  el("pesata-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const payload = {
        peso_kg: Number(el("pesata-kg").value),
        data: el("pesata-data").value || null,
        note: el("pesata-note").value || "",
      };
      const res = await apiFetch("/api/pesate", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      setFeedback("pesata-feedback", `Salvata pesata ${res.peso_kg} kg (${res.data}).`);
      el("pesata-form").reset();
      loadDashboard();
    } catch (err) {
      setFeedback("pesata-feedback", err.message, true);
    }
  });

  el("allenamento-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const kcalRaw = el("all-kcal").value;
      const payload = {
        tipo: el("all-tipo").value,
        durata_min: Number(el("all-durata").value),
        calorie_stimate: kcalRaw ? Number(kcalRaw) : null,
        data: el("all-data").value || null,
        note: el("all-note").value || "",
      };
      const res = await apiFetch("/api/allenamenti", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      const a = res.allenamento;
      setFeedback("all-feedback", `Salvato ${a.tipo} (${a.durata_min} min).`);
      el("allenamento-form").reset();
      loadDashboard();
    } catch (err) {
      setFeedback("all-feedback", err.message, true);
    }
  });

  el("liquidi-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const payload = {
        quantita_ml: Number(el("liq-ml").value),
        tipo: el("liq-tipo").value || "acqua",
        data: el("liq-data").value || null,
        note: el("liq-note").value || "",
      };
      const res = await apiFetch("/api/idratazione", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      const r = res.registrazione;
      setFeedback("liq-feedback", `Registrati ${r.quantita_ml} ml (${r.tipo}).`);
      el("liquidi-form").reset();
      loadDashboard();
    } catch (err) {
      setFeedback("liq-feedback", err.message, true);
    }
  });

  document.querySelectorAll(".quick-drink").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const ml = Number(btn.dataset.ml || 250);
      const tipo = btn.dataset.tipo || "acqua";
      btn.disabled = true;
      try {
        await apiFetch("/api/idratazione", {
          method: "POST",
          body: JSON.stringify({ quantita_ml: ml, tipo }),
        });
        await loadDashboard();
      } catch (err) {
        console.error("Errore registrazione liquidi:", err);
      } finally {
        btn.disabled = false;
      }
    });
  });

  el("open-diet-modal-btn").addEventListener("click", openDietModal);

  el("close-diet-modal-btn").addEventListener("click", () => {
    el("diet-modal").classList.add("hidden");
  });

  el("diet-modal").addEventListener("click", (e) => {
    if (e.target === el("diet-modal")) {
      el("diet-modal").classList.add("hidden");
    }
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !el("diet-modal").classList.contains("hidden")) {
      el("diet-modal").classList.add("hidden");
    }
  });
}

async function bootstrap() {
  applyTheme(getStoredTheme(), { persist: false, rerenderGoogle: false });
  bindEvents();

  try {
    const url = new URL(window.location.href);
    if (url.searchParams.get("strava") === "connected") {
      setFeedback("strava-feedback", "Account Strava collegato con successo!");
      url.searchParams.delete("strava");
      window.history.replaceState({}, "", url.pathname + url.hash);
    }
  } catch {
    // ignore URL errors
  }

  try {
    const cfg = await apiFetch("/api/auth/config");
    state.googleClientId = cfg.google_client_id || "";
    if (cfg.authenticated && cfg.user) {
      showApp(cfg.user);
    } else {
      showLogin();
    }
  } catch (err) {
    showLogin(err.message);
  }
}

document.addEventListener("DOMContentLoaded", bootstrap);
