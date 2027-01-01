// A small scene by hand in place of three.js: a cube with light, drawn 200 times with a shader in a loop.
// It uses what three.js uses of the browser: WebGL2, buffers, uniforms, the depth test and requestAnimationFrame.

const VERTEX = `#version 300 es
in vec3 place; in vec3 normal;
uniform mat4 view; uniform float turn; uniform vec3 at;
out vec3 facing;
void main() {
  float c = cos(turn), s = sin(turn);
  mat3 spin = mat3(c, 0.0, -s, 0.0, 1.0, 0.0, s, 0.0, c);
  facing = spin * normal;
  gl_Position = view * vec4(spin * place + at, 1.0);
}`;
const FRAGMENT = `#version 300 es
precision highp float;
in vec3 facing; uniform vec3 colour; out vec4 shown;
void main() {
  float light = 0.25 + 0.75 * max(dot(normalize(facing), normalize(vec3(0.4, 0.8, 0.6))), 0.0);
  shown = vec4(colour * light, 1.0);
}`;

const SIDES = [[1, 0, 0], [-1, 0, 0], [0, 1, 0], [0, -1, 0], [0, 0, 1], [0, 0, -1]];

function cube() {
  const data = [];
  for (const n of SIDES) {
    const u = [n[1], n[2], n[0]], v = [n[2], n[0], n[1]];
    for (const [a, b] of [[-1, -1], [1, -1], [1, 1], [-1, -1], [1, 1], [-1, 1]]) {
      data.push(...n.map((x, i) => 0.4 * (x + a * u[i] + b * v[i])), ...n);
    }
  }
  return new Float32Array(data);
}

function lens(width, height) {
  const f = 1 / Math.tan(0.5), near = 0.1, far = 100;
  return new Float32Array([f * height / width, 0, 0, 0, 0, f, 0, 0, 0, 0, (far + near) / (near - far), -1, 0, 0, 2 * far * near / (near - far), 0]);
}

export class Scene {
  constructor(canvas) {
    const gl = this.gl = canvas.getContext("webgl2", { antialias: true, preserveDrawingBuffer: true });
    if (!gl) throw new Error("This browser has no WebGL2.");
    this.frames = 0;
    const program = gl.createProgram();
    for (const [kind, code] of [[gl.VERTEX_SHADER, VERTEX], [gl.FRAGMENT_SHADER, FRAGMENT]]) {
      const shader = gl.createShader(kind);
      gl.shaderSource(shader, code);
      gl.compileShader(shader);
      if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) throw new Error(`Shader: ${gl.getShaderInfoLog(shader)}`);
      gl.attachShader(program, shader);
    }
    gl.linkProgram(program);
    if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw new Error(`Program: ${gl.getProgramInfoLog(program)}`);
    gl.useProgram(program);
    gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
    gl.bufferData(gl.ARRAY_BUFFER, cube(), gl.STATIC_DRAW);
    ["place", "normal"].forEach((name, i) => {
      const where = gl.getAttribLocation(program, name);
      gl.enableVertexAttribArray(where);
      gl.vertexAttribPointer(where, 3, gl.FLOAT, false, 24, i * 12);
    });
    this.at = Object.fromEntries(["view", "turn", "at", "colour"].map((name) => [name, gl.getUniformLocation(program, name)]));
    gl.enable(gl.DEPTH_TEST);
    gl.viewport(0, 0, canvas.width, canvas.height);
    gl.uniformMatrix4fv(this.at.view, false, lens(canvas.width, canvas.height));
  }

  draw(now) {
    const { gl, at } = this;
    gl.clearColor(0.05, 0.07, 0.15, 1);
    gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    for (let i = 0; i < 200; i += 1) {
      gl.uniform1f(at.turn, now / 700 + i);
      gl.uniform3f(at.at, (i % 20) * 1.2 - 11.4, Math.floor(i / 20) * 1.2 - 5.4, -14);
      gl.uniform3f(at.colour, (i % 3) / 2, (i % 5) / 4, 0.8);
      gl.drawArrays(gl.TRIANGLES, 0, 36);
    }
    this.frames += 1;
  }

  /** How many colours lie on one line across the picture, to see that something is drawn. */
  colours() {
    const { gl } = this, line = new Uint8Array(gl.canvas.width * 4), seen = new Set();
    gl.readPixels(0, 270, gl.canvas.width, 1, gl.RGBA, gl.UNSIGNED_BYTE, line);
    for (let i = 0; i < line.length; i += 4) seen.add(line.slice(i, i + 3).join());
    return seen.size;
  }

  run() {
    const step = (now) => { this.draw(now); requestAnimationFrame(step); };
    requestAnimationFrame(step);
  }
}
