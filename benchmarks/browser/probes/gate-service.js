// Asks for each address that a page sends it, and answers on the port that came with it
addEventListener("install", () => skipWaiting());
addEventListener("activate", (event) => event.waitUntil(clients.claim()));
addEventListener("message", (event) => {
  event.waitUntil(fetch(event.data).then(
    (answer) => event.ports[0].postMessage(`${answer.status} ${answer.type}`),
    (error) => event.ports[0].postMessage(`failed in the service worker: ${error.message}`),
  ));
});
