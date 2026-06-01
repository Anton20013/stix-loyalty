const GUEST_STORAGE_KEY = "stix_guest_card";

const $ = (selector) => document.querySelector(selector);

async function api(path, options = {}) {
  const response = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await response.json();
  if (!response.ok || data.error) {
    throw new Error(data.error || "Ошибка запроса");
  }
  return data;
}

function formData(form) {
  return Object.fromEntries(new FormData(form).entries());
}

function formatRussianPhone(value) {
  let digits = value.replace(/\D/g, "");
  if (digits.startsWith("8")) {
    digits = `7${digits.slice(1)}`;
  }
  if (!digits.startsWith("7")) {
    digits = `7${digits}`;
  }
  digits = digits.slice(0, 11);

  const country = "+7";
  const city = digits.slice(1, 4);
  const first = digits.slice(4, 7);
  const second = digits.slice(7, 9);
  const third = digits.slice(9, 11);

  let formatted = country;
  if (city) {
    formatted += ` (${city}`;
  }
  if (city.length === 3) {
    formatted += ")";
  }
  if (first) {
    formatted += ` ${first}`;
  }
  if (second) {
    formatted += `-${second}`;
  }
  if (third) {
    formatted += `-${third}`;
  }
  return formatted;
}

function toast(message) {
  const node = $("#toast");
  node.textContent = message;
  node.classList.add("show");
  setTimeout(() => node.classList.remove("show"), 3200);
}

function saveGuest(client) {
  localStorage.setItem(
    GUEST_STORAGE_KEY,
    JSON.stringify({ id: client.id, qr_token: client.qr_token }),
  );
}

function readGuest() {
  try {
    return JSON.parse(localStorage.getItem(GUEST_STORAGE_KEY) || "null");
  } catch {
    return null;
  }
}

function showRegistration() {
  $("#registerPanel").hidden = false;
  $("#profilePanel").hidden = true;
}

function showProfile(client) {
  $("#registerPanel").hidden = true;
  $("#profilePanel").hidden = false;
  $("#guestProfile").innerHTML = `
    <div class="profile-card">
      <div>
        <h3>${escapeHtml(client.name)}</h3>
        <span class="badge">${client.level_title}</span>
        <div class="balance">${client.points_balance}</div>
        <p class="muted">${escapeHtml(client.phone)} · QR: <code>${client.qr_payload}</code></p>
      </div>
      <div class="profile-qr large-qr">
        <img src="/api/public/qr/${client.id}.svg?token=${encodeURIComponent(client.qr_token)}" alt="QR карты Stix" />
      </div>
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

async function loadSavedProfile() {
  const saved = readGuest();
  if (!saved?.id || !saved?.qr_token) {
    showRegistration();
    return;
  }

  try {
    const client = await api(
      `/api/public/profile?client_id=${encodeURIComponent(saved.id)}&token=${encodeURIComponent(saved.qr_token)}`,
    );
    showProfile(client);
  } catch {
    localStorage.removeItem(GUEST_STORAGE_KEY);
    showRegistration();
  }
}

$("#guestForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  try {
    const client = await api("/api/public/register", {
      method: "POST",
      body: JSON.stringify(formData(form)),
    });
    saveGuest(client);
    form.reset();
    showProfile(client);
    toast("Карта лояльности создана");
  } catch (error) {
    toast(error.message);
  }
});

const phoneInput = $('#guestForm input[name="phone"]');
phoneInput.addEventListener("focus", () => {
  if (!phoneInput.value) {
    phoneInput.value = "+7";
  }
});
phoneInput.addEventListener("input", () => {
  phoneInput.value = formatRussianPhone(phoneInput.value);
});

$("#resetGuestBtn").addEventListener("click", () => {
  localStorage.removeItem(GUEST_STORAGE_KEY);
  showRegistration();
});

loadSavedProfile();
