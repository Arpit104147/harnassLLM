// Asks for the address that it was started with, and tells its page what came back
fetch(new URLSearchParams(location.search).get("to")).then(
  (answer) => postMessage(`${answer.status} ${answer.type}`),
  (error) => postMessage(`failed in the worker: ${error.message}`),
);
