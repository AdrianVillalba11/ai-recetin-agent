// Pantalla del flujo. El servidor es la fuente de verdad: aquí solo se dibuja
// lo que responde. Los textos se insertan con textContent para que un nombre de
// producto nunca se interprete como HTML.
"use strict";

const $ = (id) => document.getElementById(id);
const money = (value) => "$ " + value.toLocaleString("es-CO");
const UNITS = { g: "g", ml: "ml", unit: "und" };
const STEPS = { NEW: 1, RECIPE_READY: 2, SEARCHED: 3 };

let view = null;          // último estado recibido
let selectedStore = null; // tienda elegida
const excluded = new Set(); // ingredientes que el usuario quitó del carrito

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
  document.querySelectorAll("#steps li").forEach((li) =>
    li.classList.toggle("active", Number(li.dataset.step) === step));
  renderIngredients(state);
  renderStores(state);
  renderReceipt(state);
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
  if (!plans.some((p) => p.store.store_id === selectedStore)) {
    selectedStore = plans[0].store.store_id;
    excluded.clear();
  }
  const names = Object.fromEntries(recipe.ingredients.map((i) => [i.id, i.name]));
  $("stores").replaceChildren(...plans.map((plan) => {
    const chosen = plan.store.store_id === selectedStore;
    const card = element("div", undefined, "store" + (chosen ? " selected" : ""));
    card.tabIndex = 0;
    const pick = () => {
      if (chosen) return;
      selectedStore = plan.store.store_id;
      excluded.clear();
      renderStores(view);
    };
    card.addEventListener("click", pick);
    card.addEventListener("keydown", (event) => event.key === "Enter" && pick());
    card.append(element("strong", plan.store.name),
      element("div", plan.matches.length + " productos · estimado " +
        money(plan.estimated_subtotal) +
        (plan.store.delivery_now ? " · entrega ahora" : " · sin entrega inmediata"), "muted"));
    if (plan.missing.length) {
      card.append(element("div", "Faltan: " +
        plan.missing.map((id) => names[id]).join(", "), "missing"));
    }
    if (chosen) card.append(matchList(plan, names));
    return card;
  }));
}

// Productos de la tienda elegida, con sustitutos marcados y opción de quitarlos.
function matchList(plan, names) {
  const list = element("ul");
  list.append(...plan.matches.map((match) => {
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
  return list;
}

function renderReceipt({ receipt, warnings, state }) {
  $("receipt-card").hidden = !receipt;
  if (!receipt) return;
  $("store").textContent = receipt.store_name +
    (receipt.eta_minutes ? " · " + receipt.eta_minutes + " min" : "") +
    (receipt.payment_label ? " · " + receipt.payment_label : "");
  $("lines").replaceChildren(...receipt.lines.map((line) => {
    const item = element("li", undefined, "item");
    item.append(element("span", line.units + " × " + line.name),
      element("span", money(line.line_total)));
    return item;
  }));
  const rows = [["Productos", receipt.subtotal], ["Envío", receipt.delivery],
    ["Servicio", receipt.service_fee], ["Propina", receipt.tip],
    ["Ya incluye descuento", receipt.discount], ["Total", receipt.total]];
  $("totals").replaceChildren(...rows.flatMap(([name, value]) => {
    const className = name === "Total" ? "total" : "";
    return [element("dt", name, className), element("dd", money(value), className)];
  }));
  $("warnings").replaceChildren(...warnings.map((text) => element("li", text)));

  const finished = state === "ORDERED" || state === "DEMO_COMPLETE";
  $("approve").hidden = state !== "CART_READY";
  $("pay").hidden = state !== "APPROVED";
  $("pay").textContent = "Pagar " + money(receipt.total);
  $("done").hidden = !finished;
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

function saveOwned() {
  const owned = [...document.querySelectorAll("#ingredients input:checked")].map((b) => b.value);
  run(() => api("/api/recipe/ingredients", "PUT", { owned_ids: owned }));
}

$("search").addEventListener("click", () => run(() => api("/api/search", "POST")));
$("cart").addEventListener("click", () => run(() =>
  api("/api/cart", "POST", { store_id: selectedStore, excluded: [...excluded] })));
$("approve").addEventListener("click", () => run(() =>
  api("/api/approve", "POST", { receipt_hash: view.receipt_hash })));
$("pay").addEventListener("click", () => run(async () => {
  const state = await api("/api/pay", "POST", { receipt_hash: view.receipt_hash });
  $("done").textContent = state.order.message;
  return state;
}));

run(() => api("/api/state"));
