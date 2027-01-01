// The same app as `main.js` by hand, for a computer without the packages of the interface. It draws the same elements.
import { draw } from "./plain-draw.js";

const state = { teas: [], text: "", count: 0 };
const root = document.getElementById("root");
const set = (more) => { Object.assign(state, more); draw(root, state, actions); };
const actions = {
  more: () => set({ count: state.count + 1 }),
  write: (text) => set({ text }),
  add: () => set({ teas: state.text.trim() ? [...state.teas, state.text.trim()] : state.teas, text: "" }),
};
set({});
setTimeout(() => set({ teas: ["Assam", "Sencha"] }), 200);
