import { describe, it, expect } from "vitest";
import { markdownToRich, markdownExcerpt } from "../../src/formatters/md-rich.js";

describe("markdownToRich", () => {
  it("renders headings, bold, italic and strips frontmatter", () => {
    const html = markdownToRich("---\nname: X\n---\n# Title\n## Sub\nSome **bold**, *it* and _also_ ~~gone~~ `a*b*`");
    expect(html).not.toContain("name: X");
    expect(html).toContain("<h3>Title</h3>");
    expect(html).toContain("<h4>Sub</h4>");
    expect(html).toContain("<b>bold</b>");
    expect(html).toContain("<i>it</i>");
    expect(html).toContain("<i>also</i>");
    expect(html).toContain("<s>gone</s>");
    expect(html).toContain("<code>a*b*</code>");
  });

  it("renders lists with one nested level and checkboxes", () => {
    const html = markdownToRich("- [ ] todo\n- [x] done\n  - child\n\n1. first\n2. second");
    expect(html).toContain("<ul><li>☐ todo</li><li>☑ done<ul><li>child</li></ul></li></ul>");
    expect(html).toContain("<ol><li>first</li><li>second</li></ol>");
    expect(markdownExcerpt("# H\n- [ ]\n- [ ] call Dan\n- buy milk")).toBe("☐ call Dan<br/>• buy milk");
  });

  it("keeps http links, drops javascript: links, and draws wikilinks and embeds", () => {
    const html = markdownToRich("[site](https://example.com/?a=1&b=2) [bad](javascript:alert(1)) [[note|My note]] ![[pic.jpg]]");
    expect(html).toContain('<a href="https://example.com/?a=1&amp;b=2">site</a>');
    expect(html).not.toContain("javascript");
    expect(html).toContain("<i>My note</i>");
    expect(html).toContain("🖼 pic.jpg");
  });

  it("escapes HTML in text and code", () => {
    const html = markdownToRich("a <script>x</script> & b\n\n```\n<b>raw</b>\n```");
    expect(html).toContain("a &lt;script&gt;x&lt;/script&gt; &amp; b");
    expect(html).toContain("<pre>&lt;b&gt;raw&lt;/b&gt;</pre>");
    expect(html).not.toContain("<script>");
  });
});
