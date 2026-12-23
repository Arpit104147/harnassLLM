/** The language of a file, by its name: how it is coloured and how a line is commented out. */

export interface Language {
  /** The name the highlighter knows it by, empty for plain text */
  id: string;
  name: string;
  /** What starts a comment, and what ends it where a line needs that */
  comment?: [string, string?];
}

const PLAIN: Language = { id: "", name: "Plain text", comment: ["#"] };

const slashes: [string] = ["//"];
const hash: [string] = ["#"];
const markup: [string, string] = ["<!--", "-->"];
const block: [string, string] = ["/*", "*/"];

const KINDS: [string, Language][] = [
  ["py pyw pyi", { id: "python", name: "Python", comment: hash }],
  ["js mjs cjs jsx", { id: "javascript", name: "JavaScript", comment: slashes }],
  ["ts tsx mts cts", { id: "typescript", name: "TypeScript", comment: slashes }],
  ["json jsonc", { id: "json", name: "JSON", comment: slashes }],
  ["html htm vue svelte", { id: "xml", name: "HTML", comment: markup }],
  ["xml svg", { id: "xml", name: "XML", comment: markup }],
  ["css", { id: "css", name: "CSS", comment: block }],
  ["scss", { id: "scss", name: "SCSS", comment: slashes }],
  ["less", { id: "less", name: "Less", comment: slashes }],
  ["md markdown", { id: "markdown", name: "Markdown", comment: markup }],
  ["sh bash zsh", { id: "bash", name: "Shell", comment: hash }],
  ["yml yaml", { id: "yaml", name: "YAML", comment: hash }],
  ["toml", { id: "ini", name: "TOML", comment: hash }],
  ["ini cfg conf desktop service", { id: "ini", name: "Settings file", comment: hash }],
  ["rs", { id: "rust", name: "Rust", comment: slashes }],
  ["go", { id: "go", name: "Go", comment: slashes }],
  ["c h", { id: "c", name: "C", comment: slashes }],
  ["cpp cc cxx hpp hh", { id: "cpp", name: "C++", comment: slashes }],
  ["java", { id: "java", name: "Java", comment: slashes }],
  ["kt kts", { id: "kotlin", name: "Kotlin", comment: slashes }],
  ["cs", { id: "csharp", name: "C#", comment: slashes }],
  ["swift", { id: "swift", name: "Swift", comment: slashes }],
  ["php", { id: "php", name: "PHP", comment: slashes }],
  ["rb", { id: "ruby", name: "Ruby", comment: hash }],
  ["pl pm", { id: "perl", name: "Perl", comment: hash }],
  ["lua", { id: "lua", name: "Lua", comment: ["--"] }],
  ["r", { id: "r", name: "R", comment: hash }],
  ["sql", { id: "sql", name: "SQL", comment: ["--"] }],
  ["graphql gql", { id: "graphql", name: "GraphQL", comment: hash }],
  ["diff patch", { id: "diff", name: "Diff" }],
  ["mk", { id: "makefile", name: "Makefile", comment: hash }],
];

const BY_ENDING = new Map(KINDS.flatMap(([endings, lang]) => endings.split(" ").map((e) => [e, lang] as const)));

export function languageOf(path: string): Language {
  const name = path.slice(path.lastIndexOf("/") + 1).toLowerCase();
  if (name === "makefile") return { id: "makefile", name: "Makefile", comment: hash };
  if (name === "dockerfile") return { id: "bash", name: "Dockerfile", comment: hash };
  const dot = name.lastIndexOf(".");
  return (dot >= 0 && BY_ENDING.get(name.slice(dot + 1))) || PLAIN;
}
