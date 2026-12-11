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
const swaps = new Map(); // productos que el usuario cambió: ingrediente -> id
const soldOut = new Set(); // ids que Rappi marcó agotados al armar el carrito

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
// `target` es la sección a la que se lleva la pantalla cuando sale bien.
async function run(action, target) {
  document.querySelectorAll("button:not(#cancel)").forEach((b) => (b.disabled = true));
  $("error").hidden = true;
  $("cancel").disabled = false;
  const started = Date.now();
  let active = true;
  const timer = setInterval(async () => {
    const state = await api("/api/state").catch(() => null);
    if (active) showProgress(state, Math.round((Date.now() - started) / 1000));
  }, 700);
  try {
    render(await action());
    if (target) scrollToSection(target);
  } catch (error) {
    showError(error);
    render(await api("/api/state").catch(() => view));
  } finally {
    active = false;
    clearInterval(timer);
    $("progress").hidden = true;
    document.querySelectorAll("button").forEach((b) => (b.disabled = false));
    lockApproval();
  }
}

// "Buscando queso · 3 de 12 · 40 s", con barra y opción de cancelar.
function showProgress(state, seconds) {
  const total = (state && state.searching && state.progress_total) || 0;
  const parts = [(state && state.progress) || "Trabajando…"];
  if (total) parts.push(state.progress_done + " de " + total);
  if (seconds >= 3) parts.push(seconds + " s");
  $("progress-text").textContent = parts.join(" · ");
  $("progress-bar").hidden = !total;
  if (total) $("progress-bar").value = state.progress_done / total;
  $("cancel").hidden = !(state && state.searching);
  $("progress").hidden = false;
}

function scrollToSection(id) {
  const section = $(id);
  if (section.hidden) return;
  const calm = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  section.scrollIntoView({ behavior: calm ? "auto" : "smooth", block: "start" });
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
  state.receipts.forEach(({ receipt }) => receipt.lines
    .filter((line) => !line.in_stock)
    .forEach((line) => soldOut.add(line.product_id)));
  renderStores(state);
  renderReceipt(state);
  renderOverBudget(state);
  $("address").textContent = "📍 " + state.address;
  $("address").title = state.address;
  $("address").hidden = !state.address;
  $("search-notice").textContent = state.search_notice || "";
  $("search-notice").hidden = !state.search_notice;
  $("cost").textContent = [lastSearch(state.last_search),
    "Costo de IA acumulado: US$ " + state.llm_cost_usd.toFixed(4)].filter(Boolean).join(" · ");
}

function lastSearch(info) {
  if (!info) return "";
  const cached = info.cached ? " (" + info.cached + " guardadas)" : "";
  const cost = info.cost_usd === undefined ? "" : ", US$ " + info.cost_usd.toFixed(4);
  return "Última búsqueda: " + Math.round(info.seconds) + " s, " + info.searches +
    " consultas a Rappi" + cached + cost;
}

function renderIngredients({ recipe }) {
  $("ingredients-card").hidden = !recipe;
  if (!recipe) return;
  $("recipe-title").textContent = recipe.title;
  $("servings-input").value = recipe.servings;
  $("servings").textContent = recipe.servings + (recipe.servings === 1 ? " porción" : " porciones") +
    (recipe.servings_assumed ? " (asumidas, no las indicaste)" : "") +
    (recipe.budget ? " · presupuesto " + money(recipe.budget) : "");
  $("ingredients").replaceChildren(...recipe.ingredients.map((ingredient) => {
    const item = element("li", undefined, "item");
    const label = element("label");
    const box = element("input");
    Object.assign(box, { type: "checkbox", checked: ingredient.owned, value: ingredient.id });
    box.addEventListener("change", () => saveRecipe());
    label.append(box, " " + ingredient.name + (ingredient.optional ? " (opcional)" : ""));
    const amount = element("input", undefined, "amount");
    Object.assign(amount, { type: "number", min: 0.1, step: "any", value: ingredient.quantity });
    amount.dataset.id = ingredient.id;
    amount.setAttribute("aria-label", "Cantidad de " + ingredient.name);
    amount.addEventListener("change", () => {
      const value = Number(amount.value);
      if (value > 0) saveRecipe({ quantities: { [ingredient.id]: value } });
      else amount.value = ingredient.quantity;
    });
    const quantity = element("span", undefined, "quantity muted");
    quantity.append(amount, " " + UNITS[ingredient.unit]);
    item.append(label, quantity);
    return item;
  }));
}

function renderStores({ plans, recipe }) {
  $("stores-card").hidden = !recipe || plans.length === 0;
  if ($("stores-card").hidden) return;
  if (!plans.some((p) => p.id === selectedPlan)) {
    selectedPlan = plans[0].id;
    excluded.clear();
    swaps.clear();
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
      swaps.clear();
      renderStores(view);
    };
    card.addEventListener("click", pick);
    card.addEventListener("keydown", (event) => event.key === "Enter" && pick());
    const count = plan.parts.reduce((total, part) => total + part.matches.length, 0);
    const wanted = recipe.ingredients.filter((i) => !i.owned).length;
    const subtotal = plan.parts.flatMap((part) => part.matches)
      .map((match) => (chosen ? chosenProduct(match) : match))
      .reduce((total, match) => total + match.product.price * match.units, 0);
    const head = element("div", undefined, "store-head");
    head.append(element("strong", plan.parts.map((part) => part.store.name).join(" + ")),
      element("span", money(subtotal), "price"));
    card.append(head,
      element("div", count + " de " + wanted + " ingredientes · estimado sin envío ni servicio" +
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
function chosenProduct(match) {
  const id = swaps.get(match.ingredient_id);
  return match.alternatives.find((option) => option.product.product_id === id) || match;
}

// Lista desplegable con los otros productos ya validados de esa tienda.
function swapSelect(match, name) {
  const select = element("select", undefined, "swap");
  select.setAttribute("aria-label", "Cambiar el producto de " + name);
  [match, ...match.alternatives].forEach((option) => {
    const entry = element("option", option.units + " × " + option.product.name + " — " +
      money(option.product.price * option.units) +
      (option.kind === "substitute" ? " (sustituto)" : "") +
      (soldOut.has(option.product.product_id) ? " — agotado" : ""));
    entry.value = option.product.product_id;
    entry.disabled = soldOut.has(entry.value);
    select.append(entry);
  });
  select.value = chosenProduct(match).product.product_id;
  select.addEventListener("change", () => {
    swaps.set(match.ingredient_id, select.value);
    renderStores(view);
  });
  return select;
}

function matchList(part, names) {
  const list = element("ul");
  list.append(...part.matches.map((original) => {
    const match = chosenProduct(original);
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
    if (soldOut.has(match.product.product_id) && !excluded.has(match.ingredient_id)) {
      item.classList.add("sold-out");
      label.append(element("span", "agotado", "tag sold"));
    }
    if (match.needs_review) label.append(element("span", "revisa la cantidad", "tag"));
    if (match.reason) label.append(element("div", match.reason, "muted"));
    const detail = element("div", undefined, "detail");
    detail.append(label);
    if (original.alternatives.length) detail.append(swapSelect(original, names[original.ingredient_id]));
    item.append(detail, element("span", money(match.product.price * match.units)));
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
// Cada agotado se cambia por otra opción disponible; si no hay, se quita.
function replaceSoldOut() {
  const plan = view.plans.find((p) => p.id === selectedPlan);
  plan.parts.flatMap((part) => part.matches).forEach((match) => {
    if (!soldOut.has(chosenProduct(match).product.product_id)) return;
    const other = [match, ...match.alternatives]
      .find((option) => !soldOut.has(option.product.product_id));
    if (other) swaps.set(match.ingredient_id, other.product.product_id);
    else excluded.add(match.ingredient_id);
  });
  buildCart();
}

const buildCart = () => run(() => api("/api/cart", "POST", {
  plan_id: selectedPlan,
  excluded: [...excluded],
  swaps: Object.fromEntries(swaps),
}), "receipt-card");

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
    const name = element("span", line.units + " × " + line.name);
    if (!line.in_stock) {
      item.classList.add("sold-out");
      name.append(" ", element("span", "agotado", "tag sold"));
    }
    item.append(name, element("span", money(line.line_total)));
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
  } else if (receipt.lines.some((line) => !line.in_stock)) {
    // Con algo agotado no se puede aprobar: se ofrece arreglarlo de una vez.
    const fix = element("button", "Cambiar o quitar lo agotado", "wide");
    fix.addEventListener("click", replaceSoldOut);
    block.append(fix);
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
  swaps.clear();
  soldOut.clear();
  return api("/api/recipe", "POST", { text: $("text").value, image });
}, "ingredients-card"));

// La foto elegida se puede quitar antes de leer la receta.
const showClearPhoto = () => {
  const file = $("photo").files[0];
  $("clear-photo").hidden = !file;
  $("photo-name").textContent = file ? "✓ " + file.name.slice(0, 28) : "Adjuntar foto";
  $("photo").parentElement.classList.toggle("has-file", Boolean(file));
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
  swaps.clear();
  soldOut.clear();
  selectedPlan = null;
  acceptedOver = 0;
  return state;
}));

// Guarda lo que cambió: lo que ya hay en casa, una cantidad o las porciones.
function saveRecipe(changes = {}) {
  const owned = [...document.querySelectorAll("#ingredients input[type=checkbox]:checked")]
    .map((b) => b.value);
  swaps.clear();
  run(() => api("/api/recipe/ingredients", "PUT", { owned_ids: owned, ...changes }));
}

$("servings-input").addEventListener("change", (event) => {
  const servings = Math.round(Number(event.target.value));
  if (servings >= 1 && servings <= 100) saveRecipe({ servings });
  else event.target.value = view.recipe.servings;
});

$("cancel").addEventListener("click", () => {
  $("cancel").disabled = true;
  api("/api/cancel", "POST").catch(showError);
});

$("accept-over").addEventListener("change", (event) => {
  acceptedOver = event.target.checked ? view.over_budget : 0;
  lockApproval();
});

$("search").addEventListener("click", () =>
  run(() => api("/api/search", "POST"), "stores-card"));
$("cart").addEventListener("click", buildCart);

showClearPhoto(); // el navegador puede conservar la foto al recargar
// La dirección se pide una vez; sin sesión iniciada simplemente no se muestra.
run(async () => {
  await api("/api/address").catch(() => null);
  return api("/api/state");
});
