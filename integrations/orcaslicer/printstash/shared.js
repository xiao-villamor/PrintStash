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
