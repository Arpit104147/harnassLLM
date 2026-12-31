const { test } = require('node:test');
const assert = require('node:assert');
const { sub } = require('../lib/calc');

test('subtracts', () => {
  assert.strictEqual(sub(1, 1), 0);
});
