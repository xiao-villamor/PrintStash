import { describe, expect, it } from "vitest";
import { htmlText } from "../html-text.ts";

describe("htmlText", () => {
  it.each([
    ["<h2>Parts</h2><ul><li>Body</li><li>Lid</li></ul>", "Parts\nBody\nLid"],
    ["one<br/>two<br>three", "one\ntwo\nthree"],
    ["<table><tr><td>M3</td><td>x4</td></tr><tr><td>M4</td></tr></table>", "M3 x4\nM4"],
    ["<p>a</p><p>&nbsp;</p><p> </p><p>b</p>", "a\n\nb"],
    ["use the &#34;Open&#x22; button &amp; wait", 'use the "Open" button & wait'],
    ["&amp;lt; stays escaped once", "&lt; stays escaped once"],
    ["&#0; &#99999999; &unknown;", "&#0; &#99999999; &unknown;"],
    ["safe<script>steal()</script><style>p{}</style>", "safe"],
    ["safe<script>never closed", "safe"],
  ])("reads %j as %j", (html, text) => {
    expect(htmlText(html, 1000)).toBe(text);
  });

  it.each([undefined, 7, "", "<p></p>", "a&#7;b", "x".repeat(11)])(
    "offers nothing for %j",
    (html) => {
      expect(htmlText(html, 10)).toBeUndefined();
    },
  );
});
