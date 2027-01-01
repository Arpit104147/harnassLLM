// A small React app without JSX, so that the dev server needs no plugin. `plain.js` is the same one without React.
import { createElement as h, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";

function TeaList() {
  const [teas, setTeas] = useState([]);
  const [text, setText] = useState("");
  const [count, setCount] = useState(0);
  useEffect(() => { const wait = setTimeout(() => setTeas(["Assam", "Sencha"]), 200); return () => clearTimeout(wait); }, []);
  const add = (event) => { event.preventDefault(); if (text.trim()) setTeas([...teas, text.trim()]); setText(""); };
  return h("main", null,
    h("h1", null, "Tea list"),
    h("button", { id: "more", onClick: () => setCount(count + 1) }, `Cups: ${count}`),
    h("form", { onSubmit: add },
      h("label", null, "New tea ", h("input", { id: "tea", value: text, onChange: (event) => setText(event.target.value) })),
      h("button", { id: "add", disabled: !text.trim() }, "Add")),
    h("ul", { id: "teas" }, teas.map((tea) => h("li", { key: tea }, tea))),
    h("p", { id: "sum" }, `${teas.length} teas`));
}

createRoot(document.getElementById("root")).render(h(TeaList));
