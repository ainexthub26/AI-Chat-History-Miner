"use strict";

const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

class TestElement {
  constructor(tag) {
    this.tag = tag;
    this.children = [];
    this.text = "";
  }
  append(...children) {
    assert.ok(children.every((child) => child instanceof TestElement));
    this.children.push(...children);
  }
  set textContent(value) {
    assert.equal(typeof value, "string");
    this.children = [];
    this.text = value;
  }
  get textContent() {
    return this.text + this.children.map((child) => child.textContent).join("");
  }
  set innerHTML(_) {
    assert.fail("Export text was assigned as HTML");
  }
  set outerHTML(_) {
    assert.fail("Export text was assigned as HTML");
  }
  get href() {
    assert.fail("Export text created a navigable link");
  }
  set href(_) {
    assert.fail("Export text created a navigable link");
  }
  descendants(tag) {
    return this.children.flatMap((child) => [
      ...(child.tag === tag ? [child] : []), ...child.descendants(tag),
    ]);
  }
}

function render(text) {
  const source = readFileSync(path.join(__dirname, "../scripts/history_miner_ui_static/markdown.js"), "utf8");
  return vm.runInNewContext(`${source}\nrenderMarkdown(text)`, {
    document: { createElement: (tag) => new TestElement(tag) },
    text,
  });
}

test("renders conversation Markdown as local DOM elements", () => {
  const output = render([
    "## Packing list", "", "A **dry** bag, an *extra* cord and `a compass`.", "",
    "- Water", "- Food", "", "3. Check weather", "4. Close the bag", "",
    "| Item | Weight |", "| :--- | ---: |", "| Cord | 50 g |", "",
    "```text", "<b>literal code</b>", "```",
  ].join("\n"));
  assert.equal(output.descendants("h2")[0].textContent, "Packing list");
  assert.equal(output.descendants("strong")[0].textContent, "dry");
  assert.equal(output.descendants("em")[0].textContent, "extra");
  assert.equal(output.descendants("code")[0].textContent, "a compass");
  assert.equal(output.descendants("ul")[0].children.length, 2);
  assert.equal(output.descendants("ol")[0].start, 3);
  assert.equal(output.descendants("ol")[0].children[1].textContent, "Close the bag");
  assert.equal(output.descendants("th")[0].textContent, "Item");
  assert.equal(output.descendants("td")[1].textContent, "50 g");
  assert.equal(output.descendants("pre")[0].textContent, "<b>literal code</b>");
});

test("script, image and link sources stay plain text", () => {
  const script = "<script>window.exportRan = true</script>";
  const image = '<img src="x" onerror="window.exportRan = true">';
  const output = render([
    script, image, "[Run](javascript:alert(1))", "[Reference](https://example.invalid/help)",
    "javascript:alert(2)", "![Picture](https://example.invalid/photo.png)",
  ].join("\n"));
  for (const tag of ["a", "script", "img"]) assert.equal(output.descendants(tag).length, 0);
  for (const text of [script, image, "Run (javascript:alert(1))", "Reference (https://example.invalid/help)",
    "javascript:alert(2)", "![Picture](https://example.invalid/photo.png)"]) {
    assert.ok(output.textContent.includes(text));
  }
});
