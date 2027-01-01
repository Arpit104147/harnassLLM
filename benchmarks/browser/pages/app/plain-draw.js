function make(tag, facts = {}, ...children) {
  const node = Object.assign(document.createElement(tag), facts);
  node.append(...children);
  return node;
}

/** Builds the page once, then changes only what is different, as React does. */
export function draw(root, state, actions) {
  if (!root.firstChild) {
    const form = make("form", {}, make("label", {}, "New tea ", make("input", { id: "tea" })), make("button", { id: "add" }, "Add"));
    root.append(make("main", {}, make("h1", {}, "Tea list"), make("button", { id: "more", onclick: actions.more }), form, make("ul", { id: "teas" }), make("p", { id: "sum" })));
    form.onsubmit = (event) => { event.preventDefault(); actions.add(); };
    root.querySelector("#tea").oninput = (event) => actions.write(event.target.value);
  }
  const find = (id) => root.querySelector(`#${id}`);
  find("more").textContent = `Cups: ${state.count}`;
  if (find("tea").value !== state.text) find("tea").value = state.text;
  find("add").disabled = !state.text.trim();
  const list = find("teas");
  state.teas.forEach((tea, i) => { if (!list.children[i]) list.append(make("li", {}, tea)); });
  find("sum").textContent = `${state.teas.length} teas`;
}
