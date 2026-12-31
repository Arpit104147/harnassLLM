import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { mul } from '../calc.js';

describe('mul', () => {
  it('multiplies', () => {
    assert.equal(mul(3, 4), 12);
  });
});
