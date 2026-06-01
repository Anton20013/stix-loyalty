const state = {
  user: null,
  clients: [],
  transactions: [],
  promotions: [],
  staff: [],
};

const $ = (selector) => document.querySelector(selector);
const fmtMoney = (value) =>
  new Intl.NumberFormat("ru-RU", { style: "currency", currency: "RUB", maximumFractionDigits: 0 }).format(value || 0);

function can(permission) {
  return Boolean(state.user?.permissions?.includes(permission));
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await response.json();
  if (!response.ok || data.error) {
    if (response.status === 401 && !path.startsWith("/api/auth/login")) {
      showLogin();
    }
    throw new Error(data.error || "Ошибка запроса");
  }
  return data;
}

function formData(form) {
  return Object.fromEntries(new FormData(form).entries());
}

function toast(message) {
  const node = $("#toast");
  node.textContent = message;
  node.classList.add("show");
  setTimeout(() => node.classList.remove("show"), 3200);
}

function showLogin(message = "") {
  state.user = null;
  $("#appShell").hidden = true;
  $("#loginView").hidden = false;
  if (message) {
    toast(message);
  }
}

function showApp(user) {
  state.user = user;
  $("#loginView").hidden = true;
  $("#appShell").hidden = false;
  $("#userBadge").textContent = `${user.full_name} · ${user.role_label}`;
  applyRoleVisibility();
}

function applyRoleVisibility() {
  document.querySelectorAll("[data-permission]").forEach((node) => {
    node.hidden = !can(node.dataset.permission);
  });
}

async function refreshAll() {
  const health = await api("/api/health");
  $("#serviceStatus").textContent = health.status === "ok" ? "Сервер работает" : "Сервер недоступен";
  $("#serviceStatus").classList.toggle("ok", health.status === "ok");

  const [analytics, clients, transactions] = await Promise.all([
    api("/api/analytics"),
    api("/api/clients"),
    api("/api/transactions"),
  ]);

  state.clients = clients;
  state.transactions = transactions;
  state.promotions = can("promotions:read") ? await api("/api/promotions") : [];
  state.staff = can("staff:read") ? await api("/api/staff") : [];

  $("#metricClients").textContent = analytics.clients;
  $("#metricVisits").textContent = analytics.visits;
  $("#metricRevenue").textContent = fmtMoney(Number(analytics.revenue));
  $("#metricPoints").textContent = analytics.active_points;

  renderClients();
  renderTransactions();
  renderPromotions();
  renderStaff();
}

function renderClients() {
  const query = $("#clientSearch").value.trim().toLowerCase();
  const rows = state.clients.filter((client) => {
    const haystack = `${client.name} ${client.phone}`.toLowerCase();
    return haystack.includes(query);
  });

  $("#clientsTable").innerHTML = rows
    .map(
      (client) => `
        <tr>
          <td>${client.id}</td>
          <td><strong>${escapeHtml(client.name)}</strong><span class="muted">${client.created_at.slice(0, 10)}</span></td>
          <td>${escapeHtml(client.phone)}</td>
          <td><span class="badge">${client.level_title}</span></td>
          <td><strong>${client.points_balance}</strong></td>
          <td>
            <span class="badge ${client.personal_data_consent ? "ok-badge" : "warn-badge"}">
              ${client.personal_data_consent ? "Да" : "Нет"}
            </span>
          </td>
          <td>
            <div class="qr-cell">
              <img src="/api/qr/${client.id}.svg" alt="QR ${client.name}" />
              <code class="qr-payload">${client.qr_payload}</code>
            </div>
          </td>
        </tr>
      `,
    )
    .join("");
}

function renderTransactions() {
  $("#transactionsList").innerHTML =
    state.transactions
      .slice(0, 12)
      .map((tx) => {
        const positive = tx.transaction_type === "ACCRUAL";
        return `
          <article class="transaction-item">
            <div>
              <strong>${escapeHtml(tx.client_name)}</strong>
              <span class="muted">${escapeHtml(tx.description)} · ${tx.created_at.replace("T", " ")}</span>
            </div>
            <strong class="${positive ? "positive" : "negative"}">${positive ? "+" : "-"}${tx.amount}</strong>
          </article>
        `;
      })
      .join("") || `<p class="muted">Операций пока нет</p>`;
}

function renderPromotions() {
  if (!can("promotions:read")) {
    return;
  }
  $("#promotionsList").innerHTML =
    state.promotions
      .map(
        (promo) => `
          <article class="promo-item">
            <strong>${escapeHtml(promo.name)}</strong>
            <span class="muted">${escapeHtml(promo.description)}</span>
            <span>
              ${promo.starts_on} — ${promo.ends_on};
              дни: ${promo.weekdays};
              ${promo.promotion_type === "MULTIPLIER" ? `x${promo.multiplier}` : `+${promo.fixed_bonus}`}
            </span>
          </article>
        `,
      )
      .join("");
}

function renderStaff() {
  if (!can("staff:read")) {
    return;
  }
  $("#staffList").innerHTML =
    state.staff
      .map(
        (user) => `
          <article class="staff-item">
            <div>
              <strong>${escapeHtml(user.full_name)}</strong>
              <span class="muted">${escapeHtml(user.username)} · ${escapeHtml(user.role_label)}</span>
            </div>
            <span class="badge">${user.is_active ? "Активен" : "Отключён"}</span>
          </article>
        `,
      )
      .join("");
}

function renderProfile(client, transactions = []) {
  $("#clientProfile").classList.remove("empty");
  $("#clientProfile").innerHTML = `
    <div class="profile-card">
      <div>
        <h3>${escapeHtml(client.name)}</h3>
        <span class="badge">${client.level_title}</span>
        <div class="balance">${client.points_balance}</div>
        <p class="muted">${escapeHtml(client.phone)} · QR: <code>${client.qr_payload}</code></p>
      </div>
      <div class="profile-qr">
        <img src="/api/qr/${client.id}.svg" alt="QR клиента" />
      </div>
    </div>
    <div class="transactions">
      ${transactions
        .slice(0, 5)
        .map((tx) => `<article class="transaction-item"><span>${escapeHtml(tx.description)}</span><strong>${tx.amount}</strong></article>`)
        .join("") || `<p class="muted">История операций пока пустая</p>`}
    </div>
  `;
}

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

$("#loginForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  try {
    const data = await api("/api/auth/login", {
      method: "POST",
      body: JSON.stringify(formData(form)),
    });
    form.reset();
    showApp(data.user);
    await refreshAll();
  } catch (error) {
    toast(error.message);
  }
});

$("#logoutBtn").addEventListener("click", async () => {
  try {
    await api("/api/auth/logout", { method: "POST" });
  } finally {
    showLogin("Вы вышли из системы");
  }
});

$("#clientForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  try {
    const client = await api("/api/clients", {
      method: "POST",
      body: JSON.stringify(formData(form)),
    });
    form.reset();
    toast(`Клиент ${client.name} добавлен`);
    await refreshAll();
  } catch (error) {
    toast(error.message);
  }
});

$("#visitForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const data = formData(form);
  const clientRef = data.client_ref.trim();
  const payload = {
    bill_amount: data.bill_amount,
    waiter: data.waiter,
    table_number: data.table_number,
  };
  if (clientRef.includes(":")) {
    payload.qr_payload = clientRef;
  } else {
    payload.client_id = Number(clientRef);
  }

  try {
    const result = await api("/api/visits", { method: "POST", body: JSON.stringify(payload) });
    form.reset();
    toast(`Начислено ${result.visit.points_awarded} баллов: ${result.description}`);
    await refreshAll();
  } catch (error) {
    toast(error.message);
  }
});

$("#redeemForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  try {
    const client = await api("/api/redeem", {
      method: "POST",
      body: JSON.stringify(formData(form)),
    });
    form.reset();
    toast(`Новый баланс клиента ${client.name}: ${client.points_balance}`);
    await refreshAll();
  } catch (error) {
    toast(error.message);
  }
});

$("#lookupForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    const client = await api(`/api/client?phone=${encodeURIComponent(formData(event.currentTarget).phone)}`);
    const tx = await api(`/api/transactions?client_id=${client.id}`);
    renderProfile(client, tx);
  } catch (error) {
    toast(error.message);
  }
});

$("#promotionForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await api("/api/promotions", {
      method: "POST",
      body: JSON.stringify(formData(event.currentTarget)),
    });
    toast("Акция добавлена");
    await refreshAll();
  } catch (error) {
    toast(error.message);
  }
});

$("#staffForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  try {
    const user = await api("/api/staff", {
      method: "POST",
      body: JSON.stringify(formData(form)),
    });
    form.reset();
    toast(`Сотрудник ${user.full_name} добавлен`);
    await refreshAll();
  } catch (error) {
    toast(error.message);
  }
});

$("#clientSearch").addEventListener("input", renderClients);
$("#refreshBtn").addEventListener("click", () => refreshAll().catch((error) => toast(error.message)));

async function init() {
  try {
    const user = await api("/api/auth/me");
    showApp(user);
    await refreshAll();
  } catch {
    showLogin();
  }
}

init();
