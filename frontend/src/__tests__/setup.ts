import "@testing-library/jest-dom/vitest";
import { cleanup, configure } from "@testing-library/react";
import { afterEach } from "vitest";

// With all tests at once, a screen can need longer than the usual second to appear
configure({ asyncUtilTimeout: 8_000 });

// jsdom knows the dialog element but cannot open it
HTMLDialogElement.prototype.showModal ??= function (this: HTMLDialogElement) {
  this.open = true;
};
HTMLDialogElement.prototype.close ??= function (this: HTMLDialogElement) {
  this.open = false;
};

// jsdom has no addresses for files
URL.createObjectURL ??= () => "blob:file";
URL.revokeObjectURL ??= () => {};

afterEach(() => {
  cleanup();
});
