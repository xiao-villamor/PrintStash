const messages = __MESSAGES__;
const $ = (id) => document.getElementById(id);
const send = (type, rest) => window.orca.postMessage({ type, ...rest });
function say(name, values = {}) {
  return Object.entries(values).reduce((text, [key, value]) => text.replace(`{${key}}`, () => value), messages[name] ?? name);
}
function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}
function button(text, className, onclick) {
  const node = element("button", className, text);
  node.type = "button";
  node.onclick = onclick;
  return node;
}
for (const node of document.querySelectorAll("[data-text]")) node.textContent = say(node.dataset.text);
function problemText(code, detail, connecting) {
  if (code === "key_refused" && connecting) return say("problem.key_new_refused");
  if (code === "refused" && detail) return detail;
  return say(`problem.${code}`, { detail });
}
function size(bytes) {
  const mega = bytes / 1048576;
  return mega >= 0.1 ? `${mega.toLocaleString(document.documentElement.lang, { maximumFractionDigits: 1 })} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`;
}
function moment(seconds) {
  const date = new Date(seconds * 1000);
  const today = date.toDateString() === new Date().toDateString();
  return date.toLocaleString(document.documentElement.lang, today ? { timeStyle: "short" } : { dateStyle: "medium", timeStyle: "short" });
}
const CUBE = '<svg width="32" height="32" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.25" stroke-linejoin="round" aria-hidden="true"><path d="m12 3 8 4.5v9L12 21l-8-4.5v-9L12 3Zm0 9 8-4.5M12 12v9m0-9L4 7.5"/></svg>';
const PLUS = '<svg class="plus" width="16" height="16" viewBox="0 0 16 16" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><path d="M8 3v10M3 8h10"/></svg>';
let library = null;
const adding = new Map();
function picture(model) {
  const frame = element("span", "picture");
  if (!model.picture) { frame.innerHTML = CUBE; return frame; }
  const image = element("img");
  image.alt = "";
  image.src = model.picture;
  image.onerror = () => { frame.innerHTML = CUBE; };
  frame.append(image);
  return frame;
}
function addingText(now) {
  if (now?.state === "failed") return problemText(now.problem);
  return { busy: say("library.adding"), opened: say("library.opened"), nothing: say("library.nothing") }[now?.state] ?? "";
}
function modelButton(model) {
  const now = adding.get(model.id);
  const node = button("", "model", () => { if (adding.get(model.id)?.state !== "busy") addToPlate(model); });
  node.dataset.id = model.id;
  node.title = model.name;
  node.setAttribute("aria-label", `${say("library.add")}: ${model.name}`);
  node.setAttribute("aria-disabled", String(now?.state === "busy"));
  const facts = [model.gcodes ? say(model.gcodes === 1 ? "library.gcode" : "library.gcodes", { count: model.gcodes }) : "", model.collection];
  const told = addingText(now);
  const about = element("span", "about");
  const line = element("span", now?.state === "failed" ? "problem" : "quiet", told || facts.filter(Boolean).join(" · "));
  if (told) line.setAttribute("role", "status");
  about.append(element("strong", "", model.name), line);
  node.append(picture(model), about);
  node.insertAdjacentHTML("beforeend", PLUS);
  return node;
}
function addToPlate(model, file = 0) {
  adding.set(model.id, { state: "busy" });
  showModels();
  send("add", { id: model.id, file });
}
function takeModels(message) {
  library = message;
  for (const [id, now] of adding) if (now.state !== "busy") adding.delete(id);
  showModels();
}
function takePicture(message) {
  const model = library?.items?.find((item) => item.id === message.id);
  if (!model) return;
  model.picture = message.data;
  document.querySelector(`.model[data-id="${model.id}"] .picture`)?.replaceWith(picture(model));
}
function moreModels(ask) {
  const shown = library.items.length;
  if (shown >= library.total) return [];
  const row = element("p", "more quiet", say("library.shown", { shown, total: library.total }));
  if (shown < library.most) row.append(button(say("library.more"), "", ask));
  return [row];
}
