"use strict";

const API = "/api/v1";
const RECENT_KEY = "pms.recentSessions";
const MAX_RECENT = 10;
const REFRESH_MS = 15000;

const STATE_LABEL = {
  active: "Parked",
  exit_pending: "Awaiting payment",
  settled: "Paid",
  closed: "Closed",
};

// Idempotency keys for mutating requests, keyed by the request itself. A retry of the
// same action after a network failure reuses its key, so the server replays the result
// instead of acting twice. A key is dropped once the server has answered.
const pendingKeys = new Map();

const $ = (id) => document.getElementById(id);

// Builds DOM nodes without innerHTML, so user-supplied text (vehicle IDs) is never parsed as markup.
function el(tag, props, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(props || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (name === "text") node.textContent = value;
    else if (name === "class") node.className = value;
    else if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
    else node.setAttribute(name, value === true ? "" : String(value));
  }
  for (const child of children.flat()) {
    if (child === undefined || child === null || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

const fmtTime = (iso) => (iso ? new Date(iso).toLocaleString() : "—");

function newKey() {
  if (globalThis.crypto && crypto.randomUUID) return crypto.randomUUID();
  return [Date.now(), Math.random(), Math.random()].map((n) => n.toString(36).replace(".", "")).join("-");
}

class ApiError extends Error {
  constructor(status, body) {
    super((body && body.message) || `Request failed (${status})`);
    this.status = status;
    this.code = body && body.error_code;
  }
}

async function api(method, path, body, idemKey) {
  const headers = { Accept: "application/json" };
  const init = { method, headers };
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  if (idemKey) headers["Idempotency-Key"] = idemKey;
  const response = await fetch(API + path, init);
  const text = await response.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = { message: text };
  }
  if (!response.ok) throw new ApiError(response.status, data || {});
  return data;
}

async function mutate(method, path, body = {}) {
  const signature = `${method} ${path} ${JSON.stringify(body)}`;
  if (!pendingKeys.has(signature)) pendingKeys.set(signature, newKey());
  const key = pendingKeys.get(signature);
  try {
    const result = await api(method, path, body, key);
    pendingKeys.delete(signature);
    return result;
  } catch (error) {
    if (error instanceof ApiError) pendingKeys.delete(signature);
    throw error;
  }
}

function errorMessage(error) {
  if (error instanceof ApiError) return error.message;
  return "Could not reach the server. Check that it is running, then try again. Retrying the same action is safe.";
}

let toastTimer;
function toast(message, kind = "ok") {
  const node = $("toast");
  node.textContent = message;
  node.className = `toast show ${kind}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { node.className = "toast"; }, 4000);
}

function table(headers, rows) {
  return el("table", { class: "data" },
    el("thead", {}, el("tr", {}, ...headers.map((h) => el("th", { text: h })))),
    el("tbody", {}, ...rows));
}

// ----- Views -----

function showView(name) {
  document.querySelectorAll(".tab").forEach((b) => b.classList.toggle("active", b.dataset.view === name));
  document.querySelectorAll(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${name}`));
  if (name === "operator" || name === "admin") refreshAvailability();
}

document.querySelectorAll(".tab").forEach((button) =>
  button.addEventListener("click", () => showView(button.dataset.view)));

// ----- Bay availability (operator dropdown + admin table) -----

async function refreshAvailability() {
  try {
    const { availability } = await api("GET", "/bays");
    renderAvailability(availability);
  } catch (error) {
    toast(errorMessage(error), "err");
  }
}

function renderAvailability(rows) {
  const select = $("entry-bay-type");
  const previous = select.value;
  select.replaceChildren(...rows.map((row) =>
    el("option", { value: row.bay_type, disabled: row.available === 0 },
      `${row.bay_type} — ${row.available} of ${row.total} free`)));
  if (rows.some((row) => row.bay_type === previous)) select.value = previous;

  $("free-count").textContent = rows.reduce((sum, row) => sum + row.available, 0);
  $("bay-table").replaceChildren(
    el("thead", {}, el("tr", {},
      el("th", { text: "Bay type" }), el("th", { text: "Total" }),
      el("th", { text: "Free" }), el("th", { text: "Occupied" }))),
    el("tbody", {}, ...rows.map((row) => el("tr", {},
      el("td", { text: row.bay_type }), el("td", { text: row.total }),
      el("td", { text: row.available }), el("td", { text: row.occupied })))));
}

$("refresh-bays").addEventListener("click", refreshAvailability);

// ----- Recent sessions (kept in this browser only) -----

function loadRecent() {
  try {
    return JSON.parse(localStorage.getItem(RECENT_KEY)) || [];
  } catch {
    return [];
  }
}

function saveRecent(list) {
  try {
    localStorage.setItem(RECENT_KEY, JSON.stringify(list.slice(0, MAX_RECENT)));
  } catch {
    // Storage may be unavailable (private mode); the list simply will not persist.
  }
}

function rememberSession(entry) {
  const list = loadRecent().filter((s) => s.session_id !== entry.session_id);
  list.unshift(entry);
  saveRecent(list);
  renderRecent();
}

function renderRecent() {
  const items = loadRecent();
  $("recent").replaceChildren(...(items.length
    ? items.map((s) => el("li", {},
        el("button", {
          type: "button", class: "link",
          onclick: () => { $("exit-session").value = s.session_id; toast("Session selected."); },
        }, `${s.vehicle_id} · bay ${s.bay_id}`),
        el("span", { class: "muted", text: fmtTime(s.entered_at) })))
    : [el("li", { class: "muted", text: "No sessions issued from this browser yet." })]));
}

// ----- Operator: entry -----

$("entry-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const vehicle = $("entry-vehicle").value.trim();
  const bayType = $("entry-bay-type").value;
  if (!vehicle) return toast("Enter a vehicle ID.", "err");
  try {
    const result = await mutate("POST", "/sessions", { vehicle_id: vehicle, bay_type: bayType });
    rememberSession({ session_id: result.session_id, bay_id: result.bay_id, vehicle_id: vehicle, entered_at: new Date().toISOString() });
    $("exit-session").value = result.session_id;
    $("entry-result").replaceChildren(
      el("p", {}, "Assigned bay ", el("strong", { text: result.bay_id })),
      el("p", { class: "mono", text: result.session_id }),
      result.replayed ? el("p", { class: "muted", text: "This entry was already recorded; no second bay was taken." }) : null);
    $("entry-vehicle").value = "";
    refreshAvailability();
    toast("Entry issued.");
  } catch (error) {
    $("entry-result").replaceChildren(el("p", { class: "warn", text: errorMessage(error) }));
    toast(errorMessage(error), "err");
  }
});

// ----- Operator: exit quote and payment -----

function currentExitSession() {
  const id = $("exit-session").value.trim();
  if (!id) {
    toast("Enter or pick a session ID first.", "err");
    return null;
  }
  return id;
}

async function quoteExit(kind) {
  const id = currentExitSession();
  if (!id) return;
  try {
    const session = await mutate("POST", `/sessions/${encodeURIComponent(id)}/${kind}`);
    $("exit-result").replaceChildren(
      el("p", {}, "Amount due: ", el("strong", { text: session.quote_amount }),
        kind === "lost-ticket" ? " (lost ticket fee)" : ""),
      el("p", { class: "muted", text: `Valid until ${fmtTime(session.quote_expires_at)}` }));
    toast("Exit quoted.");
  } catch (error) {
    $("exit-result").replaceChildren(el("p", { class: "warn", text: errorMessage(error) }));
    toast(errorMessage(error), "err");
  }
}

// Returns {payment} or {declined: true}. The API answers a declined payment with 402.
async function settleSession(id, outcome) {
  try {
    return { payment: await mutate("POST", `/sessions/${encodeURIComponent(id)}/settlement`, { outcome }) };
  } catch (error) {
    if (error instanceof ApiError && error.status === 402) return { declined: true };
    throw error;
  }
}

const OUTCOME_TEXT = {
  approved: "Payment approved. The bay has been released.",
  pending: "Payment pending. The session stays open until the payment is resolved.",
};

$("quote-exit").addEventListener("click", () => quoteExit("exit"));
$("quote-lost").addEventListener("click", () => quoteExit("lost-ticket"));

$("settle-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const id = currentExitSession();
  if (!id) return;
  try {
    const result = await settleSession(id, $("settle-outcome").value);
    if (result.declined) {
      $("settle-result").replaceChildren(el("p", { class: "warn", text: "Payment declined. The bay stays occupied." }));
    } else {
      $("settle-result").replaceChildren(el("p", { text: OUTCOME_TEXT[result.payment.outcome] || result.payment.outcome }));
      refreshAvailability();
    }
  } catch (error) {
    $("settle-result").replaceChildren(el("p", { class: "warn", text: errorMessage(error) }));
    toast(errorMessage(error), "err");
  }
});

// ----- Admin: session audit view and refunds -----

$("admin-lookup").addEventListener("submit", (event) => {
  event.preventDefault();
  showAdminSession($("admin-session").value.trim());
});

async function showAdminSession(id) {
  if (!id) return;
  try {
    const data = await api("GET", `/sessions/${encodeURIComponent(id)}`);
    $("admin-detail").replaceChildren(...renderAdminSession(id, data));
  } catch (error) {
    $("admin-detail").replaceChildren(el("p", { class: "warn", text: errorMessage(error) }));
  }
}

function renderAdminSession(id, { session, bay, payments, ledger }) {
  const facts = el("dl", { class: "facts" },
    el("dt", { text: "Session" }), el("dd", { class: "mono", text: session.session_id }),
    el("dt", { text: "Vehicle" }), el("dd", { text: session.vehicle_id }),
    el("dt", { text: "Bay" }), el("dd", { text: `${bay.bay_id} (${bay.bay_type}, ${bay.state})` }),
    el("dt", { text: "Status" }), el("dd", { text: STATE_LABEL[session.state] || session.state }),
    el("dt", { text: "Entered" }), el("dd", { text: fmtTime(session.entered_at) }),
    el("dt", { text: "Exited" }), el("dd", { text: fmtTime(session.exited_at) }),
    el("dt", { text: "Quote" }), el("dd", { text: session.quote_amount
      ? `${session.quote_amount}${session.lost_ticket ? " (lost ticket)" : ""}` : "—" }));

  const paymentRows = payments.length
    ? payments.map((p) => el("tr", {},
        el("td", { class: "mono", text: p.payment_id }),
        el("td", { text: p.outcome }),
        el("td", { text: p.amount }),
        el("td", { text: p.refunded }),
        el("td", {}, p.outcome === "approved" ? refundControl(id, p) : el("span", { class: "muted", text: "—" }))))
    : [el("tr", {}, el("td", { colspan: 5, class: "muted", text: "No payments yet." }))];

  const ledgerRows = ledger.map((e) => el("tr", {},
    el("td", { text: fmtTime(e.created_at) }),
    el("td", { text: e.kind }),
    el("td", { text: e.amount }),
    el("td", { class: "mono", text: e.reference_id || "—" })));

  return [
    facts,
    el("h3", { text: "Payments" }),
    table(["Payment", "Outcome", "Amount", "Refunded", ""], paymentRows),
    el("h3", { text: "Ledger (append-only)" }),
    table(["Time", "Kind", "Amount", "Reference"], ledgerRows),
  ];
}

function refundControl(sessionId, payment) {
  const input = el("input", { type: "text", inputmode: "decimal", placeholder: "0.00", "aria-label": "Refund amount" });
  const button = el("button", { type: "button", class: "small secondary", text: "Refund" });
  button.addEventListener("click", async () => {
    const amount = input.value.trim();
    if (!/^\d+(\.\d{1,2})?$/.test(amount) || Number(amount) <= 0) {
      return toast("Enter an amount such as 12.50.", "err");
    }
    try {
      await mutate("POST", `/payments/${encodeURIComponent(payment.payment_id)}/refunds`, { amount });
      toast("Refund recorded.");
      showAdminSession(sessionId);
    } catch (error) {
      toast(errorMessage(error), "err");
    }
  });
  return el("span", { class: "row" }, input, button);
}

// ----- Customer: status, exit quote and payment -----

$("customer-form").addEventListener("submit", (event) => {
  event.preventDefault();
  showCustomerSession($("customer-session").value.trim());
});

async function showCustomerSession(id) {
  if (!id) return;
  try {
    const { session, bay } = await api("GET", `/sessions/${encodeURIComponent(id)}`);
    $("customer-detail").replaceChildren(...customerView(id, session, bay));
  } catch (error) {
    $("customer-detail").replaceChildren(el("p", { class: "warn", text: errorMessage(error) }));
  }
}

function customerView(id, session, bay) {
  const nodes = [el("p", {}, el("strong", { text: `Bay ${bay.bay_id}` }),
    ` · arrived ${fmtTime(session.entered_at)}`)];

  if (session.state === "active") {
    nodes.push(
      el("p", { class: "muted", text: "Your parking is in progress. Get an exit quote when you are ready to leave." }),
      el("button", {
        type: "button",
        onclick: async () => {
          try {
            await mutate("POST", `/sessions/${encodeURIComponent(id)}/exit`);
            showCustomerSession(id);
          } catch (error) {
            toast(errorMessage(error), "err");
          }
        },
      }, "Get exit quote"));
  } else if (session.state === "exit_pending") {
    nodes.push(
      el("p", {}, "Amount due: ", el("strong", { text: session.quote_amount })),
      el("p", { class: "muted", text: `Pay by ${fmtTime(session.quote_expires_at)} to avoid extra charges.` }),
      paymentForm(id));
  } else {
    nodes.push(el("p", { text: "This session is complete. Thank you." }));
  }
  return nodes;
}

function paymentForm(id) {
  const select = el("select", { "aria-label": "Simulated gateway response" },
    el("option", { value: "approved", text: "approved" }),
    el("option", { value: "declined", text: "declined" }),
    el("option", { value: "pending", text: "pending" }));
  const result = el("div", { class: "result", "aria-live": "polite" });
  const form = el("form", { class: "inline-form" },
    el("label", {}, "Simulated card result", select),
    el("button", { type: "submit", text: "Pay" }),
    el("p", { class: "muted", text: "Demo only: no real card is charged." }),
    result);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      const outcome = await settleSession(id, select.value);
      if (outcome.declined) {
        result.replaceChildren(el("p", { class: "warn", text: "Payment declined. Try another card." }));
      } else {
        showCustomerSession(id);
      }
    } catch (error) {
      result.replaceChildren(el("p", { class: "warn", text: errorMessage(error) }));
    }
  });
  return form;
}

// ----- Start -----

renderRecent();
refreshAvailability();
setInterval(refreshAvailability, REFRESH_MS);
