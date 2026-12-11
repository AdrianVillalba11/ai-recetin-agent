// Pantalla del flujo. El servidor es la fuente de verdad: aquí solo se dibuja
// lo que responde. Los textos se insertan con textContent para que un nombre de
// producto nunca se interprete como HTML.
"use strict";

const $ = (id) => document.getElementById(id);
const money = (value) => "$ " + value.toLocaleString("es-CO");
const UNITS = { g: "g", ml: "ml", unit: "und" };
const STEPS = { NEW: 1, RECIPE_READY: 2, SEARCHED: 3 };

let view = null;          // último estado recibido
let selectedPlan = null;  // forma de comprar elegida
const excluded = new Set(); // ingredientes que el usuario quitó del carrito
let acceptedOver = 0;     // exceso de presupuesto que el usuario aceptó

// ── Comunicación ────────────────────────────────────────────────────────────
// La cabecera X-Requested-With identifica que la petición sale de esta página.
async function api(path, method = "GET", body) {
  const response = await fetch(path, {
    method,
    headers: { "Content-Type": "application/json", "X-Requested-With": "receta" },
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await response.json().catch(() => ({ error: "Respuesta no válida." }));
  if (!response.ok) throw Object.assign(new Error(data.error || "Algo falló."), data);
  return data;
}

// Ejecuta una acción: bloquea los botones, muestra el avance y maneja errores.
async function run(action) {
  document.querySelectorAll("button").forEach((b) => (b.disabled = true));
  $("error").hidden = true;
  const timer = setInterval(async () => {
    const state = await api("/api/state").catch(() => null);
    $("progress").textContent = (state && state.progress) || "Trabajando…";
    $("progress").hidden = false;
  }, 700);
  try {
    render(await action());
  } catch (error) {
    showError(error);
    render(await api("/api/state").catch(() => view));
  } finally {
    clearInterval(timer);
    $("progress").hidden = true;
    document.querySelectorAll("button").forEach((b) => (b.disabled = false));
    lockApproval();
  }
}

function showError(error) {
  const box = $("error");
  box.textContent = error.message;
  if (error.amount) box.textContent += " Pendiente: " + money(error.amount);
  // Solo enlaces https que entregó Rappi.
  if (error.url && error.url.startsWith("https://")) {
    const link = element("a", " Abrir página de Rappi");
    Object.assign(link, { href: error.url, target: "_blank", rel: "noopener noreferrer" });
    box.append(link);
  }
  box.hidden = false;
}

// ── Dibujo ──────────────────────────────────────────────────────────────────
function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function render(state) {
  if (!state) return;
  view = state;
  $("demo").hidden = !state.demo_mode;
  $("login").hidden = state.authenticated;
  $("question").textContent = state.question || "";
  $("question").hidden = !state.question;
  const step = STEPS[state.state] || 4;
  document.querySelectorAll("#steps li").forEach((li) => {
    li.classList.toggle("active", Number(li.dataset.step) === step);
    li.classList.toggle("done", Number(li.dataset.step) < step);
  });
  renderIngredients(state);
  $("budget-notice").textContent = state.budget_notice || "";
  $("budget-notice").hidden = !state.budget_notice;
  renderStores(state);
  renderReceipt(state);
  renderOverBudget(state);
  $("cost").textContent = "Costo de IA acumulado: US$ " + state.llm_cost_usd.toFixed(4);
}

function renderIngredients({ recipe }) {
  $("ingredients-card").hidden = !recipe;
  if (!recipe) return;
  $("recipe-title").textContent = recipe.title;
  $("servings").textContent = recipe.servings + " porciones" +
    (recipe.servings_assumed ? " (asumidas, no las indicaste)" : "") +
    (recipe.budget ? " · presupuesto " + money(recipe.budget) : "");
  $("ingredients").replaceChildren(...recipe.ingredients.map((ingredient) => {
    const item = element("li", undefined, "item");
    const label = element("label");
    const box = element("input");
    Object.assign(box, { type: "checkbox", checked: ingredient.owned, value: ingredient.id });
    box.addEventListener("change", saveOwned);
    label.append(box, " " + ingredient.name + (ingredient.optional ? " (opcional)" : ""));
    item.append(label, element("span",
      ingredient.quantity.toLocaleString("es-CO") + " " + UNITS[ingredient.unit], "muted"));
    return item;
  }));
}

function renderStores({ plans, recipe }) {
  $("stores-card").hidden = !recipe || plans.length === 0;
  if ($("stores-card").hidden) return;
  if (!plans.some((p) => p.id === selectedPlan)) {
    selectedPlan = plans[0].id;
    excluded.clear();
  }
  const names = Object.fromEntries(recipe.ingredients.map((i) => [i.id, i.name]));
  const listNames = (ids) => ids.map((id) => names[id]).join(", ");
  $("stores").replaceChildren(...plans.map((plan) => {
    const chosen = plan.id === selectedPlan;
    const card = element("div", undefined, "store" + (chosen ? " selected" : ""));
    card.tabIndex = 0;
    const pick = () => {
      if (chosen) return;
      selectedPlan = plan.id;
      excluded.clear();
      renderStores(view);
    };
    card.addEventListener("click", pick);
    card.addEventListener("keydown", (event) => event.key === "Enter" && pick());
    const count = plan.parts.reduce((total, part) => total + part.matches.length, 0);
    const head = element("div", undefined, "store-head");
    head.append(element("strong", plan.parts.map((part) => part.store.name).join(" + ")),
      element("span", money(plan.estimated_subtotal), "price"));
    card.append(head,
      element("div", count + " productos · estimado sin envío ni servicio" +
        (plan.parts.length > 1 ? " · " + plan.parts.length + " pedidos" : "") +
        (plan.parts.every((part) => part.store.delivery_now)
          ? "" : " · no todo llega de inmediato"), "muted"));
    if (recipe.budget) {
      card.append(element("span",
        plan.over_budget ? "supera tu presupuesto" : "dentro del presupuesto",
        plan.over_budget ? "tag" : "tag ok"));
    }
    if (plan.missing.length) {
      card.append(element("div", "No se encontró: " + listNames(plan.missing), "missing"));
    }
    if (plan.left_out.length) {
      card.append(element("div",
        "Opcionales fuera por presupuesto: " + listNames(plan.left_out), "missing"));
    }
    if (chosen) plan.parts.forEach((part) => card.append(...matchList(part, names)));
    return card;
  }));
}

// Productos de cada tienda, con sustitutos marcados y opción de quitarlos.
function matchList(part, names) {
  const list = element("ul");
  list.append(...part.matches.map((match) => {
    const item = element("li", undefined, "item");
    const label = element("label");
    const box = element("input");
    Object.assign(box, { type: "checkbox", checked: !excluded.has(match.ingredient_id) });
    box.addEventListener("change", () => {
      box.checked ? excluded.delete(match.ingredient_id) : excluded.add(match.ingredient_id);
    });
    label.append(box, " " + names[match.ingredient_id] + ": " +
      match.units + " × " + match.product.name + " ");
    if (match.kind === "substitute") label.append(element("span", "sustituto", "tag"));
    if (match.needs_review) label.append(element("span", "revisa la cantidad", "tag"));
    if (match.reason) label.append(element("div", match.reason, "muted"));
    item.append(label, element("span", money(match.product.price * match.units)));
    return item;
  }));
  const delivery = part.store.delivery_now ? "entrega ahora" : "sin entrega inmediata";
  return [element("h3", part.store.name + " · " + delivery), list];
}

// Un bloque por tienda: cada una se aprueba y se paga aparte.
function renderReceipt({ receipts, warnings }) {
  $("receipt-card").hidden = receipts.length === 0;
  $("warnings").replaceChildren(...warnings.map((text) => element("li", text)));
  $("receipts").replaceChildren(...receipts.map(receiptBlock));
  $("grand-total").textContent = receipts.length > 1
    ? "Total de las " + receipts.length + " tiendas: " +
      money(receipts.reduce((total, entry) => total + entry.receipt.total, 0))
    : "";
}

// Si la compra se pasa del presupuesto, hay que aceptarlo antes de aprobar. El
// servidor lo exige también; esto solo lo hace visible.
function renderOverBudget({ over_budget: over, receipts }) {
  const pending = receipts.some((entry) => !entry.order && !entry.approved);
  $("over-budget").hidden = !over || !pending;
  $("over-text").textContent = "Acepto pagar " + money(over) + " por encima de mi presupuesto";
  $("accept-over").checked = over > 0 && acceptedOver === over;
  lockApproval();
}

function lockApproval() {
  const locked = view && view.over_budget > 0 && acceptedOver !== view.over_budget;
  document.querySelectorAll("button.approve").forEach((b) => (b.disabled = locked));
}

function receiptBlock({ receipt, hash, approved, order }) {
  const block = element("section");
  const lines = element("ul");
  lines.append(...receipt.lines.map((line) => {
    const item = element("li", undefined, "item");
    item.append(element("span", line.units + " × " + line.name),
      element("span", money(line.line_total)));
    return item;
  }));
  const totals = element("dl");
  const rows = [["Productos", receipt.subtotal], ["Envío", receipt.delivery],
    ["Servicio", receipt.service_fee], ["Propina", receipt.tip],
    ["Ya incluye descuento", receipt.discount], ["Total", receipt.total]];
  totals.append(...rows.flatMap(([name, value]) => {
    const className = name === "Total" ? "total" : "";
    return [element("dt", name, className), element("dd", money(value), className)];
  }));
  block.append(element("h3", receipt.store_name),
    element("p", [receipt.eta_minutes && receipt.eta_minutes + " min", receipt.payment_label]
      .filter(Boolean).join(" · "), "muted"), lines, totals);

  if (order) {
    block.append(element("p", order.message, "success"));
  } else {
    const button = element("button",
      approved ? "Pagar " + money(receipt.total) : "Aprobar este total");
    button.className = approved ? "wide" : "wide approve";
    button.addEventListener("click", () => run(() =>
      api(approved ? "/api/pay" : "/api/approve", "POST", {
        receipt_hash: hash,
        accept_over_budget: view.over_budget > 0 && acceptedOver === view.over_budget,
      })));
    block.append(button);
  }
  return block;
}

// ── Acciones ────────────────────────────────────────────────────────────────
const readFile = (file) => new Promise((resolve, reject) => {
  const reader = new FileReader();
  reader.onload = () => resolve(reader.result.split(",")[1]);
  reader.onerror = () => reject(new Error("No se pudo leer la foto."));
  reader.readAsDataURL(file);
});

$("read").addEventListener("click", () => run(async () => {
  const file = $("photo").files[0];
  const image = file && { data_base64: await readFile(file), media_type: file.type };
  excluded.clear();
  return api("/api/recipe", "POST", { text: $("text").value, image });
}));

// La foto elegida se puede quitar antes de leer la receta.
const showClearPhoto = () => {
  const file = $("photo").files[0];
  $("clear-photo").hidden = !file;
  $("photo-name").textContent = file ? file.name.slice(0, 28) : "Adjuntar foto";
};
$("photo").addEventListener("change", showClearPhoto);
$("clear-photo").addEventListener("click", () => {
  $("photo").value = "";
  showClearPhoto();
});

// Los ejemplos solo rellenan el cuadro: el usuario decide cuándo leerlo.
document.querySelectorAll("[data-example]").forEach((chip) =>
  chip.addEventListener("click", () => ($("text").value = chip.dataset.example)));

// Vuelve al principio. Los campos se limpian solo si el servidor lo aceptó.
$("reset").addEventListener("click", () => run(async () => {
  const state = await api("/api/reset", "POST");
  $("text").value = "";
  $("photo").value = "";
  showClearPhoto();
  excluded.clear();
  selectedPlan = null;
  acceptedOver = 0;
  return state;
}));

function saveOwned() {
  const owned = [...document.querySelectorAll("#ingredients input:checked")].map((b) => b.value);
  run(() => api("/api/recipe/ingredients", "PUT", { owned_ids: owned }));
}

$("accept-over").addEventListener("change", (event) => {
  acceptedOver = event.target.checked ? view.over_budget : 0;
  lockApproval();
});

$("search").addEventListener("click", () => run(() => api("/api/search", "POST")));
$("cart").addEventListener("click", () => run(() =>
  api("/api/cart", "POST", { plan_id: selectedPlan, excluded: [...excluded] })));

showClearPhoto(); // el navegador puede conservar la foto al recargar
run(() => api("/api/state"));
